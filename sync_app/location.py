"""Private per-user state lives outside the program, media tree and release archive."""

import json
import os
import shutil
import stat
from pathlib import Path

CODE = Path(__file__).resolve().parent
PACKAGE = CODE.parent


def local_path(value):
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError("PATH")
    item = Path(value)
    if not item.is_absolute() or str(item).startswith("\\\\") or item == Path(item.anchor):
        raise ValueError("ABSOLUTE_LOCAL_PATH")
    for part in (item, *item.parents):
        if os.path.lexists(part) and (
            part.is_symlink()
            or part.is_junction()
            or getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("LINK")
    return item.resolve()


def apart(a, b):
    if a.is_relative_to(b) or b.is_relative_to(a):
        raise ValueError("OVERLAP")


def data_dir():
    home = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share")
    folder = local_path(os.getenv("UPDREAM_ASSETS_DATA") or home / "UpdreamAssets")
    apart(folder, PACKAGE)
    local_path(folder / "sync_app")
    return folder


DATA = data_dir()
SETTINGS = DATA / "settings.json"
FIELDS = ("library", "cli", "ffmpeg")


def options(library, cli, ffmpeg, initializing=False):
    root, executable, ff = (local_path(value) for value in (library, cli, ffmpeg))
    apart(root, DATA)
    apart(root, PACKAGE)
    if root == Path.home().resolve() or Path.home().resolve().is_relative_to(root):
        raise ValueError("PRIVATE_DIRECTORY")
    for path, name in ((executable, "updream.exe"), (ff, "ffmpeg.exe")):
        if path.name.lower() != name or path.is_relative_to(root) or path.is_relative_to(DATA):
            raise ValueError("EXECUTABLE")
        if initializing and not path.is_file():
            raise ValueError("MISSING_TOOL")
    if initializing and not root.is_dir():
        raise ValueError("MISSING_LIBRARY")
    return root, executable, ff


def resolve_tool(value, name):
    if value:
        return local_path(value)
    found = shutil.which(name)
    if not found or Path(found).resolve().parent == Path.cwd().resolve():
        raise ValueError("MISSING_TOOL")
    return local_path(found)


def paths():
    if not os.path.lexists(SETTINGS):
        # Never fall back to the process working directory or a user's entire profile.
        return DATA / "unconfigured", DATA / "disabled-cli", DATA / "disabled-ffmpeg"
    local_path(SETTINGS)
    if not SETTINGS.is_file() or SETTINGS.stat().st_size > 16384:
        raise ValueError("SETTINGS")
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != set(FIELDS):
        raise ValueError("SETTINGS")
    return options(*(data[k] for k in FIELDS))
