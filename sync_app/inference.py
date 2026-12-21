"""Tags and short display names for new references, based on source metadata."""

import re

from storage import digest, join, safe


def hint(x):
    return digest(str(x.get("type", "")) + "|" + str(x.get("uid", "")) + "|" + str(x.get("prompt", "")))


def category(name, typ, origin=""):
    if typ == "audio":
        return "声音"
    if typ in ("text", "file"):
        return (
            "剧本与提示词"
            if typ == "text" or re.search("剧本|文字|document|分镜|提示词|文本|\\.md", name, re.I)
            else "其他"
        )
    if "成片" in name:
        return "成片"
    if typ == "video":
        return "生成镜头" if origin == "shot" else "视频参考"
    if re.search("末帧|首帧|尾帧|接镜|中间帧|分镜", name):
        return "接镜参考"
    if re.search("表情|姿势|动作|姿态|笑容", name):
        return "表情与动作"
    if re.search("背景|场景|环境|街景|空镜|雪景|夜景", name):
        return "场景"
    if re.search("道具|物品|大剑|武器|法杖|冰剑|相机", name):
        return "道具"
    if re.search("角色|眼睛|正面|侧面|面部|脸部|三视图|服装|发型|冬装|立绘|背面|原皮", name):
        return "角色设定"
    return "图片参考" if typ == "image" else "其他"


def title(x, p):
    clean = x.get("name") or ""
    kind = x.get("type") or ""
    id_ = x["id"]
    safe(x.get("prompt") or "")
    base = re.sub(
        r"\.(?:mp4|mov|m4a|mp3|aac|flac|wav|jpe?g|png|webp|gif)$", "", clean, flags=re.I
    ).strip()
    simple = not base or bool(
        re.fullmatch(
            r"(?:exec-)?[a-f0-9\-]{11,}|download(?:\s*\(\d+\))?|(?:视频|图片|音频)\s*\d*", base, re.I
        )
    )
    tags = [z for z in ("三视图", "特写", "音色", "二维", "夜景", "室内", "全景", "分镜") if z in clean]
    cat = category(clean + " " + str(x.get("mime", "")), kind, x.get("from", ""))
    if simple:
        base = join(
            p["name"],
            {"audio": "声音", "image": "图片参考", "video": "视频", "text": "文本"}.get(kind, "素材"),
            id_[-6:],
        )
    return [base, cat, tags, "依据素材名称和画布资料自动归类，可用本地别名补充说明。"]
