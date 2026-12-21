"""Initialize and launch the Windows desktop app. Only an explicit init creates a profile."""

from __future__ import annotations

import argparse
import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "sync_app"
sys.path.insert(0, str(APP))
ERRORS = {
    "ALREADY_CONFIGURED": "数据目录中已有文件。请直接启动，或为新账号选择一个新的空数据目录。",
    "MISSING_TOOL": "需要 updream.exe 和 ffmpeg.exe。请提供可信可执行文件的绝对路径，或将它们放入 PATH。",
    "EXECUTABLE": "请在素材目录和数据目录外选择 updream.exe 与 ffmpeg.exe。",
    "MISSING_LIBRARY": "请选择已有的本机媒体目录。",
    "PRIVATE_DIRECTORY": "请选择专用素材目录，不能选择整个用户目录。",
    "ABSOLUTE_LOCAL_PATH": "仅支持本机绝对路径，不能选盘符根目录或网络共享。",
    "LINK": "目录不能是符号链接或重解析点。",
    "OVERLAP": "素材目录、程序目录和数据目录应彼此独立。",
    "AUTH_INVALID": "请先在本机配置并验证 Updream CLI 的登录。",
    "NO_CLI": "找不到 Updream CLI。",
    "UNCONFIGURED": "请先运行 init 或双击 Start.cmd。",
    "DEPENDENCIES": "请安装 Python 3.13、Tk 和 requirements.txt 中的依赖。",
    "DIAGNOSTIC": "自检未通过。请检查本机配置、程序文件和素材目录。",
    "WINDOWS": "同步中心需要 Windows 和 Python 3.13。其他平台可使用独立的离线演示。",
}


def blank(owner, library):
    import storage as st

    return {
        "schema": st.SCHEMA,
        "owner": owner,
        "library": st.digest(str(library).casefold()),
        "cloud": [],
        "local": [],
        "global": [],
        "folders": {},
        "fullLibrary": False,
        "liveCount": 0,
        "cache": {},
        "audio": {},
        "labels": {},
        "checked": "",
        "lastOK": "",
        "lastCloud": "",
        "lastLocal": "",
        "history": [],
        "version": "empty",
        "warnings": [],
        "unused": {},
        "accepted": [],
        "changes": [],
        "errors": [],
        "discovered": 0,
    }


def initialize(library, cli=None, ffmpeg=None):
    import location as loc

    if loc.DATA.exists() and (not loc.DATA.is_dir() or any(loc.DATA.iterdir())):
        raise ValueError("ALREADY_CONFIGURED")
    settings = loc.options(
        library,
        loc.resolve_tool(cli, "updream.exe"),
        loc.resolve_tool(ffmpeg, "ffmpeg.exe"),
        initializing=True,
    )
    import storage as st

    st.BASE, st.CLI, st.FF = settings
    import remote

    remote.CLI = st.CLI
    owner = remote.Client(threading.Event()).owner()
    import engine

    state = blank(owner, st.BASE)
    engine.BASE = st.BASE
    page = engine.make_html(state, {})
    state["htmlHash"] = st.digest(page)
    # Construct a fresh, empty catalogue before making it available to the desktop app.
    loc.DATA.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=loc.DATA.parent, prefix=".updream-setup-") as directory:
        stage = Path(directory)
        root = stage / "sync_app"
        root.mkdir()
        with st.Catalog(root / st.DB.name, create=True) as db:
            db.save(state, {})
            if db.read()["owner"] != owner:
                raise ValueError("DIAGNOSTIC")
        st.atomic(stage / st.LIB.name, page)
        st.atomic(stage / loc.SETTINGS.name, st.jstr(dict(zip(loc.FIELDS, map(str, settings)))))
        st.atomic(root / "live.js", "/* Offline */\n")
        st.atomic(root / "session.lock", "0")
        if loc.DATA.exists():
            # Accept an explicitly chosen, empty state directory. Never replace a user's files.
            moved = []
            try:
                for name in ("sync_app", st.LIB.name, loc.SETTINGS.name):
                    (stage / name).rename(loc.DATA / name)
                    moved.append(name)
            except OSError:
                for name in reversed(moved):
                    (loc.DATA / name).rename(stage / name)
                raise
        else:
            stage.rename(loc.DATA)
    return {"ok": True, "initialized": True, "files_enabled": False, "web_editor": False}


def interactive_setup():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    import location as loc

    win = tk.Tk()
    win.withdraw()
    try:
        path = filedialog.askdirectory(
            parent=win, title="选择专用素材目录。原文件自动传输默认关闭", mustexist=True
        )
        if not path:
            return False
        tools = []
        for name in ("updream.exe", "ffmpeg.exe"):
            try:
                value = str(loc.resolve_tool(None, name))
            except ValueError:
                value = filedialog.askopenfilename(
                    parent=win, title="选择可信的 " + name, filetypes=[(name, name)]
                )
            if not value:
                return False
            tools.append(value)
        message = (
            "本地素材目录\n"
            + path
            + "\n\n私有数据目录\n"
            + str(loc.DATA)
            + "\n\n使用以下程序\n"
            + "\n".join(tools)
            + "\n\n启动后会读取账号、项目画布和个人资产，并在本机生成含预览和提示词的索引。"
            "原文件双向同步和网页编辑默认关闭。\n\n确认用这些目录和程序初始化？"
        )
        if not messagebox.askokcancel("Updream 资产管理器", message, parent=win):
            return False
        initialize(path, *tools)
        return True
    finally:
        win.destroy()


def desktop(check=False):
    import location as loc

    if not loc.SETTINGS.is_file():
        if check:
            raise ValueError("UNCONFIGURED")
        if not interactive_setup():
            return 0
        # The freshly launched interpreter reads the completed profile and its pinned paths.
        return subprocess.call([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "run"])
    if check:
        namespace = runpy.run_path(str(APP / "desktop.pyw"), run_name="center_check")
        namespace["diagnostic"]()
        return 0
    runpy.run_path(str(APP / "desktop.pyw"), run_name="__main__")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Updream 个人素材同步中心")
    commands = parser.add_subparsers(dest="command")
    init = commands.add_parser("init", help="初始化独立的本机数据目录并核对 CLI 账号")
    init.add_argument("--library", required=True, help="专用媒体根目录")
    init.add_argument("--cli", help="updream.exe 绝对路径")
    init.add_argument("--ffmpeg", help="ffmpeg.exe 绝对路径")
    commands.add_parser("check", help="离线检查已初始化的目录、索引和桌面组件")
    commands.add_parser("run", help="打开同步中心，首次启动时选择目录")
    args = parser.parse_args()
    try:
        if os.name != "nt" or sys.version_info < (3, 13):
            raise ValueError("WINDOWS")
        if args.command == "init":
            print(json.dumps(initialize(args.library, args.cli, args.ffmpeg)))
            return 0
        return desktop(check=args.command == "check")
    except Exception as exc:
        code = "DEPENDENCIES" if isinstance(exc, ImportError) else getattr(exc, "code", str(exc))
        if code not in ERRORS:
            code = "DIAGNOSTIC"
        message = ERRORS[code]
        if args.command in (None, "run") and not sys.stderr:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "Updream 资产管理器", 16)
        else:
            print(
                json.dumps(
                    {"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False
                )
            )
        return 1


if __name__ == "__main__":
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf8", errors="replace")
    raise SystemExit(main())
