"""Read-only index of the user's existing media folders. No writes to original files."""

import hashlib
import re
import stat
import subprocess as sp
from io import BytesIO

from PIL import Image, ImageOps, ImageStat
from storage import BASE, FF, Fault

TYPES = {
    e: k
    for k, ext in {
        "图片": "png jpg jpeg gif webp bmp tif tiff avif",
        "视频": "mp4 mov webm mkv flv m4v avi mts m2ts wmv mpg mpeg",
        "音频": "mp3 wav aac flac ogg opus m4a wma",
    }.items()
    for e in ext.split()
}
OMIT = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_SYSTEM


def sort_key(f):
    return tuple((0, int(p)) if p.isdigit() else (1, p.casefold()) for p in re.split(r"(\d+)", f.name))


def scan(p):
    if p.is_symlink() or p.lstat().st_file_attributes & OMIT:
        return
    for f in sorted(p.iterdir(), key=sort_key):
        attr = f.lstat()
        if f.name.startswith(".") or attr.st_file_attributes & OMIT:
            continue
        if stat.S_ISDIR(attr.st_mode):
            yield from scan(f)
        elif stat.S_ISREG(attr.st_mode) and f.suffix[1:].lower() in TYPES:
            yield f


def names(f, kind):
    """Derive labels from generic media types and the user's own folder names."""
    from inference import category

    parts = list(f.relative_to(BASE).parts[:-1])
    typ = {"图片": "image", "视频": "video", "音频": "audio"}[kind]
    label = category("/".join(parts + [f.stem]), typ)
    return f.stem, label, list(dict.fromkeys(parts + [f.suffix[1:].upper()]))


def thumb(im, out):
    if im.width * im.height > 48_000_000:
        raise Fault("LARGE")
    im = ImageOps.exif_transpose(im)
    im.thumbnail((420, 420), Image.Resampling.LANCZOS)
    if im.mode in ("P", "RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (183, 190, 195))
        bg.paste(im, mask=im.getchannel("A"))
        im = bg
    im.convert("RGB").save(out, "JPEG", quality=81, optimize=True)


def media(f, kind, out):
    if kind == "图片":
        with Image.open(f) as im:
            w, h = im.size
            frames = getattr(im, "n_frames", 1)
            if frames > 1:
                im.seek(frames // 3)
            thumb(im, out)
            return [f"{w}×{h}"] + ([f"{frames} 帧"] if frames > 1 else [])
    if not FF.is_file():
        return []
    cmd = [str(FF), "-nostdin", "-hide_banner", "-protocol_whitelist", "file,pipe", "-threads", "2"]
    if kind == "视频":
        cmd += ["-ss", "0.5"]
    cmd += ["-i", str(f)]
    if kind == "视频":
        cmd += [
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-an",
            "-sn",
            "-vf",
            "scale=420:420:force_original_aspect_ratio=decrease",
            "-f",
            "image2pipe",
            "-threads",
            "1",
            "-c:v",
            "mjpeg",
            "-q:v",
            "2",
            "-",
        ]
    else:
        cmd += ["-t", "0.01", "-vn", "-sn", "-f", "null", "-"]

    def run():
        return sp.run(cmd, capture_output=True, timeout=60, creationflags=sp.CREATE_NO_WINDOW)

    p = run()
    s = p.stderr.decode("utf-8", "replace").split("Stream mapping:")[0]
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", s)
    duration = (int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3])) if dur else 0
    details = []
    if kind == "视频":
        dims = re.search(r"Video: .*?\b(\d{2,5})x(\d{2,5})\b", s)
        fps = re.search(r"([\d.]+) fps\b", s)
        if dims:
            details += [f"{dims[1]}×{dims[2]}"]
        if fps:
            details += [f"{fps[1]} fps"]
        for t in [None, duration * 0.57, 0]:
            if t is not None:
                cmd[cmd.index("-ss") + 1] = str(t)
                p = run()
            if not p.stdout:
                continue
            with Image.open(BytesIO(p.stdout)) as im:
                if t != 0 and ImageStat.Stat(im.convert("L")).stddev[0] < 5:
                    continue
                thumb(im, out)
                break
    else:
        hz = re.search(r"Audio: .*?(\d+) Hz", s)
        if hz:
            details += [f"{hz[1]} Hz"]
    if duration:
        details += [f"{duration:g} 秒"]
    return details


def digest(f):
    with f.open("rb") as fo:
        return hashlib.file_digest(fo, "sha256").hexdigest()
