"""Verified bindings between regular library files and the user's global Updream records."""

import json
import os
import re
import time
import unicodedata
from pathlib import Path

import cloud_api as cloud
import storage as st
from localmedia import OMIT
from localscan import signature
from media_transfer import (
    LIMIT,
    MB,
    Transport,
    filehash,
    mime,
    require,
    stream_remote,
)
from storage import Fault, check, stamp, valid_id

STORE = st.ROOT / "file-sync.json"
MIRROR = "Updream云端"
NEW = "待整理"
SYSTEM_NAMES = {"CON", "AUX", "PRN", "NUL", "CLOCK$", "CONIN$", "CONOUT$"} | {
    x + str(i) for x in ("COM", "LPT") for i in range(1, 10)
}


def norm(text):
    return unicodedata.normalize("NFKC", str(text)).casefold().strip()


def leaf(name):
    require(
        isinstance(name, str)
        and len(name.encode("utf-16-le")) <= 380
        and not name.startswith(".")
        and not re.search(r'[\\/<>:"|?*\x00-\x1f\u202a-\u202e\u2066-\u2069]', name)
        and name
        and not name.endswith((".", " "))
        and name.strip() == name
        and name.split(".", 1)[0].upper() not in SYSTEM_NAMES
        and st.safe(name) == name,
        "UNSAFE_NAME",
    )
    return name


def proper_dir(name):
    require(isinstance(name, str) and 0 < len(name.split("/")) <= 5, "FOLDER_DEPTH")
    for part in name.split("/"):
        leaf(part)
    return name


def safe_path(root, rel, mkdir=False):
    require(
        isinstance(rel, str)
        and bool(rel)
        and len(rel) < 240
        and "\\" not in rel
        and len(rel.split("/")) <= 13,
        "BAD_PATH",
    )
    parts = [leaf(n) for n in rel.split("/")]
    root = Path(root)
    require(
        root.is_absolute()
        and not root.is_symlink()
        and root.is_dir()
        and not root.lstat().st_file_attributes & OMIT,
        "UNSAFE_ROOT",
    )
    resolved = root.resolve()
    p = root
    for i, part in enumerate(parts):
        p = p / part
        if os.path.lexists(p):
            require(not p.lstat().st_file_attributes & OMIT and not p.is_symlink(), "UNSAFE_PATH")
            if i < len(parts) - 1:
                require(p.is_dir(), "DUPLICATE")
            else:
                require(p.is_file() and p.stat().st_nlink == 1, "UNSAFE_PATH")
        elif mkdir and i < len(parts) - 1:
            require(p.parent.resolve().is_relative_to(resolved), "UNSAFE_ROOT")
            p.mkdir(exist_ok=False)
            require(not p.lstat().st_file_attributes & OMIT, "UNSAFE_PATH")
    require(p.resolve().is_relative_to(resolved), "UNSAFE_ROOT")
    return p


def filetag(f):
    return {k: f[k] for k in ("id", "entity", "name", "parent", "folder", "uid", "mtime", "type")}


def new_state(owner, root):
    return dict(
        schema=1,
        owner=owner,
        root=st.digest(str(Path(root).resolve()).casefold()),
        enabled=False,
        links={},
        tasks={},
        remote={},
        aliases={},
        issues=[],
        last={},
        touched=stamp(),
    )


def load(owner, root=st.BASE, config=STORE):
    p = Path(config)
    if not p.exists():
        return new_state(owner, root)
    require(
        not p.is_symlink() and not p.lstat().st_file_attributes & OMIT and p.stat().st_size <= 32 * MB,
        "BAD_BINDINGS",
    )
    try:
        v = json.loads(p.read_text("utf8"))
    except (OSError, ValueError):
        raise Fault("BAD_BINDINGS") from None
    require(isinstance(v, dict) and v.get("schema") == 1 and v.get("owner") == owner, "WRONG_OWNER")
    require(v["root"] == new_state(owner, root)["root"], "UNSAFE_ROOT")
    require(
        all(isinstance(v.get(k), dict) for k in ("links", "tasks", "remote", "aliases")), "BAD_BINDINGS"
    )
    return v


def save(v, config=STORE):
    v["touched"] = stamp()
    raw = st.jstr(v)
    require(
        not re.search(r"(?i)https?://|Bearer |api[_-]?key\s*[:=]|sk-[a-zA-Z0-9_-]{18,}", raw),
        "PRIVATE_DATA",
    )
    st.atomic(config, raw)


def matches(file, name, target):
    return file["name"] == name and file["parent"] == target


class Bridge:
    def __init__(self, book, owner, cancel, root=st.BASE, config=STORE, report=lambda *args: None):
        self.book = book
        self.root = Path(root)
        self.cfg = Path(config)
        self.cancel = cancel
        self.state = load(owner, self.root, self.cfg)
        self.report = report
        self.transfer = Transport(book, cancel)
        self.last_progress = ("", 0)
        self.transfer.report = lambda n, t: self.byte_progress("file_up", n, t)
        self.folders = {}
        self.cloud = {}
        self.paths = {}
        self.occupied = {}
        self.refresh()

    def save(self):
        save(self.state, self.cfg)

    def byte_progress(self, phase, now, total):
        moment = time.monotonic()
        if phase == self.last_progress[0] and now != total and moment - self.last_progress[1] < 0.30:
            return
        self.last_progress = (phase, moment)
        self.report(phase, (now + MB - 1) // MB, max(1, (total + MB - 1) // MB))

    def dirs(self, folders):
        self.folders = folders
        self.paths = {v["path"]: k for k, v in folders.items()}
        require(len({norm(x) for x in self.paths}) == len(folders), "AMBIGUOUS_DIR")

    def refresh(self, recover=False):
        fs, rr = self.book.inventory()
        self.dirs(fs)
        self.cloud = {k: q[0] for k, q in rr.items()}
        self.occupied = {(v["parent"], norm(v["name"])): k for k, v in {**fs, **self.cloud}.items()}
        if recover:
            self.recovery()

    def recovery(self):
        # Staged file creation can be recovered through the user's next read of the actual node.
        changed = False
        for key, t in list(self.state["tasks"].items()):
            if t.get("op") != "upload":
                continue
            candidates = [
                x
                for x in self.cloud.values()
                if matches(x, t["name"], t["parent"]) and x["entity"] == t.get("entity")
            ]
            if len(candidates) != 1:
                continue
            x = candidates[0]
            if t.get("id") and t["id"] != x["id"]:
                continue
            try:
                loc = safe_path(self.root, t["rel"])
                if (
                    x.get("folder") != t.get("dest")
                    or not cloud.can_edit(x)
                    or filehash(loc, t["sig"], self.cancel) != key
                ):
                    continue
                live = self.book.exact(x["id"], self.folders, x)
                if cloud.stamp_for(live) != cloud.stamp_for(x):
                    continue
                prior = [
                    q for q, e in self.state["links"].items() if e["rel"] == t["rel"] and q != x["id"]
                ]
                if prior:
                    if prior != [t.get("supersedes")] or prior[0] not in self.cloud:
                        continue
                    if cloud.stamp_for(self.state["links"][prior[0]]["file"]) != cloud.stamp_for(
                        self.cloud[prior[0]]
                    ):
                        continue
                    del self.state["links"][prior[0]]
            except (OSError, Fault):
                continue
            self.link(
                x,
                t["rel"],
                t["sig"],
                key,
                t.get("remote_sha", ""),
                origin="uploaded",
                also=t.get("also", ()),
            )
            del self.state["tasks"][key]
            changed = True
        if changed:
            self.save()

    def link(self, x, rel, sig, sha, remote_sha="", origin="matched", also=()):
        require(x["id"] in self.cloud and valid_id(x["id"]) and x["entity"] and x["uid"], "UNVERIFIED")
        require(re.fullmatch("[a-f0-9]{64}", sha), "HASH")
        self.state["links"][x["id"]] = dict(
            file=filetag(x),
            rel=rel,
            sig=list(sig),
            sha=sha,
            remote_sha=remote_sha or sha,
            origin=origin,
            also=list(also),
            checked=stamp(),
        )
        self.state["remote"][x["id"]] = {
            "entity": x["entity"],
            "uid": x["uid"],
            "sha": remote_sha or sha,
        }

    def checkdir(self, key):
        v = self.book.validate(self.book.api.get(key), key, "folder")
        expect = self.folders[key]
        require(
            v["name"] == expect["name"] and str(v["parent_id"]) == expect["parent"], "FOLDER_CHANGED"
        )

    def ensure_folder(self, path):
        proper_dir(path)
        parent = "0"
        prefix = ""
        for part in path.split("/"):
            prefix = (prefix + "/" if prefix else "") + part
            if prefix in self.paths:
                parent = self.paths[prefix]
                continue
            check(self.cancel)
            require((parent, norm(part)) not in self.occupied and len(part) <= 50, "FOLDER_CLASH")
            if parent == "0":
                require(sum(q["parent"] == "0" for q in self.folders.values()) < 50, "FOLDER_LIMIT")
            else:
                self.checkdir(parent)
            ident = "add:" + st.digest(prefix)
            require(ident not in self.state["tasks"], "PENDING")
            self.state["tasks"][ident] = dict(op="folder", path=prefix, at=stamp())
            self.save()
            previous = self.folders
            newkey = self.transfer.folder(parent, part)
            fresh = cloud.folder_index(self.book.api.folders(self.book.account))
            created = [
                k
                for k, q in fresh.items()
                if q["path"] == prefix and q["parent"] == parent and k not in previous
            ]
            require(len(created) == 1 and (not newkey or newkey == created[0]), "VERIFY_FOLDER")
            require(all(fresh.get(k) == q for k, q in previous.items()), "FOLDER_CHANGED")
            self.dirs(fresh)
            self.checkdir(created[0])
            self.occupied[(parent, norm(part))] = created[0]
            del self.state["tasks"][ident]
            self.save()
            parent = created[0]
        return parent

    def push(self, rel, sig, sha, dest, name, supersedes="", also=()):
        check(self.cancel)
        leaf(name)
        proper_dir(dest)
        p = safe_path(self.root, rel)
        cloud.check_name(p.name, name)
        require(mime(p) == mime(name), "FORMAT")
        require(0 < sig[0] <= LIMIT[mime(p).split("/")[0]], "SIZE_LIMIT")
        require(sha not in self.state["tasks"], "PENDING")
        require(
            not any(x["sha"] == sha or x.get("remote_sha") == sha for x in self.state["links"].values()),
            "ALREADY_BOUND",
        )
        require(filehash(p, sig, self.cancel) == sha, "LOCAL_CHANGED")
        parent = self.ensure_folder(dest)
        require((parent, norm(name)) not in self.occupied, "DUPLICATE")
        self.checkdir(parent)
        task = dict(
            op="upload", rel=rel, sig=sig, name=name, parent=parent, dest=dest, phase="media", at=stamp()
        )
        if supersedes:
            require(self.state["links"].get(supersedes, {}).get("rel") == rel, "VERIFY_BINDING")
            task["supersedes"] = supersedes
        if also:
            task["also"] = list(also)
        self.state["tasks"][sha] = task
        self.save()
        body = self.transfer.upload(p, sig, sha, name)
        task.update(phase="verify-blob")
        self.save()
        remote_sha, size = stream_remote(
            body["url"],
            self.cancel,
            cap=LIMIT[mime(p).split("/")[0]],
            progress=lambda n, t: self.byte_progress("readback", n, t or sig[0]),
        )
        require(remote_sha == sha and size == sig[0], "CONTENT_CHANGED")
        # Catch additions and folder changes while the file was in transit, before creating a library record.
        seen = {k: (v.get("uid"), v.get("entity")) for k, v in self.cloud.items()}
        self.refresh()
        require(
            seen == {k: (v.get("uid"), v.get("entity")) for k, v in self.cloud.items()}, "PLAN_CHANGED"
        )
        require(
            self.paths.get(dest) == parent and (parent, norm(name)) not in self.occupied,
            "FOLDER_CHANGED",
        )
        require(safe_path(self.root, rel) == p and signature(p) == sig, "LOCAL_CHANGED")
        if supersedes:
            require(
                cloud.stamp_for(self.cloud[supersedes])
                == cloud.stamp_for(self.state["links"][supersedes]["file"]),
                "CONFLICT",
            )
        check(self.cancel)
        task.update(phase="entity", remote_sha=remote_sha)
        self.save()
        entity = self.transfer.entity(body)
        task.update(phase="before-node", entity=entity)
        self.save()
        check(self.cancel)
        require(signature(p) == sig and (parent, norm(name)) not in self.occupied, "LOCAL_CHANGED")
        task.update(phase="node")
        self.save()
        key = self.transfer.node(entity, parent, name, body["mime_type"])
        task.update(phase="verify", id=key)
        self.save()
        item = self.book.exact(
            key,
            self.folders,
            {
                "id": key,
                "entity": entity,
                "uid": st.uid(body["url"]),
                "thumb": st.uid(body.get("thumb_url", "")),
            },
        )
        require(
            matches(item, name, parent)
            and item["entity"] == entity
            and item["uid"] == st.uid(body["url"])
            and item["folder"] == dest
            and cloud.can_edit(item),
            "VERIFY_FAILED",
        )
        require(key not in self.cloud, "DUPLICATE_ID")
        self.cloud[key] = item
        self.occupied[(parent, norm(name))] = key
        if supersedes:
            del self.state["links"][supersedes]
        self.link(item, rel, sig, sha, remote_sha, origin="uploaded", also=also)
        del self.state["tasks"][sha]
        self.save()
        return key


def active_pairs(state):
    # Only content verified by exact personal node id, file entity and object fingerprint may be merged.
    if not STORE.exists():
        return {}
    cfg = load(state["owner"])
    ret = {}
    for x in state["global"]:
        k = x["id"]
        entry = cfg["links"].get(k)
        if not entry or x.get("stale"):
            continue
        if all(entry["file"].get(a) == x.get(a) for a in ("uid", "entity", "type")) and re.fullmatch(
            "[a-f0-9]{64}", entry["sha"]
        ):
            ret[k] = entry
    return ret


def render_bindings(s):
    m = active_pairs(s)
    local = {v["sha"] for v in s["local"]}
    s["fileBindings"] = {
        k: {"sha": q["sha"], "uid": q["file"]["uid"], "source": q["origin"]}
        for k, q in m.items()
        if q["sha"] in local
    }


def cached_local(s):
    if not STORE.exists():
        return s["local"]
    cfg = load(s["owner"])
    expected = {str(st.BASE / v["rel"]): v["sha"] for v in cfg["links"].values()}
    return [
        entry
        for entry in s["local"]
        if entry["path"] not in expected or entry["sha"] == expected[entry["path"]]
    ]


def reuse_downloaded(s, inventory, available):
    if not STORE.exists():
        return set()
    cfg = load(s["owner"])
    skip = set()
    for k, (x, url) in inventory.items():
        q = cfg["links"].get(k)
        if (
            not q
            or q["origin"] != "uploaded"
            or any(q["file"].get(a) != x.get(a) for a in ("uid", "entity", "type"))
        ):
            continue
        if not x.get("size"):
            x["size"] = q["sig"][0]
        if "l" + q["sha"] in available and x.get("thumb"):
            # The uploaded bytes were read back unchanged. Reuse the corresponding local preview if it still exists.
            if x["type"] == "image" and q["sha"] == q.get("remote_sha") and x["thumb"] not in s["cache"]:
                try:
                    from PIL import Image

                    with Image.open(safe_path(st.BASE, q["rel"])) as im:
                        dims = list(im.size)
                except (OSError, ValueError, Fault):
                    dims = []
                s["cache"].setdefault(x["thumb"], {"sha": q["sha"], "size": dims})
            skip.add(x["thumb"])
    return skip
