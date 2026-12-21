import collections as co
import hashlib
import re
from pathlib import Path

from cloud_api import cloud_fields
from inference import category, hint, title


def typ(x):
    return {"image": "图片", "video": "视频", "audio": "音频", "text": "文本", "file": "文本"}.get(
        x, "其他"
    )


def fresh(s):
    return list(dict.fromkeys(v for v in s if v))


def src(
    pid,
    origin,
    original="",
    asset="",
    node="",
    prompt="",
    usedBy=None,
    inputs=None,
    detail="",
    path="",
    before="",
    **more,
):
    return dict(
        pid=pid,
        origin=origin,
        original=original,
        asset=asset,
        node=node,
        prompt=prompt,
        usedBy=usedBy or [],
        inputs=inputs or [],
        detail=detail,
        path=path,
        before=before,
        **more,
    )


def tagset(s):
    return [
        word
        for word in ("三视图", "特写", "接镜", "全景", "分镜", "海报", "立绘", "参考", "成片")
        if word in s
    ]


def cleanfile(x):
    return re.sub(
        r"\.(?:png|jpg|jpeg|webp|gif|mp4|webm|m4v|mov|wav|aac|m4a|flac|ogg|mp3)$", "", x, flags=re.I
    )


cats = [
    "角色设定",
    "表情与动作",
    "场景",
    "道具",
    "声音",
    "接镜参考",
    "视频参考",
    "图片参考",
    "生成镜头",
    "成片",
    "剧本与提示词",
    "动画片段",
    "实拍片段",
    "动态贴图",
    "静态贴图",
    "界面素材",
    "其他",
    "空节点",
]


def order(x):
    rank = (
        0
        if "角色设定" == x["category"] and x["refs"] > 1
        else 1
        if x["refs"] > 1
        else 2
        if any(s["pid"] == "global" for s in x["sources"])
        else 3
        if any(s["pid"] != "local" for s in x["sources"])
        else 4
    )
    return (
        rank,
        -x["refs"],
        cats.index(x["category"]) if x["category"] in cats else 80,
        0 if x["thumb"] else 1,
        x["name"],
    )


def render(state, available):
    ps = state["cloud"]
    gs = state["global"]
    ls = state["local"]
    thumbs = state["cache"]
    auds = state["audio"]
    known = state["labels"]
    labels = {}
    for p in ps:
        for n in p["nodes"] + p["assets"]:
            old = known.get(n["id"])
            labels[n["id"]] = old[1] if old and old[0] == hint(n) else title(n, p)
    pairs = state.get("fileBindings", {})
    localhash = {v["sha"] for v in ls}
    video_pairs = {q["uid"]: q["sha"] for q in pairs.values() if q.get("uid") and q["sha"] in localhash}

    def key(x):
        if x.get("uid") in video_pairs:
            return "content-" + video_pairs[x["uid"]]
        if "sha" in x:
            return "content-" + x["sha"]
        if x["type"] == "image" and x["thumb"] in thumbs:
            return "content-" + thumbs[x["thumb"]]["sha"]
        if x["type"] == "audio" and x["uid"] in auds:
            return "content-" + auds[x["uid"]]
        if x.get("uid"):
            return "object-" + x["uid"]
        return "node-" + x["id"]

    items = {}

    def add(row, s, lab, priority, probs=None):
        name, cat, tags, note = lab
        k = key(row)
        if k in items and items[k]["type"] != (row["type"] if "sha" in row else typ(row["type"])):
            k += "_" + typ(row["type"])
        group = items.setdefault(
            k,
            dict(
                id=("CL-" if k.startswith("content-") else "UD-")
                + hashlib.sha256(k.encode()).hexdigest()[:15],
                type=row["type"] if "sha" in row else typ(row["type"]),
                tags=[],
                note="",
                flags=[],
                refs=0,
                sources=[],
                name="",
                category="",
                thumb="",
                rank=-2,
            ),
        )
        assert group["type"] == (row["type"] if "sha" in row else typ(row["type"]))
        if priority > group["rank"]:
            group.update(name=name, category=cat, note=note or group["note"], rank=priority)
        if not group["note"] and note:
            group["note"] = note
        if not group["thumb"] and row["thumb"] and row["thumb"] in available:
            group["thumb"] = row["thumb"]
        if s["pid"] in expired or (s["pid"] == "global" and row.get("stale")):
            group["flags"] = fresh(group["flags"] + ["本轮未能核实此来源，显示上次成功的内容。"])
        group["tags"] = fresh(group["tags"] + tags + tagset(name + " " + " ".join(tags)))
        group["flags"] = fresh(group["flags"] + (probs or []))
        group["sources"].append(s)
        group["refs"] += len(s["usedBy"])
        return group

    expired = {p["id"] for p in ps if p.get("stale")}
    projects = [
        dict(id="global", name="全局资产", url=""),
        dict(id="local", name="本地素材库", url=""),
    ] + [
        dict(id=p["id"], name=p["name"], url="https://www.updream.cn/canvas?project=" + p["id"])
        for p in ps
    ]
    names_by_node = {n["id"]: labels[n["id"]][0] for p in ps for n in p["nodes"]}
    {z["id"]: z for z in gs}

    def fmt_size(x):
        return ("%.2f MiB" % (int(x) / 1048576)) if x else ""

    def pixels(x):
        return (
            "×".join(map(str, thumbs[x["thumb"]]["size"]))
            if x["type"] == "image" and x.get("thumb") in thumbs
            else ""
        )

    def join(*args):
        return " · ".join(fresh(args))

    def show(r):
        return join(
            r["name"], names_by_node[r["id"]] if names_by_node[r["id"]] != r["name"] else "", r["id"]
        )

    issues = []
    for j, p in enumerate(ps):
        pid = p["id"]
        nodes = {n["id"]: n for n in p["nodes"]}
        files = {f["uid"]: f for f in p["assets"] if f["uid"]}
        assigned = set()
        for n in p["nodes"]:
            name, cat, tags, note = labels[n["id"]]
            if n["type"] == "video" and n["from"] == "shot" and n["uid"] and n["name"]:
                name = join(n["name"], name) if n["name"] not in name else name
            ins = [nodes[t] for t, u, b in p["edges"] if u == n["id"] and b]
            outs = [nodes[u] for t, u, b in p["edges"] if t == n["id"] and b]
            flags = []
            if n["blank"]:
                flags += ["画布编辑框为空，已保留上次提交的提示词。"]
            if n["invalid"]:
                flags += ["平台标记为失效来源，请检查引用。"]
            if any(a["id"] == b["id"] and a["id"] != n["id"] for a in ins for b in outs):
                flags += ["与另一节点有双向参考连线，请核对用途。"]
            elif (
                n["type"] == "audio" and n["from"] == "upload" and any(q["type"] == "video" for q in ins)
            ):
                flags += ["上传的音频接收了视频输入，请核对用途。"]
            elif n["type"] == "video" and any(
                q["type"] == "audio" and q["from"] == "upload" for q in outs
            ):
                flags += ["视频指向已上传的音频，保留原连线供核对。"]
            if not n["uid"] and n["type"] in ("audio", "video"):
                flags += ["节点目前没有可用的媒体结果，保留为画布占位。"]
                cat = "空节点"
            d = files.get(n["uid"], {})
            aid = d.get("id", "")
            if aid:
                assigned.add(aid)
            origin = {
                "shot": "生成结果" if n["uid"] else "画布节点",
                "upload": "画布上传",
                "material": "素材引用",
            }.get(n["from"], "画布节点")
            if aid:
                origin += " · 项目资产"
            if n["type"] == "text" and n["from"] == "material":
                origin = "文档预览"
            history = n["history"]
            detail = join(
                n["date"],
                n["size"] or pixels(n),
                n["model"],
                str(n["dur"]) + " 秒（提交）" if n["dur"] else "",
                (
                    "生成记录 "
                    + str(len(history))
                    + " 次，成功 "
                    + str(sum(z["status"] == "success" for z in history))
                    + " 次"
                )
                if history
                else "",
                ("资产名 " + d["name"]) if d else "",
                ("素材来源 ID " + n["source"]) if n["source"] else "",
                "只含平台返回的文档预览" if n["type"] == "text" else "",
            )
            inputs = [names_by_node[i["id"]] + " · " + i["id"] for i in ins]
            hs = next((k for k in history if n["uid"] in k["urls"] and k["status"] == "success"), None)
            if hs and hs["refs"]:

                def ind(t):
                    return next((i for i, y in enumerate(hs["refs"]) if y == t["uid"]), 999)

                inputs = [names_by_node[i["id"]] + " · " + i["id"] for i in sorted(ins, key=ind)]
            s = src(
                pid,
                origin,
                n["name"],
                aid,
                n["id"],
                n["prompt"],
                [show(t) for t in outs],
                inputs,
                detail,
                **({"draft": ""} if n["blank"] else {"draft": n["draft"]} if n["draft"] else {}),
            )
            add(n, s, [name, cat, tags, note], 65, flags)
            if flags:
                issues.append((p["name"], n["name"], n["id"], flags))
        for a in p["assets"]:
            if a["id"] in assigned:
                continue
            hit = next(((n, h) for n in p["nodes"] for h in n["history"] if a["uid"] in h["urls"]), None)
            extra = join(
                a["date"],
                a["mime"],
                a["model"],
                pixels(a),
                ("关联历史节点 " + hit[0]["id"]) if hit else "",
            )
            add(
                a,
                src(
                    pid,
                    "项目资产",
                    a["name"],
                    a["id"],
                    prompt=hit[1]["prompt"] if hit else "",
                    detail=extra,
                ),
                labels[a["id"]],
                45,
            )
    for z in gs:
        new = z["name"]
        old = "、".join(z.get("previous", []))
        cat = category(z["folder"] + "/" + new, z["type"])
        tags = [z["folder"].split("/")[-1].removesuffix("素材")]
        note = ""
        if old:
            tags += ["已改名"]
        name = cleanfile(new)
        detail = join(
            z["date"],
            pixels(z),
            fmt_size(z.get("size")),
            "全局目录",
            "未确认，暂用缓存" if z.get("stale") else "",
        )
        if z.get("cloudEdited") and z.get("previous"):
            name = cleanfile(new)
        add(
            z,
            src(
                "global",
                "全局资产",
                new,
                z["id"],
                detail=detail,
                path=z["folder"],
                before=old,
                **cloud_fields(z),
            ),
            [name, cat, tags, note],
            98 if z.get("cloudEdited") else 95 if old else 50,
        )
    for x in ls:
        lab = [x["name"], x["category"], x["tags"], ""]
        add(
            x,
            src(
                "local",
                "本地文件",
                Path(x["path"]).name,
                path=x["path"],
                detail=x["detail"],
                before=x.get("before", ""),
            ),
            lab,
            58,
        )
    for k, x in items.items():
        origs = x["sources"]
        counts = co.Counter(z["pid"] for z in origs)
        if counts["local"] > 1:
            x["flags"].append(
                "本地有 " + str(counts["local"]) + " 个内容完全相同的文件。仅合并显示，原路径都保留。"
            )
        if counts["global"] > 1:
            x["flags"].append("有 " + str(counts["global"]) + " 条全局资产指向同一内容，均已保留。")
        if counts["global"] and counts["local"]:
            alts = []
            official = False
            for source in origs:
                pair = pairs.get(source.get("asset")) if source["pid"] == "global" else None
                if not pair:
                    continue
                old_id = "UD-" + hashlib.sha256(("object-" + pair["uid"]).encode()).hexdigest()[:15]
                if old_id != x["id"]:
                    alts.append(old_id)
                if pair["source"] == "downloaded" and x["type"] in ("视频", "音频"):
                    official = True
            if alts:
                x["legacyKeys"] = fresh(alts)
            x["tags"] = fresh(x["tags"] + ["官方下载版" if official else "云端与本地同文件"])
        if len(set(counts) - {"local", "global"}) > 1:
            x["tags"] = fresh(x["tags"] + ["跨项目"])
        if counts["local"] + counts["global"] != len(origs) and x["refs"] >= 4:
            x["tags"] = fresh(x["tags"] + ["高频参考"])
        x["tags"] = fresh(x["tags"])
        del x["rank"]
    for name, num in co.Counter(x["name"] for x in items.values()).items():
        if num > 1:
            for x in items.values():
                if x["name"] == name:
                    s = x["sources"][0]
                    x["name"] += " · " + (s["node"] or s["asset"] or x["id"])[-6:]
    table = sorted(items.values(), key=order)
    global_map = [q for x in table for q in x["sources"] if q["pid"] == "global"]
    project_map = [q for x in table for q in x["sources"] if q["pid"] not in ("global", "local")]
    local_map = [q for x in table for q in x["sources"] if q["pid"] == "local"]
    assert len(set(x["id"] for x in table)) == len(table)
    assert set(o["asset"] for o in global_map) == set(x["id"] for x in gs)
    assert set(o["asset"] for o in project_map if o["asset"]) == set(
        x["id"] for p in ps for x in p["assets"]
    )
    assert set(o["node"] for o in project_map if o["node"]) == set(
        n["id"] for p in ps for n in p["nodes"]
    )
    assert set(o["path"] for o in local_map) == set(x["path"] for x in ls)
    assert sum(x["refs"] for x in table) == sum(sum(e[2] for e in p["edges"]) for p in ps)
    return dict(projects=projects, items=table)
