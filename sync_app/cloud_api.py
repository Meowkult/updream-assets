"""Personal Updream asset metadata. Fixed service host. No cookies, browser state, secrets in output, or redirects."""

import http.client
import json
import os
import re
import threading
import urllib.error as ue
import urllib.parse as param
import urllib.request as url
from pathlib import Path

from remote import NoRedirect
from storage import Fault, check, digest, safe, valid_id


def _authorization():
    secret = os.environ.get("UPDREAM_API_KEY")
    if not secret:
        try:
            config = json.loads((Path.home() / ".updream" / "cli.json").read_text(encoding="utf-8-sig"))
            secret = config.get("api_key") or config.get("apiKey")
        except (OSError, ValueError, TypeError, AttributeError):
            raise Fault("AUTH_INVALID") from None
    if not isinstance(secret, str) or not re.fullmatch(r"sk-[!-~]{8,512}", secret.strip()):
        raise Fault("AUTH_INVALID")
    return "Bearer " + secret.strip()


class PersonalAPI:
    def __init__(self, cancel=None):
        self.cancel = cancel or threading.Event()
        self._header = _authorization()
        self._opener = url.build_opener(NoRedirect)

    def _request(self, route, body=None):
        check(self.cancel)
        if body is None:
            if not re.fullmatch(r"(?:[1-9][0-9]{0,20}|(?:tree|files)\?[A-Za-z0-9_&=.%\-]+)", route):
                raise Fault("BAD_ID")
        elif (
            not valid_id(route)
            or not isinstance(body, dict)
            or not body
            or set(body) - {"name", "parent_id"}
        ):
            raise Fault("BAD_ID")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = url.Request(
            "https://www.updream.cn/api/asset-nodes/" + route,
            data=data,
            method="GET" if data is None else "PUT",
        )
        req.add_unredirected_header("Authorization", self._header)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "PersonalCatalog/1.0")
        if data is not None:
            req.add_header("Content-Type", "application/json; charset=utf-8")
        try:
            with self._opener.open(req, timeout=17) as response:
                if response.status == 204:
                    return {}
                cap = 24 * 1024 * 1024
                raw = response.read(cap + 1)
                if len(raw) > cap:
                    raise Fault("LIMIT")
        except ue.HTTPError as e:
            code = e.code
            e.close()
            raise Fault(
                {
                    400: "INVALID_ARGUMENT",
                    401: "AUTH_INVALID",
                    403: "PERMISSION_DENIED",
                    404: "NOT_FOUND",
                    405: "UNSUPPORTED",
                    409: "CONFLICT",
                    413: "LIMIT",
                    422: "INVALID_ARGUMENT",
                    426: "UPGRADE_REQUIRED",
                    429: "RATE_LIMIT",
                }.get(code, "UPSTREAM_ERROR" if code >= 500 else "BAD_RESPONSE")
            ) from None
        except (ue.URLError, OSError, TimeoutError, http.client.HTTPException):
            raise Fault("NETWORK_ERROR") from None
        try:
            obj = json.loads(raw)
        except ValueError:
            raise Fault("FORMAT_ERROR") from None
        if not isinstance(obj, (dict, list)):
            raise Fault("FORMAT_ERROR")
        return obj

    def get(self, number):
        if not valid_id(number):
            raise Fault("BAD_ID")
        return self._request(str(number))

    def folders(self, account):
        if not valid_id(account):
            raise Fault("WRONG_OWNER")
        p = param.urlencode(dict(owner_type="user", owner_id=account, include_files="true"))
        return self._request("tree?" + p)

    def files(self, account, offset):
        if not valid_id(account) or not isinstance(offset, int) or not 0 <= offset <= 100000:
            raise Fault("LIMIT")
        p = param.urlencode(dict(owner_type="user", owner_id=account, limit=500, offset=offset))
        return self._request("files?" + p)

    def change(self, number, patch):
        return self._request(str(number), patch)


def identity(owner, cli):
    v = cli.ask("auth", "status")
    key = str((v.get("user") or {}).get("id", ""))
    if not v.get("authenticated") or not valid_id(key):
        raise Fault("AUTH_INVALID")
    if digest("updream-user/" + key) != owner:
        raise Fault("WRONG_OWNER")
    return key


def folder_index(tree):
    folders = {}

    def add(nodes, parent="0", prefix="", depth=0):
        if depth > 32:
            raise Fault("PARTIAL")
        if not isinstance(nodes, list):
            raise Fault("FORMAT_ERROR")
        for f in nodes:
            key = str(f["id"])
            if (
                not valid_id(key)
                or key in folders
                or f.get("node_type") != "folder"
                or str(f.get("parent_id", "0")) != parent
            ):
                raise Fault("PARTIAL")
            name = safe(f.get("name"))
            if not name or "/" in name:
                raise Fault("FORMAT_ERROR")
            path = prefix + name
            folders[key] = dict(id=key, parent=parent, name=name, path=path)
            add(f.get("children") or [], key, path + "/", depth + 1)

    add(tree["nodes"])
    return folders


def check_name(original, new):
    if (
        not isinstance(new, str)
        or new.strip() != new
        or not new
        or new in (".", "..")
        or new.endswith(".")
    ):
        raise Fault("BAD_NAME")
    if (
        re.search(r'[/\\:*?"<>|\x00-\x1f\x7f]', new)
        or safe(new) != new
        or len(new.encode("utf-16-le")) > 400
    ):
        raise Fault("BAD_NAME")
    ext = Path(original).suffix
    if ext and not new.endswith(ext):
        raise Fault("EXTENSION")
    if ext and (not new[: -len(ext)].strip() or new[: -len(ext)].strip() in (".", "..")):
        raise Fault("BAD_NAME")
    return new


def stamp_for(row):
    # No raw URLs or credentials in any data leaving this adapter.
    fields = ("id", "name", "parent", "entity", "uid", "mtime", "folder")
    return {k: str(row.get(k) or "") for k in fields}


def folder_path(folders, number):
    if number == "0":
        return "资产根目录"
    if number not in folders:
        raise Fault("FOLDER")
    return folders[number]["path"]


class PersonalBook:
    def __init__(self, service, account, binding):
        if not valid_id(account) or digest("updream-user/" + str(account)) != binding:
            raise Fault("WRONG_OWNER")
        self.api = service
        self.account = str(account)

    @classmethod
    def open(cls, cli, owner, cancel=None):
        key = identity(owner, cli)
        return cls(PersonalAPI(cancel), key, owner)

    def validate(self, info, number=None, node="file"):
        if (
            not isinstance(info, dict)
            or str(info.get("owner_id")) != self.account
            or info.get("owner_type") != "user"
        ):
            raise Fault("WRONG_OWNER")
        if info.get("is_deleted") is not False or info.get("node_type") != node:
            raise Fault("NOT_FOUND")
        if not valid_id(info.get("id")) or number and str(info["id"]) != str(number):
            raise Fault("BAD_ID")
        if str(info.get("parent_id")) != "0" and not valid_id(info.get("parent_id")):
            raise Fault("FOLDER")
        return info

    def row(self, asset, folders, prior=None):
        from storage import uid

        self.validate(asset)
        parent = str(asset["parent_id"])
        mime = (asset.get("mime_type") or "file").split("/")[0]
        kind = mime if mime in ("image", "audio", "video") else "file"
        u = asset.get("url") or ""
        thumb = u if kind == "image" else (asset.get("thumb_url") or "")
        name = safe(asset.get("name"))
        entity = str(asset.get("file_entity_id") or "")
        stamp = str(asset.get("mtime") or "")[:19]
        out = dict(
            id=str(asset["id"]),
            name=name,
            type=kind,
            uid=uid(u),
            thumb=uid(thumb),
            entity=entity,
            date=str(asset.get("ctime") or "")[:10],
            size=asset.get("file_size") or 0,
            parent=parent,
            mtime=stamp,
            folder=folder_path(folders, parent),
        )
        if not u and prior and prior.get("entity") == entity and prior.get("id") == out["id"]:
            out.update(uid=prior["uid"], thumb=prior["thumb"])
        if name != asset.get("name") or not name or not valid_id(entity) or not stamp or not out["uid"]:
            out["readOnly"] = True
        return out, thumb

    def inventory(self):
        tree = self.api.folders(self.account)
        folders = folder_index(tree)
        rows = {}
        total = None
        while True:
            page = self.api.files(self.account, len(rows))
            if total is None:
                total = int(page["total"])
            if total < 0 or total > 100000 or int(page["total"]) != total:
                raise Fault("PARTIAL")
            chunk = page["nodes"] or []
            for asset in chunk:
                self.validate(asset)
                k = str(asset["id"])
                if k in rows or k in folders:
                    raise Fault("PARTIAL")
                rows[k] = self.row(asset, folders)
            if len(rows) >= total or not chunk:
                break
        if total != len(rows) or ("total" in tree and int(tree["total"]) != total):
            raise Fault("PARTIAL")
        return folders, rows

    def exact(self, number, folders, prior=None):
        return self.row(self.validate(self.api.get(number), number), folders, prior)[0]

    def commit(self, expected, new_name, target, target_path):
        """Only a single existing personal file. Check version, owner, folder and uniqueness immediately before writing."""
        key = expected["id"]
        if not valid_id(key) or not valid_id(target):
            raise Fault("BAD_ID")
        check_name(expected["name"], new_name)
        folders, rows = self.inventory()
        if key not in rows:
            raise Fault("NOT_FOUND")
        if folder_path(folders, target) != target_path:
            raise Fault("FOLDER_CHANGED")
        item = rows[key][0]
        if item.get("readOnly") or expected.get("readOnly") or expected.get("stale"):
            raise Fault("UNVERIFIED")
        if (
            not expected["entity"]
            or item["entity"] != expected["entity"]
            or item["uid"] != expected["uid"]
        ):
            raise Fault("REPLACED")

        def matches(a):
            return (
                a["name"] == new_name
                and a["parent"] == target
                and a["entity"] == expected["entity"]
                and a["uid"] == expected["uid"]
            )

        if matches(item) and matches(self.exact(key, folders, item)):
            return item, False
        if stamp_for(item) != stamp_for(expected):
            raise Fault("CONFLICT")
        for other, _ in rows.values():
            if (
                other["id"] != key
                and other["parent"] == target
                and other["name"].casefold() == new_name.casefold()
            ):
                raise Fault("DUPLICATE")
        for other in folders.values():
            if other["parent"] == target and other["name"].casefold() == new_name.casefold():
                raise Fault("DUPLICATE")
        f = self.validate(self.api.get(target), target, "folder")
        if f["name"] != folders[target]["name"] or str(f["parent_id"]) != folders[target]["parent"]:
            raise Fault("FOLDER_CHANGED")
        body = {}
        if new_name != expected["name"]:
            body["name"] = new_name
        if target != expected["parent"]:
            body["parent_id"] = target
        if not body:
            raise Fault("NO_CHANGES")
        fresh = self.exact(key, folders, item)
        if fresh.get("readOnly") or stamp_for(fresh) != stamp_for(expected):
            raise Fault("CONFLICT")
        # Never retry a write on an ambiguous network failure. A read can safely confirm the outcome.
        uncertain = False
        try:
            self.api.change(key, body)
        except Fault as e:
            if e.code not in ("NETWORK_ERROR", "FORMAT_ERROR", "UPSTREAM_ERROR"):
                raise
            uncertain = True
        try:
            after = self.exact(key, folders, item)
        except Exception:
            raise Fault("UNCERTAIN") from None
        if not matches(after) or after.get("readOnly"):
            raise Fault("UNCERTAIN" if uncertain else "VERIFY_FAILED")
        return after, True


def revision(row):
    from storage import jstr

    return digest(jstr(stamp_for(row)))[:32]


def folder_items(state):
    return sorted(
        (dict(id=f["id"], path=f["path"]) for f in state.get("folders", {}).values()),
        key=lambda f: (f["path"], f["id"]),
    )


def can_edit(row):
    return not (row.get("stale") or row.get("readOnly")) and bool(
        valid_id(row.get("entity"))
        and row.get("uid")
        and row.get("mtime")
        and valid_id(row.get("parent"))
    )


def cloud_fields(row):
    return dict(
        folderId=row["parent"],
        revision=revision(row),
        canEdit=can_edit(row),
        suffix=Path(row["name"]).suffix,
    )
