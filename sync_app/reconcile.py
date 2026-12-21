"""Three-way, non-destructive file reconciliation for Updream personal assets (Windows)."""

import collections
import json
import os
import tempfile
import threading
import time
from pathlib import Path

import cloud_api as cloud
import storage as st
from file_bridge import (
    MIRROR,
    NEW,
    Bridge,
    filetag,
    leaf,
    load,
    norm,
    proper_dir,
    safe_path,
    save,
)
from filing import folder_for, name_for, unoccupied
from localmedia import scan
from localscan import signature
from media_transfer import (
    LIMIT,
    MB,
    MIME,
    cli_download,
    filehash,
    mime,
    require,
    stream_remote,
)
from remote import Client
from storage import Cancelled, Fault, check, stamp


def errcode(e):
    return (
        e.code if isinstance(e, Fault) else "DISK_ERROR" if isinstance(e, OSError) else "FILE_SYNC_ERROR"
    )


def digest_plan(obj):
    return st.digest(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")))[:28]


def read_state():
    with st.Catalog(readonly=True) as db:
        return db.read()


def inspect_config(owner=None):
    cfg = load(owner or read_state()["owner"])
    return status(cfg)


def status(cfg):
    return dict(
        enabled=bool(cfg.get("enabled")),
        linked=len(cfg["links"]),
        aliases=len(cfg["aliases"]),
        origins=dict(collections.Counter(x["origin"] for x in cfg["links"].values())),
        cloud_records=len(cfg["links"]) + len(cfg["aliases"]),
        last_transfer=cfg.get("last_transfer", {}),
        pending=len(cfg["tasks"]),
        issues=len(cfg.get("issues", [])),
        last=cfg.get("last") or {},
        excluded=len(cfg.get("skipLimit", [])),
        duplicate_paths=sum(len(v.get("also", [])) for v in cfg["links"].values()),
    )


@st.single_writer
def enable(value):
    current = read_state()
    cfg = load(current["owner"])
    if value:
        require(current["fullLibrary"] and not current.get("warnings"), "NEED_REFRESH")
        require(Client(threading.Event()).owner() == current["owner"], "WRONG_OWNER")
    cfg["enabled"] = bool(value)
    save(cfg)
    return status(cfg)


def canonical_folder(s):
    return s if s and s != "资产根目录" else NEW


def receive_name(x):
    raw = leaf(x["name"])
    if Path(raw).suffix.lower() not in MIME:
        raw = leaf(raw + {"image": ".png", "video": ".mp4", "audio": ".mp3"}.get(x["type"], ""))
    require(mime(raw).split("/")[0] == x["type"], "FORMAT")
    return raw


def receiving(x, existing=None, dir_changed=True):
    name = receive_name(x)
    if existing and not dir_changed:
        return (Path(existing).parent / name).as_posix()
    return MIRROR + "/" + proper_dir(canonical_folder(x["folder"])) + "/" + name


def move_no_replace(a, b):
    # Windows rename fails with FileExistsError if some other process creates the target.
    if os.path.lexists(b):
        require(
            os.path.normcase(str(a)) == os.path.normcase(str(b)) and os.path.samefile(a, b), "DUPLICATE"
        )
    if str(a) == str(b):
        return
    require(os.name == "nt", "WINDOWS_REQUIRED")
    os.rename(a, b)


def numbered_rel(root, rel, used):
    candidate = rel
    p = Path(rel)
    index = 1
    while norm(candidate) in used or os.path.lexists(safe_path(root, candidate)):
        index += 1
        require(index <= 1000, "DUPLICATE")
        candidate = (p.parent / (p.stem + "-" + str(index).zfill(2) + p.suffix)).as_posix()
    used.add(norm(candidate))
    return candidate


def _select_link(link, by_path, by_hash):
    old = link["rel"]
    rec = by_path.get(old)
    if rec and rec["sha"] == link["sha"]:
        return old
    possible = [r for r in by_hash.get(link["sha"], []) if r not in link.get("also", [])]
    by_inode = [
        r
        for r in possible
        if link.get("sig") and by_path[r]["sig"][2] == link["sig"][2] and link["sig"][2]
    ]
    if len(by_inode) == 1:
        return by_inode[0]
    if rec:
        return old
    # A separate copy with the same bytes is not evidence of a rename on this disk.
    return None


def readable(x):
    return (
        not (x.get("stale") or x.get("readOnly"))
        and st.valid_id(x.get("id"))
        and bool(st.valid_id(x.get("entity")) and x.get("uid") and x.get("mtime"))
        and (x.get("parent") == "0" or st.valid_id(x.get("parent")))
    )


def check_binding(x, expected):
    return all(x.get(k) == expected.get(k) for k in ("entity", "id", "uid", "type"))


def inventory_local(root, cfg, cancel, progress, cache=()):
    lookup = {x["rel"]: (x["sha"], x["sig"]) for x in cfg["links"].values()}
    for entry in cache:
        try:
            rel = Path(entry["path"]).relative_to(root).as_posix()
        except (KeyError, ValueError):
            continue
        if entry.get("sig") and entry.get("sha"):
            lookup.setdefault(rel, (entry["sha"], entry["sig"]))
    files = {}
    issues = []
    excluded = []
    paths = list(scan(root))
    for index, p in enumerate(paths):
        check(cancel)
        if index % 20 == 0:
            progress("disk", index, max(len(paths), 1))
        rel = p.relative_to(root).as_posix()
        try:
            p = safe_path(root, rel)
            sig = signature(p)
            mt = mime(p)
            require(sig[0] > 0, "EMPTY_FILE")
            if sig[0] > LIMIT[mt.split("/")[0]]:
                excluded.append(rel)
                continue
            # Rehash even when size, file number and modification time are identical.
            sha = filehash(p, sig, cancel)
            if lookup.get(rel) != (sha, sig) and cfg.get("preserved", {}).get(rel) != sha:
                require(time.time_ns() - sig[1] >= 2_000_000_000, "STILL_WRITING")
            require(signature(p) == sig, "LOCAL_CHANGED")
            files[rel] = dict(rel=rel, sig=sig, sha=sha)
        except Cancelled:
            raise
        except Exception as ex:
            issues.append(dict(reason=errcode(ex), rel=st.safe(rel)))
    progress("disk", len(paths), max(len(paths), 1))
    return files, issues, excluded


def known_hashes(b, s, local):
    known = {}
    by_uid = {a["uid"]: a["sha"] for a in b.state["remote"].values() if a.get("uid") and a.get("sha")}
    for k, x in b.cloud.items():
        info = b.state["remote"].get(k, {})
        if info.get("uid") == x["uid"] and info.get("entity") == x["entity"] and info.get("sha"):
            known[k] = info["sha"]
        elif x.get("uid") in by_uid:
            known[k] = by_uid[x["uid"]]
        elif (
            x["type"] == "image"
            and x.get("thumb") == x.get("uid")
            and x.get("thumb") in s.get("cache", {})
        ):
            known[k] = s["cache"][x["thumb"]]["sha"]
        elif k in b.state["aliases"] and check_binding(x, b.state["aliases"][k]["file"]):
            known[k] = b.state["aliases"][k]["sha"]
    return known


def current_remote(b, k):
    info = b.book.validate(b.book.api.get(k), k)
    x = b.book.row(info, b.folders, b.cloud[k])[0]
    require(cloud.stamp_for(x) == cloud.stamp_for(b.cloud[k]), "CONFLICT")
    return info


def match_unknown(b, known, local, s, cancel, progress):
    # A cached picture digest is the original input digest. A video poster is never used for file identity.
    prior = set(b.state["links"]) | set(b.state["aliases"])
    unseen = [k for k in b.cloud if k not in known and k not in prior]
    sizes = {(mime(p).split("/")[0], v["sig"][0]) for p, v in local.items()}
    for i, k in enumerate(unseen):
        check(cancel)
        x = b.cloud[k]
        if not readable(x) or x["type"] not in ("image", "video", "audio") or not sizes:
            continue
        if x.get("size") and (x["type"], x["size"]) not in sizes:
            continue
        if not any(q[0] == x["type"] for q in sizes):
            continue
        progress("compare", i + 1, len(unseen))
        info = current_remote(b, k)
        h, n = stream_remote(info.get("url"), cancel)
        known[k] = h
    return known


def make_plan(b, files, known, initial_issues=(), excluded=()):
    cfg = b.state
    actions = []
    issues = list(initial_issues)
    exclude = set(excluded)
    uncertain = {v.get("rel") for v in initial_issues}
    primary = {}
    duplicates = {}
    used = set()
    by_sha = collections.defaultdict(list)
    known_shas = set(known.values())
    for r, z in files.items():
        by_sha[z["sha"]].append(r)
    locations = {norm(rel) for rel in files}
    assignments = {(norm(v["folder"]), norm(v["name"])) for v in b.cloud.values()}
    assignments.update((norm(v["path"].rpartition("/")[0]), norm(v["name"])) for v in b.folders.values())
    reservations = {(norm(v["folder"]), norm(v["name"])): k for k, v in b.cloud.items()}

    def hold(reason, k="", rel=""):
        issues.append(dict(reason=reason, id=k, rel=st.safe(rel)))

    for h, t in cfg["tasks"].items():
        if t.get("rel"):
            used.add(t["rel"])
        known_shas.add(h)
        hold(
            "PENDING_" + str(t.get("phase", "review")).upper(),
            t.get("id", ""),
            t.get("rel", t.get("path", "")),
        )
    for k, t in cfg["aliases"].items():
        if t.get("sha"):
            known_shas.add(t["sha"])
        x = b.cloud.get(k)
        if not x:
            hold("CLOUD_MISSING", k)
        elif not check_binding(x, t.get("file", {})):
            hold("CLOUD_REPLACED", k)
        elif (
            t.get("key") not in b.cloud
            or t.get("key") not in cfg["links"]
            or not check_binding(b.cloud[t["key"]], cfg["links"][t["key"]]["file"])
            or t.get("sha")
            not in (cfg["links"][t["key"]]["sha"], cfg["links"][t["key"]].get("remote_sha"))
        ):
            hold("ALIAS_CONFLICT", k)
        elif cloud.stamp_for(x) != cloud.stamp_for(t["file"]):
            actions.append(
                dict(
                    op="alias",
                    id=k,
                    key=t["key"],
                    sha=t["sha"],
                    source=x["folder"] + "/" + x["name"],
                    paired=cfg["links"][t["key"]]["rel"],
                )
            )
    for k, link in cfg["links"].items():
        x = b.cloud.get(k)
        old = link["file"]
        prior = link["rel"]
        r = _select_link(link, files, by_sha)
        known_shas.add(link["sha"])
        for v in link.get("also", []):
            if v in files and files[v]["sha"] == link["sha"]:
                used.add(v)
        if not r:
            if prior not in exclude and prior not in uncertain:
                hold("AMBIGUOUS" if by_sha.get(link["sha"]) else "LOCAL_MISSING", k, prior)
            continue
        if r in used:
            hold("AMBIGUOUS", k, r)
            continue
        used.add(r)
        d = files[r]
        if not x:
            hold("CLOUD_MISSING", k, r)
            continue
        if not readable(x):
            hold("UNVERIFIED", k, r)
            continue
        remote_replaced = not check_binding(x, old)
        local_replaced = d["sha"] != link["sha"]
        local_changed = r != prior
        moved = old["parent"] != x["parent"] or old["folder"] != x["folder"]
        renamed = old["name"] != x["name"]
        if not remote_replaced and not local_replaced:
            primary[link["sha"]] = k
            if link.get("remote_sha"):
                primary[link["remote_sha"]] = k
            duplicates[k] = [v for v in by_sha[link["sha"]] if v != r]
            used.update(duplicates[k])
        try:
            if remote_replaced or local_replaced:
                if (remote_replaced or renamed or moved) and (local_replaced or local_changed):
                    hold("BOTH_CHANGED", k, r)
                    continue
                if remote_replaced:
                    require(x["type"] == old["type"], "UNVERIFIED")
                    dst = numbered_rel(b.root, receiving(x), locations)
                    actions.append(dict(op="pull-version", id=k, rel=dst, preserve=r, oldsha=d["sha"]))
                elif d["sha"] in known_shas:
                    hold("VERSION_COLLISION", k, r)
                else:
                    name = unoccupied(
                        x["folder"],
                        leaf(Path(x["name"]).stem + "-修订-" + d["sha"][:8] + Path(r).suffix),
                        assignments,
                    )
                    actions.append(
                        dict(op="push-version", id=k, dest=canonical_folder(x["folder"]), name=name, **d)
                    )
                    known_shas.add(d["sha"])
                continue
            if local_changed:
                name = leaf(Path(r).name) if Path(prior).name != Path(r).name else x["name"]
                dest = folder_for(r) if Path(prior).parent != Path(r).parent else x["folder"]
                if renamed or moved:
                    if (
                        renamed != (Path(prior).name != Path(r).name)
                        or moved != (Path(prior).parent != Path(r).parent)
                        or name != x["name"]
                        or dest != x["folder"]
                    ):
                        hold("BOTH_CHANGED", k, r)
                        continue
                if name != x["name"] or dest != x["folder"]:
                    require(dest != "资产根目录", "UNVERIFIED")
                    cloud.check_name(x["name"], name)
                    address = (norm(dest), norm(name))
                    if address in assignments and reservations.get(address) != k:
                        hold("DUPLICATE", k, r)
                        continue
                    assignments.add(address)
                    actions.append(dict(op="push-path", id=k, dest=dest, name=name, **d))
                else:
                    actions.append(dict(op="relink", id=k, **d))
            elif renamed or moved:
                dst = receiving(x, r, moved)
                if norm(dst) != norm(r) and (
                    norm(dst) in locations or os.path.lexists(safe_path(b.root, dst))
                ):
                    hold("DUPLICATE", k, r)
                    continue
                locations.add(norm(dst))
                actions.append(dict(op="pull-path", id=k, to=dst, **d))
            elif d["sig"] != link["sig"] or x["mtime"] != old["mtime"]:
                actions.append(dict(op="relink", id=k, **d))
        except (Fault, OSError) as ex:
            hold(errcode(ex), k, r)
    for keep, hash_ in cfg.get("preserved", {}).items():
        if keep in files and files[keep]["sha"] == hash_:
            used.add(keep)
            known_shas.add(hash_)
    for k, x in sorted(b.cloud.items()):
        if k in cfg["links"] or k in cfg["aliases"]:
            continue
        if known.get(k) in cfg["tasks"] or any(
            t.get("entity") == x["entity"]
            or (t.get("parent") == x["parent"] and norm(t.get("name", "")) == norm(x["name"]))
            for t in cfg["tasks"].values()
        ):
            continue
        try:
            sha = known.get(k)
            if not readable(x) or x["type"] not in ("image", "video", "audio"):
                hold("CLOUD_TYPE", k)
                continue
            if sha and sha in primary:
                p = primary[sha]
                paired = cfg["links"].get(p, {}).get("rel") or next(
                    (z.get("rel") for z in actions if z.get("id") == p), ""
                )
                actions.append(
                    dict(
                        op="alias",
                        id=k,
                        key=p,
                        sha=sha,
                        source=x["folder"] + "/" + x["name"],
                        paired=paired,
                    )
                )
                continue
            choices = [r for r in by_sha.get(sha, []) if r not in used]
            if choices:
                rel = next((q for q in choices if Path(q).name == x["name"]), choices[0])
                actions.append(
                    dict(op="bind", id=k, also=[q for q in choices if q != rel], **files[rel])
                )
                used.update(choices)
            else:
                rel = numbered_rel(b.root, receiving(x), locations)
                actions.append(dict(op="download", id=k, rel=rel, remote_sha=sha or ""))
            if sha:
                primary[sha] = k
        except (Fault, OSError) as ex:
            hold(errcode(ex), k)
    for sha, group in by_sha.items():
        if sha in known_shas:
            continue
        fresh = [q for q in group if q not in used]
        if not fresh:
            continue
        r = fresh[0]
        try:
            dest = folder_for(r)
            name = unoccupied(dest, name_for(r), assignments)
            actions.append(dict(op="upload", dest=dest, name=name, also=fresh[1:], **files[r]))
        except (Fault, OSError) as ex:
            hold(errcode(ex), rel=r)
    return dict(actions=actions, issues=issues, excluded=sorted(exclude), duplicates=duplicates)


def prepare(b, s, cancel, progress=lambda *_: None):
    rows, issues, skips = inventory_local(b.root, b.state, cancel, progress, s.get("local", []))
    known = match_unknown(b, known_hashes(b, s, rows), rows, s, cancel, progress)
    plan = make_plan(b, rows, known, issues, skips)
    plan["plan"] = digest_plan(
        [
            s["owner"],
            b.folders,
            {k: cloud.stamp_for(x) for k, x in b.cloud.items()},
            rows,
            b.state["links"],
            b.state["tasks"],
            b.state["aliases"],
            plan,
        ]
    )
    return plan


def local_confirm(b, a):
    p = safe_path(b.root, a["rel"])
    require(filehash(p, a["sig"], b.cancel) == a["sha"], "LOCAL_CHANGED")
    return p


def relink(b, k, file, entry):
    e = b.state["links"][k]
    e.update(file=filetag(file), rel=entry["rel"], sig=entry["sig"], sha=entry["sha"], checked=stamp())
    b.save()


def install_download(b, x, rel, source, sha, remote_sha="", preserve=None):
    k = x["id"]
    require(current_remote(b, k) is not None, "NOT_FOUND")
    dst = safe_path(b.root, rel, True)
    require(not os.path.lexists(dst) and dst.parent.is_dir(), "DUPLICATE")
    require(filehash(source, signature(source), b.cancel) == sha, "LOCAL_CHANGED")
    if x["type"] == "image" and remote_sha:
        require(sha == remote_sha, "CONTENT_CHANGED")
    check(b.cancel)
    if os.path.splitdrive(str(source))[0].casefold() == os.path.splitdrive(str(dst))[0].casefold():
        move_no_replace(source, dst)
    else:
        import shutil

        fd, tmp = tempfile.mkstemp(prefix=".incoming-", suffix=dst.suffix, dir=dst.parent)
        part = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as out, source.open("rb") as inp:
                shutil.copyfileobj(inp, out, length=MB)
                out.flush()
                os.fsync(out.fileno())
            require(filehash(part, signature(part), b.cancel) == sha, "VERIFY_DISK")
            require(safe_path(b.root, rel) == dst, "UNSAFE_ROOT")
            move_no_replace(part, dst)
        finally:
            if (
                part.exists()
                and not part.is_symlink()
                and part.parent.resolve().is_relative_to(b.root.resolve())
            ):
                part.unlink()
    sig = signature(dst)
    require(filehash(dst, sig, threading.Event()) == sha, "VERIFY_DISK")
    if preserve:
        b.state.setdefault("preserved", {})[preserve["rel"]] = preserve["sha"]
    b.link(x, rel, sig, sha, remote_sha, origin="downloaded")
    b.save()


def pull(b, x, rel, remote_sha="", preserve=None):
    if preserve:
        old = b.state["links"][x["id"]]
        require(
            filehash(safe_path(b.root, old["rel"]), old["sig"], b.cancel) == old["sha"], "LOCAL_CHANGED"
        )
    current_remote(b, x["id"])
    dst = safe_path(b.root, rel, True)
    require(not os.path.lexists(dst), "DUPLICATE")
    td = Path(tempfile.mkdtemp(prefix=".updream-incoming-", dir=dst.parent))
    part = td / ("asset" + dst.suffix.lower())
    try:
        b.report("file_down", 0, 1)
        sha = cli_download(x, part, b.cancel)
        require(Client(b.cancel).owner() == b.state["owner"], "WRONG_OWNER")
        install_download(b, x, rel, part, sha, remote_sha, preserve)
        b.report("file_down", 1, 1)
    finally:
        if (
            not td.is_symlink()
            and td.resolve().is_relative_to(b.root.resolve())
            and td.parent == dst.parent
        ):
            try:
                if part.is_file() and not part.is_symlink():
                    part.unlink()
                td.rmdir()
            except OSError:
                pass


def do_action(b, a):
    op = a["op"]
    k = a.get("id")
    x = b.cloud.get(k)
    cfg = b.state
    if op in ("upload", "push-version"):
        if op == "push-version":
            current_remote(b, k)
            previous = cfg["links"][k]
        b.push(
            a["rel"],
            a["sig"],
            a["sha"],
            a["dest"],
            a["name"],
            supersedes=k if op == "push-version" else "",
            also=a.get("also", ()),
        )
        if op == "push-version":
            original = numbered_rel(b.root, receiving(x), set())
            pull(b, x, original, previous.get("remote_sha", ""))
        b.save()
    elif op == "alias":
        prime = cfg["links"].get(a["key"])
        require(
            prime
            and a["key"] in b.cloud
            and check_binding(b.cloud[a["key"]], prime["file"])
            and a["sha"] in (prime["sha"], prime.get("remote_sha")),
            "MISSING_PRIMARY",
        )
        current_remote(b, a["key"])
        current_remote(b, k)
        cfg["aliases"][k] = {"file": filetag(x), "sha": a["sha"], "key": a["key"]}
        b.save()
    elif op == "bind":
        local_confirm(b, a)
        current_remote(b, k)
        b.link(x, a["rel"], a["sig"], a["sha"], also=a.get("also", []))
        b.save()
    elif op == "relink":
        local_confirm(b, a)
        current_remote(b, k)
        relink(b, k, x, a)
    elif op == "push-path":
        local_confirm(b, a)
        current_remote(b, k)
        target = b.ensure_folder(a["dest"])
        require(signature(safe_path(b.root, a["rel"])) == a["sig"], "LOCAL_CHANGED")
        updated, _ = b.book.commit(x, a["name"], target, a["dest"])
        b.cloud[k] = updated
        relink(b, k, updated, a)
    elif op == "pull-path":
        src = local_confirm(b, a)
        current_remote(b, k)
        dst = safe_path(b.root, a["to"], True)
        require(safe_path(b.root, a["rel"]) == src and signature(src) == a["sig"], "LOCAL_CHANGED")
        check(b.cancel)
        move_no_replace(src, dst)
        sig = signature(dst)
        require(filehash(dst, sig, threading.Event()) == a["sha"], "VERIFY_DISK")
        relink(b, k, x, dict(rel=a["to"], sig=sig, sha=a["sha"]))
    elif op in ("download", "pull-version"):
        preserve = dict(rel=a["preserve"], sha=a["oldsha"]) if op == "pull-version" else None
        pull(b, x, a["rel"], a.get("remote_sha", ""), preserve)
    else:
        raise Fault("UNSUPPORTED")


def counts(plan):
    return dict(
        actions=dict(collections.Counter(a["op"] for a in plan["actions"])),
        pending=len(plan["actions"]),
        issues=len(plan["issues"]),
        excluded=len(plan["excluded"]),
        plan=plan["plan"],
    )


def remember(b, results, issues, excluded, complete):
    cfg = b.state
    cfg.update(
        last=dict(
            at=stamp(), counts=dict(collections.Counter(a["op"] for a in results)), complete=complete
        ),
        issues=issues,
        skipLimit=excluded,
    )
    if results:
        cfg["last_transfer"] = dict(cfg["last"])
        history = cfg.get("recent", [])
        cfg["recent"] = (
            [
                dict(
                    at=stamp(), op=a["op"], rel=a.get("to") or a.get("rel", ""), folder=a.get("dest", "")
                )
                for a in reversed(results)
            ]
            + history
        )[:75]
    b.save()


def execute(b, plan, cancel, progress=lambda *_: None):
    results = []
    issues = list(plan["issues"])
    actions = plan["actions"]
    try:
        for i, a in enumerate(actions):
            check(cancel)
            if not i % 10:
                require(Client(cancel).owner() == b.state["owner"], "WRONG_OWNER")
            progress("exchange", i, len(actions))
            a["op"]
            try:
                do_action(b, a)
            except Cancelled:
                raise
            except Exception as e:
                issues.append(dict(reason=errcode(e), rel=a.get("rel", ""), id=a.get("id", "")))
                remember(b, results, issues, plan["excluded"], False)
                raise
            results.append(a)
            progress("exchange", i + 1, len(actions))
        if results:
            b.refresh()
            for a in results:
                if a["op"] == "alias":
                    continue
                current = next(
                    (v for v in b.state["links"].values() if v["rel"] == (a.get("to") or a.get("rel"))),
                    None,
                )
                require(current and current["file"]["id"] in b.cloud, "VERIFY_BINDING")
                row = b.cloud[current["file"]["id"]]
                require(cloud.stamp_for(row) == cloud.stamp_for(current["file"]), "VERIFY_REMOTE")
                require(signature(safe_path(b.root, current["rel"])) == current["sig"], "VERIFY_DISK")
        require(Client(cancel).owner() == b.state["owner"], "WRONG_OWNER")
        for key, others in plan.get("duplicates", {}).items():
            if key in b.state["links"]:
                b.state["links"][key]["also"] = others
        remember(b, results, issues, plan["excluded"], not issues)
        return status(b.state)
    except Cancelled:
        remember(b, results, issues + [dict(reason="CANCELLED")], plan["excluded"], False)
        raise


@st.single_writer
def exchange(token=None, automatic=False, cancel=None, progress=lambda *_: None):
    cancel = cancel or threading.Event()
    s = read_state()
    owner = s["owner"]
    if automatic and not load(owner)["enabled"]:
        return None
    progress("compare", 0, 1)
    book = cloud.PersonalBook.open(Client(cancel), owner, cancel)
    b = Bridge(book, owner, cancel, report=progress)
    if not b.cloud and (s["global"] or b.state["links"]):
        if automatic or token is not None:
            raise Fault("PARTIAL")
        unresolved = [dict(reason="CLOUD_EMPTY", rel=v["rel"]) for v in b.state["links"].values()] or [
            dict(reason="CLOUD_EMPTY")
        ]
        return dict(
            mode="preview",
            blocked=True,
            actions={},
            plan=None,
            pending=0,
            issues=len(unresolved),
            excluded=0,
            changes=[],
            conflicts=unresolved,
            skipped=[],
            duplicates=[],
        )
    if automatic and b.state["tasks"]:
        b.recovery()
    plan = prepare(b, s, cancel, progress)
    if not automatic and token is None:
        dup = [
            dict(path=r, paired=b.state["links"][k]["rel"])
            for k, group in plan["duplicates"].items()
            for r in group
        ]
        return dict(
            mode="preview",
            **counts(plan),
            changes=plan["actions"],
            conflicts=plan["issues"],
            skipped=plan["excluded"],
            duplicates=dup,
        )
    if not automatic:
        require(token == plan["plan"], "PLAN_CHANGED")
    else:
        require(load(owner)["enabled"], "SYNC_OFF")
    return execute(b, plan, cancel, progress)


def run_cycle(cancel=None, progress=lambda *_: None, manual=(), token=None):
    import engine

    cancel = cancel or threading.Event()
    if manual:
        return engine.run(cancel, progress, manual)
    mirror = exchange(token=token, automatic=token is None, cancel=cancel, progress=progress)
    check(cancel)
    result = engine.run(cancel, progress, manual)
    if mirror:
        result["file_sync"] = mirror
    return result


@st.single_writer
def review_pending(token=None, cancel=None):
    # The retry plan never replays an upload. It only reconciles an existing exact row, or releases a pre-node hold.
    cancel = cancel or threading.Event()
    s = read_state()
    owner = s["owner"]
    b = Bridge(cloud.PersonalBook.open(Client(cancel), owner, cancel), owner, cancel)
    cfg = b.state
    checks = []
    held = []
    for h, v in sorted(cfg["tasks"].items()):
        op = v.get("op")
        phase = v.get("phase", op)
        label = v.get("rel") or v.get("path", "")
        record = {"source": label, "phase": phase}
        if op == "folder":
            path = v["path"]
            if path in b.paths:
                b.checkdir(b.paths[path])
            checks.append((h, dict(record, action="confirmed" if path in b.paths else "release")))
            continue
        if op != "upload":
            held.append(record)
            continue
        key = b.occupied.get((v["parent"], norm(v["name"])))
        if (
            key
            and key in b.cloud
            and b.cloud[key]["entity"] == v.get("entity")
            and matches_node(v, b.cloud[key])
        ):
            prior = [q for q, e in cfg["links"].items() if e["rel"] == v["rel"] and q != key]
            if prior and (
                prior != [v.get("supersedes")]
                or prior[0] not in b.cloud
                or cloud.stamp_for(cfg["links"][prior[0]]["file"]) != cloud.stamp_for(b.cloud[prior[0]])
            ):
                held.append(record)
                continue
            p = safe_path(b.root, v["rel"])
            if filehash(p, v["sig"], cancel) == h:
                current_remote(b, key)
                checks.append((h, dict(record, action="confirmed")))
                continue
        if phase in ("media", "verify-blob", "entity", "before-node") and not v.get("id"):
            checks.append((h, dict(record, action="release")))
        else:
            held.append(record)
    code = digest_plan(
        [owner, cfg["tasks"], b.folders, {k: cloud.stamp_for(x) for k, x in b.cloud.items()}, checks]
    )
    out = dict(plan=code, changes=[v for h, v in checks], held=held, writes=0, mode="preview")
    if token is None:
        return out
    require(code == token, "PLAN_CHANGED")
    for h, q in checks:
        v = cfg["tasks"][h]
        if v.get("op") == "upload" and q["action"] == "confirmed":
            k = b.occupied[(v["parent"], norm(v["name"]))]
            current_remote(b, k)
            if v.get("supersedes"):
                cfg["links"].pop(v["supersedes"], None)
            b.link(
                b.cloud[k],
                v["rel"],
                v["sig"],
                h,
                v.get("remote_sha", ""),
                origin="uploaded",
                also=v.get("also", ()),
            )
        del cfg["tasks"][h]
    b.save()
    return dict(out, mode="local", writes=len(checks))


def matches_node(v, x):
    return (
        (not v.get("id") or v["id"] == x["id"])
        and v["dest"] == x["folder"]
        and x["name"] == v["name"]
        and x["parent"] == v["parent"]
    )
