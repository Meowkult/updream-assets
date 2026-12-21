"""Private local catalogue with parameterized SQL. Paths, prompts and previews stay on this machine."""

import datetime
import gzip
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path

from location import CODE, DATA, paths

ROOT = DATA / "sync_app"
LIB = DATA / "创作资产库.html"
BASE, CLI, FF = paths()
DB = ROOT / "catalog.sqlite3"
TEMPLATE = CODE / "library.html"
SCHEMA = 2


def stamp():
    return datetime.datetime.now().isoformat(timespec="seconds")


def jstr(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(x):
    return hashlib.sha256(x.encode("utf8") if isinstance(x, str) else x).hexdigest()


def valid_id(x):
    return bool(re.fullmatch(r"[1-9]\d{0,20}", str(x), re.ASCII))


def safe(s):
    if not isinstance(s, str):
        return ""
    s = re.sub(r"@\[([^\]]*)\]\(https?://[^)]+\)", r"【\1】", s)
    s = re.sub(r'(?i)(?:https?|s3|blob|data)://[^\s"<>，。；）]+', "[原素材链接]", s)
    s = re.sub(
        r"(?i)(?:sk-[\w.-]{10,}|Bearer\s+[\w.+/-]{10,}|data:[\w.+/-]+;base64,[a-z0-9+/=]{50,})",
        "[已隐藏]",
        s,
    )
    return s.replace("\x00", "").strip()


def uid(url):
    return digest(url.split("?")[0].split("#")[0]) if url and isinstance(url, str) else ""


def fresh(seq):
    return list(dict.fromkeys(q for q in seq if q))


def join(*args):
    return " · ".join(fresh(args))


def atomic(file, raw):
    file = Path(file)
    fd, name = tempfile.mkstemp(prefix=".saving-", dir=file.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw.encode("utf8") if isinstance(raw, str) else raw)
            f.flush()
            os.fsync(f.fileno())
        for i in range(5):
            try:
                os.replace(name, file)
                break
            except PermissionError:
                if i == 4:
                    raise
                time.sleep(0.12 * (i + 1))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def live(info):
    # Only local status, numbers, and a random per-launch form token. No Updream login data.
    body = {
        k: info.get(k)
        for k in [
            "status",
            "phase",
            "current",
            "total",
            "version",
            "checked",
            "lastOK",
            "lastCloud",
            "lastLocal",
            "warnings",
            "interval",
        ]
    }
    body["time"] = int(time.time())
    link = info.get("editor")
    if (
        body["status"] in ("ready", "working")
        and link
        and re.fullmatch("[0-9a-f]{64}", link.get("session", ""))
        and 1024 <= link.get("port", 0) <= 65535
    ):
        body["editor"] = {"port": int(link["port"]), "session": link["session"]}
    atomic(
        ROOT / "live.js",
        "window.catalogPulse&&window.catalogPulse(" + jstr(body).replace("<", r"\u003c") + ");\n",
    )


class Catalog:
    def __init__(self, path=DB, create=False, readonly=False):
        if not create and not path.is_file():
            raise RuntimeError("MISSING_DB")
        if readonly and create:
            raise ValueError("Readonly database cannot be created")
        self.db = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro" if readonly else str(path), timeout=4, uri=readonly
        )
        if readonly:
            self.db.execute("PRAGMA query_only=ON")
        if create:
            with self.db:
                self.db.executescript(
                    "CREATE TABLE IF NOT EXISTS state(slot TEXT PRIMARY KEY, body BLOB NOT NULL);CREATE TABLE IF NOT EXISTS previews(id TEXT PRIMARY KEY, body BLOB NOT NULL);"
                )

    def read(self, slot="now"):
        rec = self.db.execute("SELECT body FROM state WHERE slot=?", (slot,)).fetchone()
        if not rec:
            raise RuntimeError("EMPTY_DB")
        d = json.loads(gzip.decompress(rec[0]))
        if d["schema"] != SCHEMA:
            raise RuntimeError("BAD_DB")
        if d.get("library") and digest(str(BASE.resolve()).casefold()) != d["library"]:
            raise Fault("UNSAFE_ROOT")
        return d

    def keys(self):
        return {r[0] for r in self.db.execute("SELECT id FROM previews")}

    def pictures(self):
        return dict(self.db.execute("SELECT id,body FROM previews"))

    def stage(self, data, thumbs):
        data = gzip.compress(jstr(data).encode("utf8"), compresslevel=3)
        self.db.execute(
            "INSERT OR REPLACE INTO state SELECT 'previous',body FROM state WHERE slot='now'"
        )
        self.db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", ("now", data))
        self.db.executemany("INSERT OR REPLACE INTO previews VALUES(?,?)", thumbs.items())

    def save(self, data, thumbs):
        with self.db:
            self.stage(data, thumbs)

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Cancelled(Exception):
    pass


class Fault(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def check(cancel):
    if cancel.is_set():
        raise Cancelled()


def single_writer(operation):
    """Serialize complete read/verify/commit passes across the GUI and the local Codex tool."""
    import functools
    import inspect

    signature = inspect.signature(operation)

    @functools.wraps(operation)
    def wrapped(*args, **kwargs):
        import msvcrt

        params = signature.bind(*args, **kwargs).arguments
        path = Path(params.get("dbpath", DB)).with_suffix(".writer.lock")
        cancel = params.get("cancel")
        deadline = time.monotonic() + 30
        with path.open("a+b") as lock:
            if not lock.tell():
                lock.write(b"0")
                lock.flush()
            while True:
                if cancel is not None:
                    check(cancel)
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise Fault("EDIT_BUSY") from None
                    time.sleep(0.15)
            try:
                return operation(*args, **kwargs)
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    return wrapped
