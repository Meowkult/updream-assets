"""Personal media transport. No project writes. Credentials never leave the Updream service."""

import hashlib
import http.client as client
import json
import os
import re
import secrets
import stat
import subprocess
import time
import urllib.error as err
import urllib.parse as parse
import urllib.request as http
from io import BytesIO
from pathlib import Path

from cloud_api import check_name
from localmedia import OMIT
from localscan import signature
from remote import NoRedirect
from storage import FF, Fault, check, valid_id

MB = 1024**2
MIME = {
    ".png": "image/png",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".m4v": "video/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".aac": "audio/aac",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
}
LIMIT = {"video": 500 * MB, "image": 20 * MB, "audio": 100 * MB}
BOSS = "boss-shjd.biliapi.net"
CDN = {BOSS, "i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com"}
ORIGIN = "https://www.updream.cn/api/"
CODE = {
    400: "INVALID_ARGUMENT",
    401: "AUTH_INVALID",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "CONFLICT",
    413: "LIMIT",
    415: "FORMAT",
    422: "INVALID_ARGUMENT",
    426: "UPGRADE_REQUIRED",
    429: "RATE_LIMIT",
}


def require(value, code):
    if not value:
        raise Fault(code)


def mime(path):
    m = MIME.get(Path(path).suffix.lower())
    require(m, "FORMAT")
    return m


def allowed(url, signed=False):
    require(
        isinstance(url, str) and len(url) <= 12000 and not re.search(r"[\s\\\x00-\x1f]", url), "HOST"
    )
    p = parse.urlsplit(url)
    require(
        p.scheme == "https"
        and p.netloc in ({BOSS} if signed else CDN)
        and p.path.startswith("/")
        and len(p.path) > 2
        and not p.fragment,
        "HOST",
    )
    if signed:
        require(bool(p.query), "NO_UPLOAD_URL")
    return url


def map_error(e):
    if isinstance(e, err.HTTPError):
        status = e.code
        code = CODE.get(status, "UPSTREAM_ERROR" if status >= 500 else "BAD_RESPONSE")
        try:
            obj = json.loads(e.read(12000))
            d = obj.get("detail") or obj.get("error") or obj
            kind = d.get("code") if isinstance(d, dict) else ""
            if (
                isinstance(kind, str)
                and re.fullmatch("[A-Z][A-Z0-9_]{2,48}", kind)
                and any(
                    t in kind
                    for t in [
                        "FACE",
                        "AUDIT",
                        "CONTENT",
                        "ALLOW",
                        "LIMIT",
                        "RATE",
                        "FORMAT",
                        "STORAGE",
                        "QUOTA",
                        "UNSUPPORTED",
                        "SIZE",
                        "MIME",
                    ]
                )
            ):
                code = kind
        except Exception:
            pass
        finally:
            e.close()
        return Fault(code)
    return Fault("NETWORK_ERROR")


def guarded_file(path, sig):
    require(signature(path) == sig and path.is_file() and not path.is_symlink(), "LOCAL_CHANGED")
    f = path.open("rb")
    try:
        s = os.fstat(f.fileno())
        require(
            stat.S_ISREG(s.st_mode)
            and [s.st_size, s.st_mtime_ns, s.st_ino] == sig
            and not getattr(s, "st_file_attributes", 0) & OMIT
            and getattr(s, "st_nlink", 1) == 1,
            "LOCAL_CHANGED",
        )
        return f
    except BaseException:
        f.close()
        raise


class Stream:
    def __init__(self, f, cancel, report, total):
        self.f = f
        self.c = cancel
        self.n = 0
        self.h = hashlib.sha256()
        self.report = report
        self.total = total

    def read(self, n=-1):
        check(self.c)
        data = self.f.read(256 * 1024)
        self.h.update(data)
        self.n += len(data)
        self.report(self.n, self.total)
        return data


def filehash(path, sig, cancel):
    check(cancel)
    h = hashlib.sha256()
    with guarded_file(path, sig) as source:
        while True:
            check(cancel)
            data = source.read(MB)
            if not data:
                break
            h.update(data)
    require(signature(path) == sig, "LOCAL_CHANGED")
    return h.hexdigest()


def stream_remote(url, cancel, out=None, cap=2 * 1024 * MB, progress=None):
    allowed(url)
    check(cancel)
    h = hashlib.sha256()
    n = 0
    req = http.Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "PersonalCatalog/2.0"})
    try:
        with http.build_opener(NoRedirect).open(req, timeout=70) as res:
            require(res.status == 200, "BAD_RESPONSE")
            size = int(res.headers.get("Content-Length", "0") or 0)
            require(
                0 <= size <= cap
                and res.headers.get_content_type()
                not in ("application/json", "text/html", "text/plain", "application/xml"),
                "MEDIA_RESPONSE",
            )
            while True:
                check(cancel)
                data = res.read(256 * 1024)
                if not data:
                    break
                n += len(data)
                require(n <= cap, "LIMIT")
                h.update(data)
                if out:
                    out.write(data)
                if progress:
                    progress(n, size)
            require(n > 0 and (not size or n == size), "TRUNCATED")
    except (err.URLError, OSError, client.HTTPException) as e:
        raise map_error(e) from None
    return h.hexdigest(), n


def check_picture(buf, mt=None):
    try:
        from PIL import Image

        with Image.open(BytesIO(buf)) as im:
            require(
                im.size[0] * im.size[1] <= 128_000_000 and (not mt or Image.MIME.get(im.format) == mt),
                "FORMAT",
            )
            im.verify()
    except (ValueError, TypeError, OSError, Image.DecompressionBombError):
        raise Fault("FORMAT") from None


def check_av(path, kind, cancel):
    check(cancel)
    require(FF.is_file(), "NO_FFMPEG")
    try:
        p = subprocess.run(
            [
                str(FF),
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "mov,matroska,webm,mp3,wav,aac,flac,ogg",
                "-threads",
                "1",
                "-i",
                str(path),
                "-map",
                "0:v:0" if kind == "video" else "0:a:0",
                "-t",
                "0.05",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        raise Fault("MEDIA_RESPONSE") from None
    require(p.returncode == 0, "MEDIA_RESPONSE")
    check(cancel)


def frame(path, cancel):
    check(cancel)
    require(FF.is_file(), "NO_FFMPEG")
    args = [
        str(FF),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "info",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "mov,matroska,webm",
        "-threads",
        "2",
        "-i",
        str(path),
        "-an",
        "-sn",
        "-frames:v",
        "1",
        "-vf",
        "scale=1920:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
        "-f",
        "image2pipe",
        "-threads",
        "1",
        "-c:v",
        "mjpeg",
        "-q:v",
        "3",
        "-",
    ]
    try:
        p = subprocess.run(
            args,
            capture_output=True,
            timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        raise Fault("VIDEO_READ") from None
    check(cancel)
    require(
        p.returncode == 0
        and p.stdout.startswith(b"\xff\xd8")
        and p.stdout.endswith(b"\xff\xd9")
        and len(p.stdout) < 16 * MB,
        "VIDEO_READ",
    )
    info = p.stderr.decode("utf8", "replace").split("Stream mapping:")[0]
    dims = re.search(r"Video: .*?\b(\d{2,5})x(\d{2,5})\b", info)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
    extra = {}
    if dims:
        extra.update(width=int(dims[1]), height=int(dims[2]))
    if dur:
        extra["duration"] = max(1, round(int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3])))
    return p.stdout, extra


class Transport:
    def __init__(self, book, cancel, bytes_cb=lambda a, b: None):
        self.book = book
        self.api = book.api
        self.cancel = cancel
        self.report = bytes_cb

    def request(self, route, body=None, params=None, multi=None, method="POST"):
        check(self.cancel)
        require(
            (method, route)
            in {
                ("POST", "asset-nodes/folder"),
                ("POST", "asset-nodes/file-entities"),
                ("POST", "asset-nodes/file"),
                ("POST", "upload/image"),
                ("POST", "upload/face-precheck"),
                ("GET", "upload/file-presign"),
            },
            "UNSUPPORTED",
        )
        target = ORIGIN + route + ("?" + parse.urlencode(params) if params else "")
        data = None
        ctype = None
        if multi is not None:
            filename, mt, buf = multi
            require(re.fullmatch(r"[A-Za-z0-9_.-]{1,90}", filename) and mt in MIME.values(), "FORMAT")
            sep = "----Updream" + secrets.token_hex(20)
            ctype = "multipart/form-data; boundary=" + sep
            data = (
                (
                    f'--{sep}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: {mt}\r\n\r\n'
                ).encode()
                + buf
                + ("\r\n--" + sep + "--\r\n").encode()
            )
        elif body is not None:
            data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf8")
            ctype = "application/json; charset=utf-8"
        elif method == "POST":
            data = b""
        req = http.Request(target, data=data, method=method)
        req.add_unredirected_header("Authorization", self.api._header)
        req.add_header("User-Agent", "PersonalCatalog/2.0")
        req.add_header("Accept", "application/json")
        if ctype:
            req.add_header("Content-Type", ctype)
        try:
            with self.api._opener.open(req, timeout=90) as res:
                require(res.status in (200, 201, 204), "BAD_RESPONSE")
                raw = res.read(2 * MB + 1)
                require(len(raw) <= 2 * MB, "LIMIT")
        except (err.URLError, OSError, client.HTTPException) as e:
            raise map_error(e) from None
        try:
            obj = json.loads(raw) if raw else {}
        except ValueError:
            raise Fault("FORMAT_ERROR") from None
        require(isinstance(obj, dict), "FORMAT_ERROR")
        return obj

    def put(self, url, data, mt, size):
        allowed(url, True)
        check(self.cancel)
        req = http.Request(url, data=data, method="PUT")
        req.add_header("Content-Type", mt)
        req.add_header("Content-Length", str(size))
        req.add_header("User-Agent", "PersonalCatalog/2.0")
        try:
            with http.build_opener(NoRedirect).open(req, timeout=210) as r:
                require(r.status in (200, 201, 204), "STORAGE_PUT")
                r.read(8192)
                return (r.headers.get("ETag") or "").strip('"')
        except (err.URLError, OSError, client.HTTPException) as ex:
            raise map_error(ex) from None

    def folder(self, parent, name):
        check_name("", name)
        require(parent == "0" or valid_id(parent), "FOLDER")
        v = self.request(
            "asset-nodes/folder",
            params=dict(owner_id=self.book.account, owner_type="user", parent_id=parent, name=name),
        )
        return str(v.get("id") or "")

    def upload(self, path, sig, sha, name):
        check_name(path.name, name)
        mt = mime(path)
        kind = mt.split("/")[0]
        size = sig[0]
        require(0 < size <= LIMIT[kind], "SIZE_LIMIT")
        require(signature(path) == sig, "LOCAL_CHANGED")
        thumb = None
        if kind == "image":
            with guarded_file(path, sig) as f:
                buf = f.read(LIMIT[kind] + 1)
            require(len(buf) == size and hashlib.sha256(buf).hexdigest() == sha, "LOCAL_CHANGED")
            check_picture(buf, mt)
            payload = self.request("upload/image", multi=("image" + path.suffix.lower(), mt, buf))
            source = allowed(payload.get("url"))
            self.report(size, size)
        else:
            params = dict(folder=kind, filename=name, size=size)
            if kind == "video":
                buf, extra = frame(path, self.cancel)
                params.update(extra, prefix="video")
                self.request("upload/face-precheck", multi=("first-frame.jpg", "image/jpeg", buf))
            else:
                check_av(path, kind, self.cancel)
            rs = self.request("upload/file-presign", params=params, method="GET")
            dest = allowed(rs.get("upload_url"), True)
            source = allowed(rs.get("file_url"))
            require(parse.urlsplit(source).netloc == BOSS and not parse.urlsplit(source).query, "HOST")
            with guarded_file(path, sig) as f:
                stream = Stream(f, self.cancel, self.report, size)
                self.put(dest, stream, mt, size)
                require(
                    stream.n == size and stream.h.hexdigest() == sha and signature(path) == sig,
                    "LOCAL_CHANGED",
                )
            if kind == "video":
                if rs.get("thumb_upload_url") and rs.get("thumb_file_url"):
                    self.put(rs.get("thumb_upload_url"), buf, "image/jpeg", len(buf))
                    thumb = allowed(rs["thumb_file_url"])
                else:
                    require(bool(rs.get("file_id")), "NO_THUMB")
                    thumb = allowed(
                        self.request(
                            "upload/image",
                            params={"file_id": rs["file_id"], "folder": "thumb"},
                            multi=("thumbnail.jpg", "image/jpeg", buf),
                        ).get("url")
                    )
        require(signature(path) == sig, "LOCAL_CHANGED")
        body = dict(mime_type=mt, url=source, file_size=size)
        if thumb:
            body["thumb_url"] = thumb
        return body

    def entity(self, blob):
        allowed(blob["url"])
        require(
            set(blob) <= {"mime_type", "url", "file_size", "thumb_url"}
            and blob["mime_type"] in MIME.values(),
            "INVALID_MEDIA",
        )
        if blob.get("thumb_url"):
            allowed(blob["thumb_url"])
        rec = self.request("asset-nodes/file-entities", body=blob)
        require(valid_id(rec.get("id")), "ENTITY_ID")
        return str(rec["id"])

    def node(self, entity, parent, name, mt):
        require(valid_id(entity) and valid_id(parent) and mt in MIME.values(), "BAD_ID")
        check_name("", name)
        obj = dict(
            owner_type="user",
            owner_id=self.book.account,
            parent_id=parent,
            node_type="file",
            name=name,
            mime_type=mt,
            file_entity_id=entity,
        )
        result = self.request("asset-nodes/file", body=obj)
        require(valid_id(result.get("id")), "FILE_ID")
        return str(result["id"])


def cli_download(record, target, cancel, timeout=1220):
    """Use Updream's own download route, including its labeling and content delivery behavior."""
    from storage import CLI

    check(cancel)
    require(valid_id(record["id"]) and not os.path.lexists(target) and CLI.is_file(), "BAD_DOWNLOAD")
    args = [
        str(CLI),
        "--base-url",
        ORIGIN.rstrip("/"),
        "--timeout-http",
        "95s",
        "asset",
        "download",
        record["id"],
        "-o",
        str(target),
        "--max-size",
        str(2 * 1024 * MB),
    ]
    proc = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    stop = time.monotonic() + timeout
    try:
        while True:
            check(cancel)
            if time.monotonic() > stop:
                raise Fault("DOWNLOAD_TIMEOUT")
            try:
                payload, _ = proc.communicate(timeout=0.4)
                break
            except subprocess.TimeoutExpired:
                pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
    try:
        obj = json.loads(payload)
    except ValueError:
        raise Fault("CLI_FORMAT") from None
    if not obj.get("ok") or proc.returncode:
        c = (obj.get("error") or {}).get("code", "")
        raise Fault(c if isinstance(c, str) and re.fullmatch(r"[A-Z_]{3,45}", c) else "DOWNLOAD_FAILED")
    require(
        target.is_file() and not target.is_symlink() and 0 < target.stat().st_size <= 2048 * MB,
        "BAD_DOWNLOAD",
    )
    if record["type"] == "image":
        require(target.stat().st_size <= 128 * MB, "BAD_DOWNLOAD")
        check_picture(target.read_bytes())
    else:
        check_av(target, record["type"], cancel)
    return filehash(target, signature(target), cancel)
