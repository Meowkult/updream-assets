"""Read-only CLI adapter. Use argv arrays and never persist command output."""

import io
import json
import re
import subprocess
import threading
import urllib.parse as up
import urllib.request as req

from PIL import Image, ImageOps
from storage import CLI, Fault, check, digest, safe, uid, valid_id


class Client:
    def __init__(self, cancel):
        self.cancel = cancel
        self.stop = threading.Event()
        self.fails = 0
        self.m = threading.Lock()

    def ask(self, *args):
        check(self.cancel)
        if self.stop.is_set():
            raise Fault("PAUSED")
        if not CLI.is_file():
            raise Fault("NO_CLI")
        spec = tuple(args[2:4]) if args[0] == "--project" else tuple(args[:2])
        if spec not in [
            ("auth", "status"),
            ("asset", "get"),
            ("asset", "list"),
            ("project", "list"),
            ("canvas", "inspect"),
        ]:
            raise Fault("UNSUPPORTED")
        err = "NETWORK_ERROR"
        for k in range(2):
            check(self.cancel)
            if self.stop.is_set():
                raise Fault("PAUSED")
            try:
                proc = subprocess.run(
                    [
                        str(CLI),
                        "--base-url",
                        "https://www.updream.cn/api",
                        "--timeout-http",
                        "24s",
                        *map(str, args),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=35,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                obj = json.loads(proc.stdout)
                if obj.get("ok") and isinstance(obj.get("data"), dict):
                    with self.m:
                        self.fails = 0
                    return obj["data"]
                err = (obj.get("error") or {}).get("code", "FORMAT_ERROR")
                if not isinstance(err, str) or not re.fullmatch("[A-Z_]{3,35}", err):
                    err = "FORMAT_ERROR"
            except (subprocess.TimeoutExpired, OSError):
                err = "NETWORK_ERROR"
            except (ValueError, TypeError, AttributeError):
                err = "FORMAT_ERROR"
            if err not in ("NETWORK_ERROR", "UPSTREAM_ERROR", "FORMAT_ERROR"):
                break
            if not k:
                self.cancel.wait(1.1)
        with self.m:
            if err in ("AUTH_INVALID", "UPGRADE_REQUIRED"):
                self.stop.set()
            if err in ("NETWORK_ERROR", "UPSTREAM_ERROR", "FORMAT_ERROR"):
                self.fails += 1
                if self.fails >= 4:
                    self.stop.set()
        raise Fault(err)

    def owner(self):
        q = self.ask("auth", "status")
        val = (q.get("user") or {}).get("id")
        if not q.get("authenticated") or not valid_id(val):
            raise Fault("AUTH_INVALID")
        return digest("updream-user/" + str(val))

    def projects(self):
        out = []
        page = 1
        while True:
            d = self.ask("project", "list", "--page", page, "--size", "50")
            chunk = d["projects"] or []
            out.extend({"id": str(p["project_id"]), "name": safe(p["name"])} for p in chunk)
            if len(out) >= int(d["total"]) or not chunk:
                break
            page += 1
            if page > 200:
                raise Fault("LIMIT")
        if (
            len(out) != int(d["total"])
            or not all(valid_id(x["id"]) for x in out)
            or len(set(x["id"] for x in out)) != len(out)
        ):
            raise Fault("PARTIAL")
        return out

    def project(self, p):
        pid = p["id"]
        files = []
        if not valid_id(pid):
            raise Fault("BAD_ID")
        while True:
            a = self.ask("--project", pid, "asset", "list", "--limit", "500", "--offset", len(files))
            if str(a.get("project_id")) != pid:
                raise Fault("WRONG_OWNER")
            chunk = a["assets"] or []
            files += chunk
            if len(files) >= int(a["total"]) or not chunk:
                break
            if len(files) > 50000:
                raise Fault("LIMIT")
        if len(files) != int(a["total"]) or len(set(str(x["id"]) for x in files)) != len(files):
            raise Fault("PARTIAL")
        c = self.ask("canvas", "inspect", pid, "--full")
        if str(c.get("project_id")) != pid:
            raise Fault("WRONG_OWNER")
        nodes = c["nodes"] or []
        edges = c["connections"] or []
        ids = {str(n["id"]) for n in nodes}
        if (
            len(nodes) != int(c["node_count"])
            or len(ids) != len(nodes)
            or len(edges) != int(c["connection_count"])
        ):
            raise Fault("PARTIAL")
        if any(str(edge[k]) not in ids for edge in edges for k in ("from_node_id", "to_node_id")):
            raise Fault("PARTIAL")
        for f in files:
            if not f.get("url") and f.get("type") not in ("file", "text") and valid_id(f.get("id")):
                try:
                    q = self.ask("--project", pid, "asset", "get", str(f["id"]))
                    el = q.get("asset") or q
                    if str(el["id"]) == str(f["id"]):
                        f.update({k: v for k, v in el.items() if v and k in ["url", "thumb_url"]})
                except Fault as ex:
                    if ex.code in (
                        "AUTH_INVALID",
                        "UPGRADE_REQUIRED",
                        "NETWORK_ERROR",
                        "PAUSED",
                        "UPSTREAM_ERROR",
                    ):
                        raise
                if not f.get("url"):
                    raise Fault("PARTIAL")
        return parse_project(p, files, nodes, edges)

    def item(self, num, owner):
        if not valid_id(num):
            raise Fault("BAD_ID")
        a = self.ask("asset", "get", str(num))
        a = a.get("asset") or a
        if str(a["id"]) != str(num):
            raise Fault("BAD_ID")
        if digest("updream-user/" + str(a.get("project_id"))) != owner:
            raise Fault("NOT_GLOBAL")
        isimg = a.get("type") == "image"
        if a.get("type") in ("video", "image", "audio") and not a.get("url"):
            raise Fault("PARTIAL")
        url = a.get("url") if isimg else a.get("thumb_url")
        row = dict(
            id=str(num),
            name=safe(a["name"]),
            type=a.get("type") or "",
            uid=uid(a.get("url")),
            thumb=uid(url),
            entity=str(a.get("file_entity_id") or ""),
            date=(a.get("ctime") or "")[:10],
            size=a.get("file_size") or 0,
            parent=str(a.get("parent_id") or "0"),
            mtime=str(a.get("mtime") or "")[:19],
        )
        return row, url


def parse_project(p, files, nodes, edges):
    t = {}
    ans = {
        "id": p["id"],
        "name": p["name"],
        "count": len(files),
        "nodes": [],
        "assets": [],
        "edges": sorted(
            [[str(e["from_node_id"]), str(e["to_node_id"]), bool(e["is_reference"])] for e in edges]
        ),
    }
    for n in sorted(nodes, key=lambda x: int(x["id"])):
        c = n.get("node_config") or {}
        meta = c.get("metadata") or {}
        pa = (c.get("lastGenPayload") or {}).get("payload") or {}
        hist = n.get("generation_history") or []
        typ = n["node_type"]
        u = (
            n.get(typ + "_url")
            or (n.get("cover_url") if typ == "image" else "")
            or n.get("source_url")
            or ""
        )
        thumb = n.get("cover_url") or meta.get("cover_url") or (u if typ == "image" else "")
        if thumb:
            t[uid(thumb)] = thumb
        curr = next(
            (h for h in hist if h.get("task_id") == n.get("task_id") and h["status"] == "success"),
            next((h for h in hist if h["status"] == "success"), {}),
        )
        pp = safe(n.get("prompt"))
        real = safe(curr.get("prompt") or pa.get("prompt"))
        nd = {
            "id": str(n["id"]),
            "type": typ,
            "name": safe(n["name"]),
            "from": n.get("source_type") or "",
            "source": str(n.get("source_id") or ""),
            "invalid": bool(n.get("source_invalid")),
            "uid": uid(u),
            "thumb": uid(thumb),
            "status": n.get("task_status") or "",
            "model": safe(n.get("model_name")),
            "prompt": real or pp or safe(n.get("text_content") or n.get("source_preview")),
            "blank": bool(real and not pp),
            "draft": pp if pp and real and pp != real else "",
            "dur": pa.get("duration") or "",
            "date": str(n.get("ctime") or "")[:10],
            "size": "×".join(str(meta[k]) for k in ("width", "height"))
            if meta.get("width") and meta.get("height") and int(meta["width"]) > 0
            else "",
            "history": [],
        }
        for h in hist:
            rel = []
            for k in ["images", "videos", "audios"]:
                for item in h.get(k) or []:
                    if isinstance(item, dict):
                        uu = item.get(k[:-1] + "_url") or item.get("url")
                        if uu:
                            rel.append(uid(uu))
            nd["history"].append(
                {
                    "status": h.get("status"),
                    "date": str(h.get("ctime") or "")[:19],
                    "urls": rel,
                    "prompt": safe(h.get("prompt")),
                    "refs": [
                        uid(v)
                        for k in ["reference_images", "reference_audios", "reference_videos"]
                        for v in (h.get(k) or [])
                        if isinstance(v, str)
                    ],
                }
            )
        ans["nodes"].append(nd)
    for a in sorted(files, key=lambda f: str(f["id"])):
        url = a.get("url") if a["type"] == "image" else a.get("thumb_url")
        if url:
            t[uid(url)] = url
        ans["assets"].append(
            dict(
                id=str(a["id"]),
                name=safe(a.get("name")),
                type=a["type"],
                mime=a.get("mime_type") or "",
                uid=uid(a.get("url")),
                thumb=uid(url),
                date=str(a.get("ctime") or "")[:10],
                model=safe(a.get("source_model")),
                parent=str(a.get("parent_id") or ""),
            )
        )
    return ans, t


class NoRedirect(req.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def preview(url):
    # Only thumbnails and source images tied to authorized assets. No video/audio playback proxy.
    v = up.urlsplit(url)
    if v.scheme != "https" or v.netloc not in (
        "i0.hdslb.com",
        "i1.hdslb.com",
        "i2.hdslb.com",
        "boss-shjd.biliapi.net",
    ):
        raise Fault("HOST")
    if re.search(r"\.(?:mp4|m4a|wav|mp3|aac|flac|mov|zip|mkv|avi|html)$", v.path, re.I):
        raise Fault("FORMAT")
    cap = 26 * 1024 * 1024
    with req.build_opener(NoRedirect).open(url, timeout=12) as f:
        if int(f.headers.get("Content-Length") or 0) > cap:
            raise Fault("LARGE")
        if f.headers.get_content_type().split("/")[0] in ("video", "audio", "text"):
            raise Fault("FORMAT")
        raw = f.read(cap + 1)
    if len(raw) > cap:
        raise Fault("LARGE")
    with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP", "GIF", "BMP", "AVIF"]) as im:
        if im.width * im.height > 48_000_000:
            raise Fault("LARGE")
        size = im.size
        im.thumbnail((500, 475))
        im = ImageOps.exif_transpose(im)
        if "A" in im.getbands() or "transparency" in im.info:
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, "#e7e6e2")
            bg.paste(im, mask=im.getchannel("A"))
            im = bg
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=85, optimize=True)
    return {"sha": digest(raw), "size": list(size)}, out.getvalue()
