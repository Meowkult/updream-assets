"""Codex entry point for the Windows Updream catalogue, with an offline example."""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path

EDIT_FIELDS = {"id", "name", "folder"}


class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def bind(command):
    """Load code from this trusted installation, never from a configured media directory."""
    global st, engine, api, render, ROOT, filesync
    override = os.environ.get("UPDREAM_ASSETS_HOME")
    base = Path(override) if override else Path(__file__).resolve().parents[1]
    if not base.is_absolute() or str(base).startswith("\\"):
        raise Problem("LOCATION", "请指定可信的本机程序目录。")
    code = (base / "sync_app").resolve()
    required = ("engine.py", "storage.py", "cloud_api.py", "library.html", "render.py")
    if not all((code / name).is_file() for name in required):
        raise Problem("LOCATION", "找不到同步中心，请完整安装发布包，或核对 UPDREAM_ASSETS_HOME。")
    sys.path.insert(0, str(code))
    import cloud_api as api
    import engine
    import storage as st
    from render import render

    ROOT = st.ROOT
    if getattr(st, "CODE", ROOT) != code or not hasattr(st, "single_writer"):
        raise Problem("VERSION", "同步中心需要支持只读访问和跨进程写锁。")
    if not st.DB.is_file():
        raise Problem("UNCONFIGURED", "请先在本机打开 Start.cmd 或运行 scripts/center.py init。")
    if command in ("mirror", "reconcile", "sync-mode", "file-status"):
        if not (code / "reconcile.py").is_file():
            raise Problem("VERSION", "原文件同步需要支持该功能的同步中心。")
        import reconcile as filesync


def fail(e):
    if isinstance(e, Problem):
        return {"code": e.code, "message": str(e)}
    if "engine" in globals() and isinstance(e, engine.Fault):
        if e.code in (
            "PLAN_CHANGED",
            "LOCAL_CHANGED",
            "CONTENT_CHANGED",
            "PENDING",
            "BAD_BINDINGS",
            "UNSAFE_ROOT",
        ):
            return {
                "code": e.code,
                "message": "请用 file-status --details 和 reconcile 核对状态，暂勿重复提交。",
            }
        return {"code": e.code, "message": engine.MESSAGES.get(e.code, "请重新核对云端状态。")}
    if isinstance(e, (OSError, sqlite3.Error)):
        return {"code": "IO", "message": "索引或依赖文件暂不可用，请检查同步中心。"}
    return {"code": "FAILED", "message": "操作未能完成，请先核对状态，不要重放修改。"}


def snapshot():
    with st.Catalog(readonly=True) as db:
        return db.read()


class MemoryState(dict):
    """Read-only cards. No application imports, disk catalogue, network or writes."""


def example():
    folder = {"id": "10", "path": "示例图库/风景", "parent": "1"}
    project = {
        "id": "20",
        "name": "示例短片",
        "assets": [{"id": "101"}],
        "nodes": [
            {"id": "201", "name": "开场参考", "source": "101", "from": "material", "invalid": False}
        ],
        "edges": [{"from": "201", "to": "202"}],
    }
    project["nodes"].append(
        {"id": "202", "name": "开场镜头", "source": "", "from": "text", "invalid": False}
    )
    files, items = [], []
    for key, name in [("101", "日落海岸.png"), ("102", "雨后山谷.png")]:
        files.append({"id": key, "name": name, "parent": folder["id"]})
        sources = [
            {
                "pid": "global",
                "asset": key,
                "original": name,
                "path": folder["path"],
                "origin": "演示文件",
                "canEdit": False,
            }
        ]
        if key == "101":
            sources.append(
                {
                    "pid": project["id"],
                    "asset": key,
                    "node": "201",
                    "origin": "演示引用",
                    "usedBy": ["开场镜头"],
                    "prompt": "暖色海面，远处有一艘帆船。",
                }
            )
        items.append(
            {
                "id": "demo-" + key,
                "name": name,
                "type": "图片",
                "category": "场景",
                "tags": ["风景"],
                "flags": [],
                "refs": len(sources) - 1,
                "sources": sources,
            }
        )
    return MemoryState(
        {
            "checked": None,
            "fullLibrary": False,
            "count": len(items),
            "global": files,
            "cloud": [project],
            "items": items,
            "folders": {"1": {"id": "1", "path": "示例图库", "parent": "0"}, "10": folder},
        }
    )


def cli_text(value):
    """Drop links, obvious credentials and control characters from displayed CLI fields."""
    if not isinstance(value, str):
        return ""
    value = re.sub(
        r"(?i)(?:https?|blob|data|s3):\S+|(?:bearer\s+|sk-|github_pat_|gh[pousr]_)\S+", "[已隐藏]", value
    )
    if "@" in value:
        value = re.sub(r"[^\s@]{1,100}@[^\s@]{1,200}\.[^\s@]{1,40}", "[已隐藏]", value)
    value = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "[已隐藏]", value)
    return "".join(c for c in value if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))


def cli_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,20}", str(value)):
        raise ValueError()
    return str(value)


def cli_snapshot(a):
    """Read one asset list page or a full canvas directly from CLI stdout."""
    if a.command not in ("search", "show"):
        raise Problem("CLI_READ_ONLY", "管道模式仅支持 search 和 show，不会写入或调用同步中心。")
    if a.command == "search" and (
        a.scope not in ("all", "project") or a.folder or a.flagged or a.duplicates or a.category
    ):
        raise Problem("CLI_FILTER", "管道模式可按关键词、项目 ID 和媒体类型筛选，不支持全局目录或查重。")
    try:
        size = 32 * 1024 * 1024
        raw = sys.stdin.buffer.read(size + 1)
        if len(raw) > size:
            raise Problem("CLI_LIMIT", "输入超过 32 MiB，请减少单页记录或使用本机索引。")
        payload = json.loads(raw.decode("utf-8-sig"))
        if payload.get("ok") is not True:
            raise Problem("CLI_FAILED", "上游 CLI 未成功，先在本机核对命令和登录状态。")
        data = payload["data"]
        pid = cli_id(data["project_id"])
        canvas = "nodes" in data
        if canvas == ("assets" in data):
            raise ValueError()
        rows = data["nodes" if canvas else "assets"]
        if not isinstance(rows, list):
            raise ValueError()
        total = int(data["node_count" if canvas else "total"])
        if total < len(rows) or (canvas and total != len(rows)):
            raise ValueError()
        lookup = {cli_id(r["id"]): r for r in rows}
        if len(lookup) != len(rows):
            raise ValueError()
        incoming = collections.defaultdict(list)
        outgoing = collections.defaultdict(list)
        if canvas:
            edges = data["connections"]
            if not isinstance(edges, list) or len(edges) != int(data["connection_count"]):
                raise ValueError()
            for edge in edges:
                source, target = cli_id(edge["from_node_id"]), cli_id(edge["to_node_id"])
                if (
                    source not in lookup
                    or target not in lookup
                    or edge["is_reference"] not in (True, False)
                ):
                    raise ValueError()
                if edge["is_reference"]:
                    incoming[target].append(source)
                    outgoing[source].append(target)
        items = []
        label = "node" if canvas else "asset"
        kinds = {"image": "图片", "video": "视频", "audio": "音频", "text": "文本", "file": "文件"}
        for key, row in lookup.items():
            name = cli_text(row.get("name")) or key
            kind = kinds.get(row["node_type" if canvas else "type"], "其他")
            src = {
                "pid": pid,
                label: key,
                "original": name,
                "origin": "画布节点" if canvas else "项目素材",
            }
            if canvas:
                src.update(inputs=incoming[key], usedBy=outgoing[key])
                if getattr(a, "in_text", False) or getattr(a, "prompts", False):
                    src["prompt"] = cli_text(row.get("prompt"))
            items.append(
                {
                    "id": label + "-" + key,
                    "name": name,
                    "type": kind,
                    "category": "",
                    "tags": [],
                    "flags": [],
                    "refs": len(outgoing[key]),
                    "sources": [src],
                }
            )
        info = {
            "input": "canvas" if canvas else "assets",
            "project_id": pid,
            "received": len(rows),
            "reported_total": total,
            "partial": len(rows) < total,
        }
        return MemoryState(
            {
                "checked": None,
                "global": [],
                "folders": {},
                "items": items,
                "cloud": [{"id": pid, "name": pid, "nodes": []}],
                "cli_info": info,
            }
        )
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError, RecursionError):
        raise Problem(
            "CLI_FORMAT", "请传入一份完整的 UTF-8 JSON，来自 asset list 或 canvas inspect --full。"
        ) from None


def summary(s):
    return {
        "snapshot": s.get("checked"),
        "last_complete": s.get("lastOK"),
        "last_cloud": s.get("lastCloud"),
        "full_library": bool(s.get("fullLibrary")),
        "cloud_files": s.get("liveCount") if s.get("fullLibrary") else None,
        "indexed": s.get("count"),
        "folders": len(s.get("folders", {})),
        "sources": s.get("stats"),
        "warnings": s.get("warnings", []),
    }


def norm(value):
    return unicodedata.normalize("NFKC", str(value or "")).casefold().strip()


def unique(rows, key, query, label):
    values = list(rows)
    ids = [x for x in values if x["id"] == query]
    found = ids or [x for x in values if norm(x[key]) == norm(query)]
    if len(found) != 1:
        raise Problem(
            "AMBIGUOUS" if found else "NOT_FOUND",
            label + ("有多个匹配，请用精确编号。" if found else "未找到，请先核对完整路径或编号。"),
        )
    return found[0]


def list_folders(s):
    active = collections.Counter(x["parent"] for x in s["global"] if not x.get("stale"))
    totals = collections.Counter()
    for key, count in active.items():
        seen = set()
        while key in s.get("folders", {}) and key not in seen:
            seen.add(key)
            totals[key] += count
            key = s["folders"][key]["parent"]
    if isinstance(s, MemoryState):
        folders = [{"id": f["id"], "path": f["path"]} for f in s["folders"].values()]
    else:
        folders = api.folder_items(s)
    return [{**f, "files": active[f["id"]], "with_children": totals[f["id"]]} for f in folders]


def full_folder(s, query):
    return unique(s.get("folders", {}).values(), "path", query, "云端文件夹")


def global_info(x):
    return {
        "id": x["id"],
        "name": x["name"],
        "folder": x["folder"],
        "folder_id": x["parent"],
        "kind": x["type"],
        "modified": x["mtime"],
        "stale": bool(x.get("stale")),
        "previous": x.get("previous", []),
    }


def cards(s):
    if isinstance(s, MemoryState):
        return s["items"]
    with st.Catalog(readonly=True) as db:
        keys = db.keys()
    return render(s, keys)["items"]


def global_sources(card):
    return [v for v in card["sources"] if v["pid"] == "global"]


def brief(card, names):
    refs = card["sources"]
    return {
        "index_id": card["id"],
        "title": card["name"],
        "kind": card["type"],
        "category": card["category"],
        "reference_count": card["refs"],
        "global_files": [
            {
                "id": v["asset"],
                "name": v["original"],
                "folder": v["path"],
                "verified": bool(v.get("canEdit")),
            }
            for v in global_sources(card)
        ],
        "local_files": sum(v["pid"] == "local" for v in refs),
        "projects": list(dict.fromkeys(names[v["pid"]] for v in refs if v["pid"] in names)),
        "flagged": bool(card["flags"]),
    }


def select_card(s, identifier):
    found = [
        x
        for x in cards(s)
        if x["id"] == identifier
        or any(identifier in (v.get("asset"), v.get("node")) for v in x["sources"])
    ]
    if not identifier or len(found) != 1:
        raise Problem("NOT_UNIQUE", "请使用唯一索引 ID、素材 ID 或画布节点 ID。")
    return found[0]


def detail(s, a):
    card = select_card(s, a.id)
    names = {x["id"]: x["name"] for x in s["cloud"]}
    cloud_ids = {x["asset"] for x in global_sources(card)}
    used = [
        {
            "project_id": p["id"],
            "project": p["name"],
            "node_id": n["id"],
            "node": n["name"],
            "asset_id": n["source"],
            "invalid": n["invalid"],
        }
        for p in s["cloud"]
        for n in p["nodes"]
        if n["from"] == "material" and n.get("source") in cloud_ids
    ]
    sources = []
    for src in card["sources"]:
        take = [
            "pid",
            "origin",
            "original",
            "asset",
            "node",
            "inputs",
            "usedBy",
            "path",
            "before",
            "detail",
        ]
        if a.prompts:
            take.extend(("prompt", "draft"))
        line = {k: src[k] for k in take if src.get(k)}
        if src["pid"] in names:
            line["project"] = names[src["pid"]]
        sources.append(line)
    return {
        **brief(card, names),
        "tags": card["tags"],
        "flags": card["flags"],
        "asset_id_references": used,
        "sources": sources,
    }


def search(s, a):
    pid = unique(s["cloud"], "name", a.project, "项目")["id"] if a.project else None
    folder = full_folder(s, a.folder)["path"] if a.folder else None
    names = {p["id"]: p["name"] for p in s["cloud"]}
    terms = norm(" ".join(a.terms)).split()
    ranked = []
    for x in cards(s):
        refs = x["sources"]
        gl = global_sources(x)
        local = [v for v in refs if v["pid"] == "local"]
        projects = [v for v in refs if v["pid"] in names]
        scope = {"global": gl, "local": local, "project": projects, "all": refs}[a.scope]
        if not scope or (pid and not any(v["pid"] == pid for v in projects)):
            continue
        if folder and not any(v["path"] == folder or v["path"].startswith(folder + "/") for v in gl):
            continue
        duplicate = {
            "global": len(gl) > 1,
            "local": len(local) > 1,
            "project": len({(v["pid"], v["asset"]) for v in projects if v.get("asset")}) > 1,
            "all": len(gl) > 1 or len(local) > 1,
        }
        if a.duplicates and not duplicate[a.scope]:
            continue
        if a.flagged and not x["flags"]:
            continue
        if a.category and norm(a.category) != norm(x["category"]):
            continue
        if a.kind and a.kind != x["type"]:
            continue
        labels = [x["name"], x["id"], x["category"], *x["tags"]]
        exact = [x["id"]]
        extra = [x.get("note", "")]
        for v in refs:
            labels += [v.get(k, "") for k in ("original", "before", "path", "asset", "node")]
            exact += [v.get(k, "") for k in ("original", "asset", "node")]
            extra.extend((names.get(v["pid"], ""), v["pid"], v.get("detail", "")))
            if a.in_text:
                extra += [
                    v.get("prompt", ""),
                    v.get("draft", ""),
                    *v.get("usedBy", []),
                    *v.get("inputs", []),
                ]
        head = norm(" ".join(labels))
        hay = head + " " + norm(" ".join(extra))
        if not all(w in hay for w in terms):
            continue
        score = 6 * sum(w in head for w in terms) + 12 * int(
            bool(terms) and " ".join(terms) in {norm(z) for z in exact + [x["name"]]}
        )
        ranked.append((score, x))
    ranked.sort(key=lambda pair: -pair[0])
    selected = ranked[a.offset : a.offset + a.limit]
    return {
        "total_cards": len(ranked),
        "global_file_count": sum(
            1
            for _, x in ranked
            for v in global_sources(x)
            if not folder or v["path"] == folder or v["path"].startswith(folder + "/")
        ),
        "local_file_count": sum(1 for _, x in ranked for v in x["sources"] if v["pid"] == "local"),
        "offset": a.offset,
        "more": a.offset + len(selected) < len(ranked),
        "items": [brief(x, names) for _, x in selected],
    }


def preview(s, number):
    card = select_card(s, number)
    with st.Catalog(readonly=True) as db:
        rec = db.db.execute("SELECT body FROM previews WHERE id=?", (card["thumb"],)).fetchone()
    if not rec or not rec[0].startswith(b"\xff\xd8") or not rec[0].endswith(b"\xff\xd9"):
        raise Problem("NO_PREVIEW", "这张卡片暂无缓存预览。")
    with tempfile.NamedTemporaryFile(
        prefix="updream-" + card["id"] + "-", suffix=".jpg", delete=False
    ) as out:
        out.write(rec[0])
    return {"index_id": card["id"], "preview": out.name, "source": "cached_thumbnail"}


def compare_live(s, key):
    cancel = threading.Event()
    cli = engine.Client(cancel)
    remote = api.PersonalBook.open(cli, s["owner"], cancel)
    dirs, rows = remote.inventory()
    if cli.owner() != s["owner"]:
        raise st.Fault("WRONG_OWNER")
    current = {k: v[0] for k, v in rows.items()}
    old = {x["id"]: x for x in s["global"]}

    def difference(k):
        if k not in current:
            return "not_listed"
        if k not in old:
            return "new"
        if api.revision(old[k]) != api.revision(current[k]) or old[k].get("stale"):
            return "changed"
        return "same"

    if key:
        if key not in old and key not in current:
            raise st.Fault("NOT_FOUND")
        return {
            "difference": difference(key),
            "cloud": global_info(current[key]) if key in current else None,
            "snapshot_item": global_info(old[key]) if key in old else None,
        }
    diffs = [
        {"id": k, "difference": difference(k), "name": (current.get(k) or old[k])["name"]}
        for k in sorted(set(current) | set(old))
        if difference(k) != "same"
    ]
    folder_changes = sum(
        dirs.get(k) != s.get("folders", {}).get(k) for k in set(dirs) | set(s.get("folders", {}))
    )
    return {
        "cloud_files": len(rows),
        "cloud_folders": len(dirs),
        "file_differences": len(diffs),
        "folder_differences": folder_changes,
        "first_differences": diffs[:40],
    }


def value_name(original, proposed):
    if proposed is None:
        return original
    ext = Path(original).suffix
    if ext and not Path(proposed).suffix and proposed and not proposed.endswith("."):
        proposed += ext
    return api.check_name(original, proposed)


def batch_rows():
    def unambiguous(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError()
        return obj

    try:
        raw = sys.stdin.buffer.read(1048577)
        if len(raw) > 1048576:
            raise ValueError()
        batch = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unambiguous)
        if not isinstance(batch, list) or not batch:
            raise ValueError()
        return batch
    except (ValueError, TypeError, RecursionError):
        raise Problem(
            "BAD_BATCH", "请通过标准输入传入 UTF-8 JSON 数组。每项含字符串 id，以及 name 或 folder。"
        ) from None


def action_rows(s, a):
    if a.command == "batch":
        return batch_rows()
    if a.command == "undo":
        r = s.get("editReceipt") or {}
        if not r.get("id") or not r.get("written"):
            raise Problem("NO_UNDO", "没有可撤销的最近一次云端保存。")
        entry = next((x for x in s["global"] if x["id"] == r["id"]), None)
        if not entry or api.revision(entry) != r["revision"]:
            raise st.Fault("CONFLICT")
        if s.get("folders", {}).get(r["oldTarget"], {}).get("path") != r["oldPath"]:
            raise st.Fault("FOLDER_CHANGED")
        return [dict(id=r["id"], name=r["oldName"], folder=r["oldTarget"])]
    return [{k: v for k, v in {"id": a.id, "name": a.name, "folder": a.folder}.items() if v is not None}]


def prepare(s, rows, mode):
    groups = {r["id"]: r for r in s["global"]}
    occupied = {(x["parent"], norm(x["name"])) for x in s.get("folders", {}).values()}
    intended = set()
    selected = set()
    actions, report = [], []
    for r in rows:
        if (
            not isinstance(r, dict)
            or not set(r) <= EDIT_FIELDS
            or "id" not in r
            or len(r) < 2
            or any(not isinstance(x, str) or not x.strip() for x in r.values())
        ):
            raise st.Fault("BAD_EDIT")
        key = r["id"]
        if key in selected:
            raise Problem("REPEATED_ID", "同一份云端文件只允许出现一次，请合并它的名称和目录修改。")
        if key not in groups or not st.valid_id(key):
            raise Problem(
                "NOT_GLOBAL", "只能使用单个全局文件的数字 ID，不能用合并卡片、节点或项目文件编号。"
            )
        selected.add(key)
        original = groups[key]
        target = full_folder(s, r["folder"])["id"] if "folder" in r else original["parent"]
        if target not in s.get("folders", {}):
            raise st.Fault("FOLDER_CHANGED")
        new_name = value_name(original["name"], r.get("name"))
        req = engine.edit_request(s, original, target, new_name)
        engine.validate_request(s, req)
        loc = (target, norm(new_name))
        if (
            loc in occupied
            or loc in intended
            or any(
                x["id"] != key and not x.get("stale") and (x["parent"], norm(x["name"])) == loc
                for x in groups.values()
            )
        ):
            raise st.Fault("DUPLICATE")
        intended.add(loc)
        actions.append(req)
        report.append(
            {
                "id": key,
                "before": {"name": original["name"], "folder": original["folder"]},
                "after": {"name": new_name, "folder": req["path"]},
            }
        )
    identity = st.jstr([mode, s["owner"], actions]).encode("utf8")
    return actions, report, hashlib.sha256(identity).hexdigest()[:24]


def publish():
    """A running desktop client watches the database and owns its own status file."""
    import msvcrt

    try:
        with (ROOT / "session.lock").open("r+b") as lock:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return
            try:
                s = snapshot()
                st.live(
                    dict(
                        status="stopped",
                        version=s["version"],
                        checked=s["checked"],
                        lastOK=s.get("lastOK"),
                        lastCloud=s.get("lastCloud"),
                        lastLocal=s.get("lastLocal"),
                        warnings=len(s.get("warnings", [])),
                    )
                )
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    except (OSError, RuntimeError, sqlite3.Error):
        pass


def edit(s, a):
    actions, report, token = prepare(s, action_rows(s, a), a.command)
    if a.apply is None:
        return {"mode": "preview", "writes": 0, "count": len(report), "changes": report, "plan": token}
    if a.apply != token:
        raise Problem("PLAN_CHANGED", "预览和提交的内容或素材版本不同。请重新预览，不要自动覆盖。")
    results = []
    for index, req in enumerate(actions):
        try:
            result = engine.apply_edit(req)
            receipt = result["editReceipt"]
            if not (
                receipt["id"] == req["id"]
                and receipt["name"] == req["name"]
                and receipt["target"] == req["target"]
                and receipt["path"] == req["path"]
            ):
                raise st.Fault("VERIFY_FAILED")
            results.append(
                {**report[index], "written": receipt["written"], "verified_at": receipt["at"]}
            )
        except Exception as exc:
            if results:
                publish()
            return {
                "ok": False,
                "mode": "apply",
                "verified": results,
                "stopped_at": req["id"],
                "not_attempted": [x["id"] for x in actions[index + 1 :]],
                "error": fail(exc),
            }
    publish()
    return {"mode": "apply", "verified": results, "writes": sum(r["written"] for r in results)}


def arguments():
    p = argparse.ArgumentParser(
        description="Updream 创作资产库。改名、移动和单次原文件同步先预览，sync-mode 切换本机模式。",
        allow_abbrev=False,
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--demo",
        action="store_true",
        help="使用虚构数据，限 status、folders、projects、search、show，不加载本机资产库",
    )
    mode.add_argument(
        "--from-cli",
        action="store_true",
        help="从标准输入只读接收 Updream CLI 项目素材或画布 JSON，限 search 和 show",
    )
    sub = p.add_subparsers(dest="command", required=True)

    def cmd(name, help_):
        return sub.add_parser(name, help=help_, allow_abbrev=False)

    cmd("status", "上次同步时间、索引规模和警告")
    fs = cmd("file-status", "本地的双向文件状态、超限项目与未确认传输")
    fs.add_argument("--details", action="store_true", help="显示本地相对路径与云端位置")
    fs.add_argument("--offset", type=int, default=0)
    fs.add_argument("--limit", type=int, default=25)
    for key, description in [
        ("mirror", "原文件双向预览。使用本次 --apply 码后同步原件与位置"),
        ("reconcile", "核对中断状态，使用本次 --apply 码后仅更新本地记录"),
    ]:
        t = cmd(key, description)
        t.add_argument("--apply", metavar="PLAN", help="当前预览码")
        t.add_argument("--offset", type=int, default=0)
        t.add_argument("--limit", type=int, default=40)
    mode = cmd("sync-mode", "设置已安装同步中心在启动、定时、立即同步时是否执行原文件交换")
    mode.add_argument("value", choices=("metadata", "two-way"))
    cmd("folders", "列出个人云端分类，包含空文件夹")
    cmd("projects", "索引中的项目、素材和画布计数")
    cmd("history", "近期变更和可撤销的上一次保存")
    searcher = cmd("search", "搜索索引卡片，多个关键词同时满足")
    searcher.add_argument("terms", nargs="*")
    searcher.add_argument("--scope", choices=["global", "project", "local", "all"], default="all")
    searcher.add_argument("--folder", help="全局目录完整路径或编号，包含子目录")
    searcher.add_argument("--project", help="精确项目名或项目 ID")
    searcher.add_argument("--kind", help="图片、音频、视频、文本等媒体类型")
    searcher.add_argument("--category", help="本地用途分类的完整名称")
    searcher.add_argument(
        "--duplicates",
        action="store_true",
        help="同一内容在指定来源有多份文件。all 检查云端或本地各自的重复记录",
    )
    searcher.add_argument("--flagged", action="store_true")
    searcher.add_argument("--in-text", action="store_true", help="同时查找提示词和画布引用文字")
    searcher.add_argument("--offset", type=int, default=0)
    searcher.add_argument("--limit", type=int, default=15)
    show = cmd("show", "一张卡片的实际来源和直接引用")
    show.add_argument("id")
    show.add_argument("--prompts", action="store_true", help="包含相关提示词和编辑框草稿")
    thumb = cmd("preview", "将已有缩略图原样写到系统临时目录")
    thumb.add_argument("id")
    remote = cmd("check", "实时只读比对全局库，不写本地索引")
    remote.add_argument("id", nargs="?", help="可选的云端文件数字 ID")
    cmd("sync", "执行一次正常的云端与本机索引刷新，云端只读")
    for name, caption in [
        ("edit", "预览指定全局文件的改名或移动"),
        ("undo", "预览撤销最后一份已保存的修改"),
        ("batch", "从标准输入读取 JSON 数组，逐项校验后预览"),
    ]:
        parser = cmd(name, caption)
        if name == "edit":
            parser.add_argument("id", help="全局文件数字 ID")
            parser.add_argument("--name", help="文件名，保留原扩展名")
            parser.add_argument("--folder", help="已有目录的完整路径或编号")
        parser.add_argument("--apply", metavar="PLAN", help="仅显式执行修改时使用同一预览的 plan 值")
    return p.parse_args()


def page_of(records, a):
    if not 1 <= a.limit <= 500 or a.offset < 0:
        raise Problem("PAGINATION", "每页限制为 1 到 500 条。")
    return {
        "total": len(records),
        "offset": a.offset,
        "more": a.offset + a.limit < len(records),
        "items": records[a.offset : a.offset + a.limit],
    }


def dispatch(a):
    command = a.command
    if a.demo and command not in {"status", "folders", "projects", "search", "show"}:
        raise Problem("DEMO_ONLY", "演示模式仅支持 status、folders、projects、search、show。")
    s = cli_snapshot(a) if a.from_cli else (example() if a.demo else snapshot())
    if command in ("mirror", "reconcile", "file-status"):
        page_of([], a)
    result = {"ok": True, "command": command, "snapshot": s["checked"]}
    if a.demo:
        result["demo"] = True
    if a.from_cli:
        result["cli"] = s["cli_info"]
    if command == "status":
        out = summary(s)
    elif command == "file-status":
        cfg = filesync.load(s["owner"])
        out = filesync.status(cfg)
        if a.details:
            entries = [
                dict(
                    state="pending",
                    path=t.get("rel") or t.get("path", ""),
                    phase=t.get("phase", "folder"),
                )
                for t in cfg["tasks"].values()
            ]
            entries += [
                dict(state="issue", path=x.get("rel"), reason=x["reason"]) for x in cfg.get("issues", [])
            ]
            entries += [dict(state="oversize", path=x) for x in cfg.get("skipLimit", [])]
            entries += [
                dict(
                    state=x["origin"],
                    path=x["rel"],
                    name=x["file"]["name"],
                    folder=x["file"]["folder"],
                    also=x.get("also", []),
                )
                for x in sorted(cfg["links"].values(), key=lambda x: x["rel"])
            ]
            entries += [
                dict(state="cloud_alias", name=x["file"]["name"], folder=x["file"]["folder"])
                for x in cfg["aliases"].values()
            ]
            out.update(page_of(entries, a))
    elif command == "sync-mode":
        out = filesync.enable(a.value == "two-way")
    elif command == "mirror":
        if a.apply is None:
            q = filesync.exchange()
            rows = [
                {
                    k: v
                    for k, v in action.items()
                    if k in ("op", "name", "rel", "dest", "to", "also", "source", "paired", "preserve")
                }
                for action in q.pop("changes")
            ]
            extras = {key: page_of(q.pop(key), a) for key in ("conflicts", "skipped", "duplicates")}
            out = {**q, **page_of(rows, a), **extras, "writes": 0}
        else:
            info = filesync.run_cycle(token=a.apply)
            publish()
            out = {
                **summary(snapshot()),
                "mode": "apply",
                "files": info["file_sync"],
                "complete": not bool(
                    info["warnings"] or info["file_sync"]["issues"] or info["file_sync"]["pending"]
                ),
            }
    elif command == "reconcile":
        out = filesync.review_pending(a.apply)
        out.update(page_of(out.pop("changes"), a))
        out["held"] = page_of(out["held"], a)
    elif command == "projects":
        out = {
            "projects": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "assets": len(p["assets"]),
                    "nodes": len(p["nodes"]),
                    "connections": len(p["edges"]),
                    "stale": bool(p.get("stale")),
                }
                for p in s["cloud"]
            ]
        }
    elif command == "folders":
        out = {"full_library": bool(s.get("fullLibrary")), "folders": list_folders(s)}
    elif command == "history":
        r = s.get("editReceipt") or {}
        out = {
            "history": s.get("history", []),
            "last_save": {
                k: r.get(k) for k in ("id", "name", "path", "oldName", "oldPath", "written", "at")
            }
            if r
            else None,
        }
    elif command == "search":
        if not 1 <= a.limit <= 200 or a.offset < 0:
            raise Problem("PAGINATION", "limit 取 1 至 200，offset 不能为负。")
        out = search(s, a)
    elif command == "show":
        out = detail(s, a)
    elif command == "preview":
        out = preview(s, a.id)
    elif command == "check":
        if a.id is not None and not st.valid_id(a.id):
            raise st.Fault("BAD_ID")
        out = compare_live(s, a.id)
    elif command == "sync":
        info = engine.run()
        publish()
        out = {**summary(snapshot()), "changes": info["changes"], "complete": not bool(info["warnings"])}
    else:
        out = edit(s, a)
        if out.get("mode") == "apply" and out.get("verified"):
            out["snapshot"] = out["verified"][-1]["verified_at"]
    return {**result, **out}


def main():
    sys.stdout.reconfigure(encoding="utf8", errors="replace")
    sys.stderr.reconfigure(encoding="utf8", errors="replace")
    args = arguments()
    try:
        if not (args.demo or args.from_cli):
            bind(args.command)
    except Problem as e:
        r = {"ok": False, "error": {"code": e.code, "message": str(e)}}
    except Exception:
        r = {
            "ok": False,
            "error": {"code": "SETUP", "message": "请核对本机 Python、Pillow 和资产管理器版本。"},
        }
    else:
        try:
            r = dispatch(args)
        except Exception as e:
            r = {"ok": False, "command": args.command, "error": fail(e)}
    print(json.dumps(r, ensure_ascii=False, separators=(",", ":")))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
