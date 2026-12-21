"""Incremental media scan. Skip all links and hidden/system folders."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from localmedia import BASE, OMIT, TYPES, digest, media, names, scan
from storage import Fault, check, join, safe


def signature(path):
    s = path.lstat()
    if s.st_file_attributes & OMIT:
        raise Fault("LINK")
    return [s.st_size, s.st_mtime_ns, s.st_ino]


def run_local(previous, known, progress, cancel, root=BASE):
    if not root.is_dir() or root.is_symlink() or root.lstat().st_file_attributes & OMIT:
        raise Fault("LOCAL_MISSING")
    paths = list(scan(root))
    old = {q["path"]: q for q in previous}
    hashes = {q["sha"]: q for q in previous}
    rows = []
    pics = {}
    errors = []

    def one(path):
        check(cancel)
        try:
            stamp = signature(path)
            seen = old.get(str(path))
            if (
                seen
                and seen.get("sig") == stamp
                and (seen.get("thumb") in known or seen["type"] == "音频")
            ):
                return seen, None, None
            kind = TYPES[path.suffix[1:].lower()]
            sha = digest(path)
            if signature(path) != stamp:
                raise Fault("BUSY")
            if seen and seen["sha"] == sha and (seen.get("thumb") in known or seen["type"] == "音频"):
                return dict(seen, sig=stamp), None, None
            prior = hashes.get(sha)
            if root == BASE:
                name, cat, tags = names(path, kind)
            else:
                name, cat, tags = path.stem, kind, []
            if prior and prior["type"] == kind and prior["path"] == str(path):
                name, cat = prior["name"], prior["category"]
                tags = list(dict.fromkeys(prior["tags"] + tags))
            key = "l" + sha
            img = None
            issue = None
            if prior and prior.get("thumb") in known and prior["type"] == kind:
                detail = prior["detail"]
            else:
                buf = BytesIO()
                try:
                    fact = media(path, kind, buf)
                except Exception:
                    fact = []
                    issue = "LOCAL_PREVIEW"
                if buf.getvalue().startswith(b"\xff\xd8") and buf.getvalue().endswith(b"\xff\xd9"):
                    img = buf.getvalue()
                if kind != "音频" and not img:
                    issue = "LOCAL_PREVIEW"
                detail = join(path.suffix[1:].upper(), *fact, f"{stamp[0] / 1048576:.2f} MiB")
            if signature(path) != stamp:
                raise Fault("BUSY")
            row = dict(
                sha=sha,
                path=str(path),
                type=kind,
                name=safe(name),
                category=cat,
                tags=[safe(t) for t in tags],
                detail=detail,
                sig=stamp,
                thumb=key if img or key in known else "",
            )
            if (
                prior
                and prior["type"] == kind
                and not Path(prior["path"]).exists()
                and Path(prior["path"]).name != path.name
            ):
                row["before"] = Path(prior["path"]).name
            return row, img, issue
        except (OSError, Fault, ValueError):
            return old.get(str(path)), None, "LOCAL_READ"

    with ThreadPoolExecutor(max_workers=2) as pool:
        for j, (row, blob, code) in enumerate(pool.map(one, paths), 1):
            check(cancel)
            if row:
                rows.append(row)
                if blob and row["thumb"]:
                    pics[row["thumb"]] = blob
            if code:
                errors.append(code)
            if j % 25 == 0 or j == len(paths):
                progress("local", j, len(paths))
    if previous and not rows:
        raise Fault("LOCAL_MISSING")
    return rows, pics, errors
