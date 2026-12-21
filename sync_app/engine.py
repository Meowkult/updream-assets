"""One synchronization pass. No account mutations, timers or browser APIs here."""

import base64
import collections as co
import concurrent.futures as ft
import copy
import datetime
import re
import threading
from pathlib import Path

from cloud_api import PersonalBook, can_edit, check_name, folder_items, revision
from file_bridge import cached_local, render_bindings, reuse_downloaded
from localscan import run_local
from remote import Client, preview
from render import render
from storage import (
    BASE,
    DB,
    LIB,
    TEMPLATE,
    Cancelled,
    Catalog,
    Fault,
    atomic,
    check,
    digest,
    fresh,
    join,
    jstr,
    single_writer,
    stamp,
    valid_id,
)

MESSAGES = {
    "NO_CLI": "未找到已配置的 Updream CLI",
    "AUTH_INVALID": "Updream 登录失效。请在终端重新配置 CLI 后重试",
    "WRONG_OWNER": "当前登录账号与本库不同，未导入其他账号的数据",
    "UPGRADE_REQUIRED": "Updream 要求升级 CLI",
    "NETWORK_ERROR": "服务暂时不可达",
    "UPSTREAM_ERROR": "平台服务暂时不可用",
    "PERMISSION_DENIED": "此项暂时没有读取权限",
    "PARTIAL": "返回数量不完整，沿用上次数据",
    "FORMAT_ERROR": "CLI 返回格式有变，保留缓存",
    "PAUSED": "请求暂停，保留上次记录",
    "NOT_FOUND": "原资产暂时查不到，已保留旧记录",
    "NOT_GLOBAL": "不是本账号的全局资产",
    "BAD_ID": "资产编号无效",
    "LOCAL_MISSING": "素材库目录不可用，保留上次目录",
    "LOCAL_PREVIEW": "本机预览未就绪",
    "LOCAL_READ": "本地文件正被占用或不可读",
    "PREVIEW": "部分云端预览暂不可用，稍后再试",
    "FOLDER": "文件夹路径待核实",
    "LIMIT": "数量超出单次读取上限",
    "READ": "读取未完成，已保留之前的数据",
    "CLOUD_EMPTY": "项目列表意外为空，已保留上次快照",
    "FOLDER_ID": "需要具体文件编号，文件夹编号无法列出内容",
    "UNVERIFIED": "尚未验证归属，未并入全局目录",
    "NO_SNAPSHOT": "没有可用快照",
    "BUSY": "文件正在变化，稍后重试",
    "SAVE": "本地文件无法写入，旧版仍保留",
    "RETRY": "同步尚未完成，请重试",
    "DIRECTORY": "全局目录未能完整读取，暂时仅用 CLI 核对已知文件。云端编辑已暂停",
    "BAD_NAME": "请填写有效的文件名，最多 200 个字符，不能使用斜杠等特殊字符",
    "EXTENSION": "请保留原文件扩展名",
    "NO_CHANGES": "名称和分类都没有变化",
    "DUPLICATE": "目标文件夹已有同名素材或文件夹，请换一个名称",
    "CONFLICT": "云端或本地已有新版本，未覆盖。请刷新后再编辑",
    "REPLACED": "这个编号对应的原件已变化，未改动。请先同步并核对",
    "FOLDER_CHANGED": "目标文件夹已变化，请刷新后重新选择",
    "UNCERTAIN": "未能确认云端是否保存成功。请先同步核对，不要重复提交",
    "VERIFY_FAILED": "云端读回结果与本次修改不符，请先同步核对",
    "SAVED_PENDING": "云端已保存，本地尚未完成复核或保存。请点击立即同步",
    "INVALID_ARGUMENT": "平台没有接受名称或目标文件夹，请修改后重试",
    "RATE_LIMIT": "平台请求过于频繁，请稍后同步并核对",
    "UNSUPPORTED": "当前接口不支持该操作",
    "BAD_RESPONSE": "平台返回异常，请刷新核对",
    "EDIT_OFF": "请先打开同步中心并完成一次全局目录核对",
    "EDIT_BUSY": "同步中心正在处理其他任务，结束后请再保存",
    "CLOSED": "同步窗口已关闭，请重新启动同步中心",
    "SESSION": "当前页面连接已过期，请刷新",
    "DENIED": "此页面无法提交修改，请从同步中心打开资产库",
    "BAD_EDIT": "保存请求无效，请刷新页面后重新编辑",
    "EDIT_FAILED": "修改未能完成，请先同步并核对",
}


def code(ex):
    if isinstance(ex, Fault) and ex.code in MESSAGES:
        return ex.code
    if isinstance(ex, (ValueError, IndexError, TypeError, KeyError, AttributeError)):
        return "FORMAT_ERROR"
    return "READ"


def current_size(s):
    p = s["cloud"]
    return {
        "projects": len(p),
        "assets": sum(len(t["assets"]) for t in p),
        "nodes": sum(len(t["nodes"]) for t in p),
        "edges": sum(len(t["edges"]) for t in p),
        "global": len(s["global"]),
        "local": len(s["local"]),
    }


def diffs(a, b):
    changes = []

    def push(title, key, rows):
        changes.append(dict(label=title, key=key, count=len(rows), sample=rows[:8]))

    for label, arr, key, fmt in [
        ("全局资产", "global", lambda x: x["id"], lambda x: x["name"]),
        ("个人项目", "cloud", lambda x: x["id"], lambda x: x["name"]),
        ("本机文件", "local", lambda x: x["path"], lambda x: Path(x["path"]).name),
    ]:
        old = {key(r): r for r in a[arr]}
        new = {key(r): r for r in b[arr]}
        added, removed = new.keys() - old.keys(), old.keys() - new.keys()
        moved = []
        updated = []
        if arr == "local":
            # Only pair unambiguous moves. Separate copies remain separate file paths.
            gone = co.defaultdict(list)
            arrived = co.defaultdict(list)
            for i in removed:
                gone[old[i]["sha"]].append(i)
            for i in added:
                arrived[new[i]["sha"]].append(i)
            for sha in sorted(gone.keys() & arrived.keys()):
                if len(gone[sha]) == len(arrived[sha]) == 1:
                    src, dest = gone[sha][0], arrived[sha][0]
                    removed.remove(src)
                    added.remove(dest)
                    moved.append(src + " → " + dest)
        if added:
            push(label + "新增", "add", [fmt(new[i]) for i in sorted(added)])
        if removed:
            push(label + "不再列出", "removed", [fmt(old[i]) for i in sorted(removed)])
        for i in sorted(old.keys() & new.keys()):
            x, y = old[i], new[i]
            if fmt(x) != fmt(y) and arr != "global":
                moved.append(fmt(x) + " → " + fmt(y))
            if arr == "global":
                if x["folder"] != y["folder"]:
                    moved.append(x["folder"] + "/" + fmt(x) + " → " + y["folder"] + "/" + fmt(y))
                elif fmt(x) != fmt(y):
                    moved.append(fmt(x) + " → " + fmt(y))
                if x["entity"] != y["entity"] or x["uid"] != y["uid"]:
                    updated.append(fmt(y))
            if arr == "local" and x["sha"] != y["sha"]:
                updated.append(fmt(y))
            if arr == "cloud" and any(x[f] != y[f] for f in ("edges", "assets", "nodes")):
                updated.append(fmt(y))
        if moved:
            push(label + "更名或移动", "rename", moved)
        if updated:
            push(label + "更新", "update", updated)
    for section, word in [("nodes", "画布节点"), ("assets", "项目资产")]:
        maps = [
            {n["id"]: p["name"] + " · " + n["name"] for p in s["cloud"] for n in p[section]}
            for s in (a, b)
        ]
        if maps[1].keys() - maps[0].keys():
            push(word + "新增", "add", [maps[1][i] for i in sorted(maps[1].keys() - maps[0].keys())])
        if maps[0].keys() - maps[1].keys():
            push(
                word + "不再列出",
                "removed",
                [maps[0][i] for i in sorted(maps[0].keys() - maps[1].keys())],
            )
    return changes


def work(keys, func, phase, progress, cancel, threads=3):
    keys = list(keys)
    if not keys:
        return
    progress(phase, 0, len(keys))

    def handler(k):
        check(cancel)
        try:
            return func(k), None
        except Cancelled:
            raise
        except Exception as e:
            return None, code(e)

    with ft.ThreadPoolExecutor(max_workers=threads) as pool:
        futures = {pool.submit(handler, k): k for k in keys}
        for j, f in enumerate(ft.as_completed(futures), 1):
            check(cancel)
            val, err = f.result()
            yield futures[f], val, err
            progress(phase, j, len(keys))


def make_global(r, prev):
    if prev:
        if prev.get("cloudEdited") or prev["folder"] != r.get("folder", prev["folder"]):
            r["cloudEdited"] = True
        if prev.get("size") and not r.get("size") and prev["entity"] == r.get("entity"):
            r["size"] = prev["size"]
        names = fresh(([prev["name"]] if prev["name"] != r["name"] else []) + prev.get("previous", []))
        r["previous"] = [v for v in names if v != r["name"]][:8]
        if prev.get("replaced") or prev["entity"] != r["entity"]:
            r["replaced"] = True
        if not r["uid"] and prev["uid"] and r["entity"] == prev["entity"]:
            r["uid"] = prev["uid"]
            r["thumb"] = r["thumb"] or prev["thumb"]
    return r


def synchronize(
    old,
    known,
    cancel,
    progress,
    manual=(),
    client=None,
    local=run_local,
    thumbfn=preview,
    now=None,
    book=None,
):
    api = client or Client(cancel)
    new = copy.deepcopy(old)
    pics = {}
    urls = {}
    errs = []
    warn = co.Counter()
    logged = now or stamp()

    def warning(reason, label=""):
        warn[reason] += 1
        if label and len(errs) < 14:
            errs.append(join(label, MESSAGES.get(reason, MESSAGES["READ"])))

    def stale(row, reason):
        item = copy.copy(row)
        item["stale"] = reason
        return item

    def cover(t, u, refresh=False):
        if t and u and (refresh or t not in known):
            urls[t] = u

    progress("account", 0, 1)
    cloud_ok = False
    try:
        if api.owner() != old["owner"]:
            raise Fault("WRONG_OWNER")
        cloud_ok = True
    except Cancelled:
        raise
    except Exception as ex:
        warning(code(ex), "Updream")
    progress("account", 1, 1)
    if cloud_ok:
        try:
            people = api.projects()
            if not people and old["cloud"]:
                raise Fault("CLOUD_EMPTY")
        except Cancelled:
            raise
        except Exception as ex:
            warning(code(ex), "项目列表")
            people = None
        if people is not None:
            previous = {p["id"]: p for p in old["cloud"]}
            received = {}
            for p, val, err in work(
                range(len(people)), lambda i: api.project(people[i]), "project", progress, cancel
            ):
                pid = people[p]["id"]
                if err:
                    warning(err, people[p]["name"])
                    if pid in previous:
                        received[pid] = stale(previous[pid], err)
                else:
                    proj, thumbs = val
                    received[pid] = proj
                    for t, u in thumbs.items():
                        cover(t, u)
            # Preserve project order even if the server sorts by most recent visit.
            order = fresh([p["id"] for p in old["cloud"]] + [p["id"] for p in people])
            new["cloud"] = [received[pid] for pid in order if pid in received]
            new["projectTime"] = logged
        store = {a["id"]: a for a in old["global"]}
        inventory = None
        new["fullLibrary"] = False
        if book is not None or client is None:
            try:
                progress("global", 0, 1)
                access = book or PersonalBook.open(api, old["owner"], cancel)
                folders, inventory = access.inventory()
                if not inventory and store:
                    raise Fault("PARTIAL")
                new["folders"] = folders
                new["fullLibrary"] = True
                progress("global", 1, 1)
            except Cancelled:
                raise
            except Exception as ex:
                if code(ex) == "WRONG_OWNER":
                    raise Fault("WRONG_OWNER")
                inventory = None
                warning("DIRECTORY", MESSAGES.get(code(ex), "目录读取"))
        if inventory is not None:
            manual = fresh(str(k) for k in manual if valid_id(k))
            new["accepted"] = [k for k in manual if k in inventory]
            for k in manual:
                if k not in inventory:
                    warning("NOT_GLOBAL", "补录 " + k)
            found = {}
            new["discovered"] = len(inventory.keys() - store.keys())
            new["liveCount"] = len(inventory)
            matching_preview = reuse_downloaded(new, inventory, known)
            needs = [
                k
                for k, (r, u) in inventory.items()
                if (
                    not r.get("size")
                    and (k not in store or not store[k].get("size") or store[k]["entity"] != r["entity"])
                )
            ]
            for k, val, err in work(
                needs, lambda key: api.item(key, old["owner"]), "folder", progress, cancel
            ):
                if err:
                    continue
                if val[0]["entity"] == inventory[k][0]["entity"]:
                    inventory[k][0]["size"] = val[0]["size"]
            for k in fresh(list(store) + sorted(inventory)):
                prev = store.get(k)
                if k not in inventory:
                    found[k] = stale(prev, "NOT_FOUND")
                    warning("NOT_FOUND", prev["name"])
                    continue
                row, url = inventory[k]
                if row.get("readOnly") and prev:
                    found[k] = stale(prev, "PARTIAL")
                    warning("PARTIAL", prev["name"])
                    continue
                replaced = prev and (prev.get("previewPending") or prev["entity"] != row["entity"])
                found[k] = make_global(dict(row), prev)
                if row["thumb"] not in matching_preview or replaced:
                    cover(row["thumb"], url, replaced)
                if replaced and row["thumb"]:
                    found[k]["previewPending"] = True
            new["global"] = list(found.values())
        else:
            # Only inspect IDs already listed in the catalogue, explicitly supplied, or returned by project canvases.
            candidates = fresh(
                n["source"]
                for p in new["cloud"]
                for n in p["nodes"]
                if n.get("from") == "material" and valid_id(n["source"])
            )
            manual = fresh(str(k) for k in manual if valid_id(k))
            excluded = new.setdefault("unused", {})
            candidates = [k for k in candidates if k not in store and excluded.get(k, "") < logged[:10]]
            allkeys = fresh(manual + list(store) + candidates)
            results = {}
            parents = set()
            considered = 0
            for k, val, err in work(
                allkeys, lambda k: api.item(k, old["owner"]), "global", progress, cancel
            ):
                prev = store.get(k)
                if not err and not val[0]["type"]:
                    err = "FOLDER_ID"
                if err:
                    if prev:
                        results[k] = stale(prev, err)
                        warning(err, prev["name"])
                    elif k in manual:
                        warning(err, "补录 " + k)
                    elif err in ("NOT_FOUND", "NOT_GLOBAL", "FOLDER_ID", "PERMISSION_DENIED"):
                        excluded[k] = (
                            datetime.date.fromisoformat(logged[:10]) + datetime.timedelta(days=6)
                        ).isoformat()
                    elif err != "PAUSED":
                        warning(err, "画布引用查询")
                    continue
                row, url = val
                if row["id"] != k:
                    raise Fault("BAD_ID")
                replaced = prev and (prev.get("previewPending") or prev["entity"] != row["entity"])
                results[k] = make_global(row, prev)
                parents.add(row["parent"])
                cover(row["thumb"], url, replaced)
                if replaced and row["thumb"]:
                    row["previewPending"] = True
                if k in excluded:
                    del excluded[k]
                if not prev:
                    considered += 1
            new["accepted"] = [k for k in manual if k in results and not results[k].get("stale")]
            # Resolve parent folder paths each time to follow folder renames and moves.
            pending = parents - {"", "0"}
            folders = {}
            seen = set()
            for _ in range(16):
                if not pending:
                    break
                seen.update(pending)
                nexts = set()
                for k, val, err in work(
                    sorted(pending), lambda k: api.item(k, old["owner"]), "folder", progress, cancel
                ):
                    if err or val[0]["type"]:
                        continue
                    folders[k] = val[0]
                    nexts.add(val[0]["parent"])
                pending = nexts - seen - {"", "0"}
            for k, x in results.items():
                if x.get("stale"):
                    continue
                path = []
                pid = x["parent"]
                visited = set()
                while pid and pid != "0" and pid not in visited and pid in folders:
                    visited.add(pid)
                    path.append(folders[pid]["name"])
                    pid = folders[pid]["parent"]
                if pid not in ("", "0"):
                    x["folder"] = store.get(k, {}).get("folder", "目录待核对")
                    x["stale"] = "FOLDER"
                    warning("FOLDER", x["name"])
                else:
                    x["folder"] = "/".join(reversed(path)) or "资产根目录"
            new["global"] = [results[k] for k in fresh(list(store) + sorted(results)) if k in results]
            new["discovered"] = considered
        for token, val, err in work(urls, lambda k: thumbfn(urls[k]), "preview", progress, cancel):
            if err:
                warning("PREVIEW")
                continue
            new["cache"][token], pics[token] = val
            for row in new["global"]:
                if row.get("thumb") == token:
                    row.pop("previewPending", None)
        # Avoid combining data if the operator switched accounts mid-refresh.
        try:
            if api.owner() != old["owner"]:
                raise Fault("WRONG_OWNER")
        except Cancelled:
            raise
        except Exception as ex:
            warning(code(ex), "账号复核")
            new = copy.deepcopy(old)
            pics = {}
            cloud_ok = False
    if not cloud_ok:
        new["accepted"] = []
        new["discovered"] = 0
        new["fullLibrary"] = False
    if cloud_ok and not warn:
        new["lastCloud"] = now or stamp()
    progress("local", 0, 1)
    try:
        loc, lp, local_errors = local(cached_local(old), known, progress, cancel)
        new["local"] = loc
        pics.update(lp)
        for er in local_errors:
            warning(er)
        if not local_errors:
            new["lastLocal"] = now or stamp()
    except Cancelled:
        raise
    except Exception as ex:
        warning(code(ex), "本地素材库")
    check(cancel)
    logged = now or stamp()
    new["checked"] = logged
    new["warnings"] = [
        MESSAGES.get(reason, MESSAGES["READ"]) + ("（" + str(count) + " 项）" if count > 1 else "")
        for reason, count in warn.items()
    ]
    new["errors"] = errs
    if not warn:
        new["lastOK"] = logged
    delta = diffs(old, new)
    new["changes"] = delta
    if delta:
        new["history"] = ([{"at": logged, "changes": delta}] + old.get("history", []))[:8]
    progress("pack", 0, 1)
    return new, pics


def make_html(state, images):
    render_bindings(state)
    panel = render(state, set(images))
    panel["libraryRoot"] = BASE.as_posix().rstrip("/") + "/"
    panel["folders"] = folder_items(state)
    panel["fullLibrary"] = bool(state.get("fullLibrary"))
    panel["liveCount"] = state.get("liveCount") if state.get("fullLibrary") else None
    panel["lastEdit"] = state.get("editReceipt")
    state["count"] = len(panel["items"])
    state["stats"] = current_size(state)
    state["stats"]["previews"] = sum(bool(x["thumb"]) for x in panel["items"])
    template = TEMPLATE.read_text(encoding="utf8")
    if template.count("__LIBRARY_DATA__") != 1:
        raise Fault("SAVE")
    covers = {k: digest(images[k]) for k in {x["thumb"] for x in panel["items"] if x["thumb"]}}
    state["version"] = digest(
        jstr(panel)
        + digest(template)
        + jstr(sorted(covers.items()))
        + jstr(state["warnings"])
        + jstr(state["errors"])
        + jstr(state["history"])
        + jstr(state["changes"])
        + state["checked"][:10]
    )[:18]
    for x in panel["items"]:
        if x["thumb"]:
            x["thumb"] = "data:image/jpeg;base64," + base64.b64encode(images[x["thumb"]]).decode("ascii")
    panel["date"] = (state["checked"] or stamp())[:10]
    panel["sync"] = {
        k: state.get(k)
        for k in [
            "version",
            "stats",
            "checked",
            "lastOK",
            "lastLocal",
            "lastCloud",
            "warnings",
            "errors",
            "history",
            "changes",
            "count",
        ]
    }
    payload = jstr(panel).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    if re.search(
        r"(?:boss-shjd\.biliapi\.net|i[012]\.hdslb\.com|sk-[A-Za-z0-9_-]{16,}|api_key.{0,5}[:=])",
        payload,
        re.I,
    ):
        raise Fault("SAVE")
    return template.replace("__LIBRARY_DATA__", payload)


@single_writer
def run(cancel=None, progress=lambda *_: None, manual=(), lib=LIB, dbpath=DB, **hooks):
    cancel = cancel or threading.Event()
    with Catalog(dbpath) as db:
        base = db.read()
        base.get("version")
        state, pics = synchronize(base, db.keys(), cancel, progress, manual, **hooks)
        check(cancel)
        return persist(db, base, state, pics, cancel, progress, lib)


def persist(db, base, state, pics, cancel, progress, lib):
    lib = Path(lib)
    ver = base["version"]
    allpics = db.pictures()
    allpics.update(pics)
    html = make_html(state, allpics)
    check(cancel)
    if db.read()["version"] != ver:
        raise Fault("BUSY")
    # Each replacement is atomic. The previous data and the source HTML stay usable on failure.
    raw = html.encode("utf8")
    write = (
        state["version"] != ver or not lib.is_file() or base.get("htmlHash") != digest(lib.read_bytes())
    )
    state["htmlHash"] = digest(raw) if write else base["htmlHash"]
    check(cancel)
    try:
        with db.db:
            db.stage(state, pics)
            if write:
                atomic(lib, raw)
    except OSError:
        raise Fault("SAVE") from None
    progress("pack", 1, 1)
    return {
        k: state.get(k)
        for k in [
            "count",
            "checked",
            "lastOK",
            "lastCloud",
            "lastLocal",
            "version",
            "warnings",
            "errors",
            "changes",
            "stats",
            "discovered",
            "accepted",
            "history",
            "fullLibrary",
            "liveCount",
            "editReceipt",
        ]
    }


def edit_request(state, item, target, name):
    return {
        "id": item["id"],
        "revision": revision(item),
        "name": name,
        "target": target,
        "path": state["folders"][target]["path"],
    }


def validate_request(state, req):
    if (
        not isinstance(req, dict)
        or set(req) != {"id", "revision", "name", "target", "path"}
        or any(not isinstance(v, str) for v in req.values())
    ):
        raise Fault("BAD_EDIT")
    if not state.get("fullLibrary"):
        raise Fault("EDIT_OFF")
    rid = req["id"]
    dest = req["target"]
    if not valid_id(rid) or not valid_id(dest):
        raise Fault("BAD_ID")
    row = next((x for x in state["global"] if x["id"] == rid), None)
    if row is None or not can_edit(row):
        raise Fault("UNVERIFIED")
    if req["revision"] != revision(row):
        raise Fault("CONFLICT")
    if state.get("folders", {}).get(dest, {}).get("path") != req["path"]:
        raise Fault("FOLDER_CHANGED")
    check_name(row["name"], req["name"])
    if row["name"] == req["name"] and row["parent"] == dest:
        raise Fault("NO_CHANGES")
    return row


@single_writer
def apply_edit(req, progress=lambda *_: None, dbpath=DB, lib=LIB, client=None, book=None):
    """Commit exactly one explicit user action. Scheduled pulls never call this function."""
    cancel = threading.Event()
    with Catalog(dbpath) as db:
        base = db.read()
        old = validate_request(base, req)
        cli = client or Client(cancel)
        progress("edit", 0, 4)
        if cli.owner() != base["owner"]:
            raise Fault("WRONG_OWNER")
        access = book or PersonalBook.open(cli, base["owner"], cancel)
        progress("edit", 1, 4)
        fresh_row, written = access.commit(old, req["name"], req["target"], req["path"])
        try:
            progress("edit", 2, 4)
            # Confirm through the official CLI too. Never send a second PUT automatically.
            back, _ = cli.item(old["id"], base["owner"])
            if not all(
                back.get(k) == fresh_row.get(k)
                for k in ("id", "name", "parent", "entity", "uid", "type")
            ):
                raise Fault("VERIFY_FAILED")
            if cli.owner() != base["owner"]:
                raise Fault("SAVED_PENDING")
            merged = make_global(
                {**fresh_row, "size": back.get("size") or old.get("size", 0), "cloudEdited": True}, old
            )
            state = copy.deepcopy(base)
            state["global"] = [merged if x["id"] == old["id"] else x for x in state["global"]]
            state["changes"] = changes = diffs(base, state)
            when = stamp()
            state["history"] = ([dict(at=when, changes=changes, by="local")] + state.get("history", []))[
                :8
            ]
            state["checked"] = when
            state["editReceipt"] = dict(
                id=merged["id"],
                name=merged["name"],
                path=merged["folder"],
                target=merged["parent"],
                revision=revision(merged),
                written=written,
                at=when,
                oldName=old["name"],
                oldPath=old["folder"],
                oldTarget=old["parent"],
            )
            progress("edit", 3, 4)
            res = persist(db, base, state, {}, cancel, lambda *_: None, lib)
            progress("edit", 4, 4)
            return res
        except Fault as e:
            if e.code == "VERIFY_FAILED":
                raise
            raise Fault("SAVED_PENDING") from None
        except Exception:
            raise Fault("SAVED_PENDING") from None
