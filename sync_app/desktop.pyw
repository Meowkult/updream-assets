# -*- coding: utf-8 -*-
"""User-opened sync window. Optional loopback-only editor, no autostart or computer control."""

import ctypes
import datetime
import os
import queue
import re
import sqlite3
import sys
import threading
import time
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from storage import DB, LIB, ROOT, Cancelled, Catalog, Fault, atomic, live

try:
    import engine
    import reconcile
    from edit_bridge import EditBridge, Ticket
    from organizer import Organizer
    from sync_panel import FilePanel
    from sync_panel import message as file_message
except ImportError:
    messagebox.showerror(
        "创作资产库",
        "同步组件未能加载。请确认 sync_app 文件完整，并使用装有 Pillow 的 Python 3.13。仍可单独打开创作资产库.html。",
    )
    raise
FG = "#1e332e"
GREEN = "#176856"
DIM = "#5f726c"
BG = "#f3f6f4"
WHITE = "#ffffff"
WARN = "#9a5916"
STAGES = {
    "account": "核对 CLI 账号",
    "project": "读取项目、画布与素材",
    "global": "核对全局资产和新增来源",
    "folder": "核对目录层级",
    "preview": "缓存新预览图",
    "local": "检查本机素材库",
    "pack": "校验并保存索引",
}
BOUNDS = {
    "account": (1, 4),
    "project": (4, 25),
    "global": (25, 73),
    "folder": (73, 78),
    "preview": (78, 86),
    "local": (86, 95),
    "pack": (95, 100),
}
RATES = {"每 15 分钟": 900, "每 30 分钟": 1800, "每 60 分钟": 3600, "仅启动时": 0}
STAGES["global"] = "读取个人全局文件与目录"
STAGES["edit"] = "核对并更新单个云端文件"
BOUNDS["edit"] = (2, 100)
STAGES.update(
    disk="核对磁盘原件",
    compare="匹配官网记录与本机文件",
    exchange="传输原件与同步更名",
    file_up="上传原文件（MiB）",
    file_down="下载官方文件并核验",
    readback="回读上传内容（MiB）",
)
BOUNDS.update(file_up=(12, 12), file_down=(12, 12), readback=(12, 12))
BOUNDS.update(
    disk=(1, 10),
    compare=(1, 12),
    exchange=(12, 55),
    account=(55, 57),
    project=(57, 71),
    **{"global": (71, 78)},
    folder=(78, 81),
    preview=(81, 91),
    local=(91, 96),
    pack=(96, 100),
)


class IdReader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}

    def handle_starttag(self, tag, attrs):
        key = dict(attrs).get("data-testid") or ""
        hit = re.fullmatch(r"assets-file-card-([1-9][0-9]{10,20})", key)
        if hit:
            self.ids[hit[1]] = None
        if len(self.ids) > 500:
            raise ValueError("limit")


def extract_ids(text, saved=False):
    if len(text) > 32000000:
        raise ValueError("limit")
    ids = []
    if saved:
        reader = IdReader()
        reader.feed(text)
        reader.close()
        return list(reader.ids)
    if not ids and not saved and re.fullmatch(r"[\s,，、;；0-9]+", text):
        parts = [q for q in re.split(r"[\s,，、;；]+", text.strip()) if q]
        if all(re.fullmatch(r"[1-9][0-9]{10,20}", q) for q in parts):
            ids = parts
    ids = list(dict.fromkeys(ids))
    if len(ids) > 500:
        raise ValueError("limit")
    return ids


class Lock:
    def __init__(self):
        import msvcrt

        self.m = msvcrt
        self.file = (ROOT / "session.lock").open("a+b")
        if not self.file.tell():
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            self.m.locking(self.file.fileno(), self.m.LK_NBLCK, 1)
            self.ok = True
        except OSError:
            self.ok = False

    def close(self):
        if self.ok:
            self.file.seek(0)
            self.m.locking(self.file.fileno(), self.m.LK_UNLCK, 1)
        self.file.close()


def open_view():
    try:
        os.startfile(str(LIB))
    except OSError:
        messagebox.showinfo("创作资产库", "请打开本机数据目录中的「创作资产库.html」。")


def button(parent, label, run, style="normal"):
    fg, bg = (
        (WHITE, GREEN)
        if style == "primary"
        else (GREEN, "#e1f1eb")
        if style == "pale"
        else (FG, "#eaf0ee")
    )
    return tk.Button(
        parent,
        text=label,
        command=run,
        fg=fg,
        bg=bg,
        font=("Microsoft YaHei UI", 10, "bold"),
        relief="flat",
        borderwidth=0,
        padx=16,
        pady=8,
        activebackground="#bbdfd1",
        activeforeground=FG,
        highlightthickness=0,
        cursor="hand2",
        takefocus=True,
    )


def label(parent, text, size=10, color=FG, bold=False, **kw):
    return tk.Label(
        parent,
        text=text,
        font=("Microsoft YaHei UI", size, "bold" if bold else "normal"),
        fg=color,
        bg=parent.cget("bg"),
        anchor="w",
        justify="left",
        **kw,
    )


class SyncWindow:
    def __init__(self, root, preview=False):
        self.root = root
        self.preview = preview
        self.bridge = None
        self.editor = None
        self.editing = None
        self.connected = False
        self.interactive = tk.BooleanVar(root, value=False)
        try:
            self.interactive.set((ROOT / "web-edit.txt").read_text(encoding="utf8").strip() == "on")
        except OSError:
            pass
        self.busy = False
        self.closing = False
        self.cancel = threading.Event()
        self.q = queue.Queue()
        self.progress = 0
        self.last_live = 0
        self.stopped = False
        self.state = "ready"
        self.next = None
        self.manual = ()
        self.step = {"phase": "account", "current": 0, "total": 1}
        self.next_probe = 0
        self.seen_db = DB.stat().st_mtime_ns
        with Catalog() as db:
            s = db.read()
        self.result = s
        self.interval = tk.StringVar(root, value="每 30 分钟")
        try:
            rate = (ROOT / "interval.txt").read_text(encoding="utf8").strip()
            if rate in RATES:
                self.interval.set(rate)
        except OSError:
            pass
        root.title("创作资产库   ·   同步中心")
        root.configure(bg=BG)
        self.scale = max(1, root.winfo_fpixels("1i") / 96.0)
        w = int(min(root.winfo_screenwidth() * 0.91, 586 * self.scale))
        body = tk.Frame(root, bg=BG, padx=23, pady=18)
        body.pack(expand=True, fill="both")
        head = tk.Frame(body, bg=BG)
        head.pack(fill="x")
        label(head, "创作资产库", 17, FG, True).pack(side="left")
        label(head, "UPDREAM    /    双向同步", 9, GREEN, True).pack(side="right")
        self.headnote = label(body, "正在读取本机同步设置。", 9, DIM, wraplength=w - 55)
        self.headnote.pack(fill="x", pady=(3, 12))
        card = tk.Frame(
            body, bg=WHITE, padx=15, pady=12, highlightbackground="#d9e5df", highlightthickness=1
        )
        card.pack(fill="x")
        row = tk.Frame(card, bg=WHITE)
        row.pack(fill="x")
        self.msg = label(row, "已载入上次索引", 12, GREEN, True)
        self.msg.pack(side="left")
        self.pct = label(row, "", 9, DIM)
        self.pct.pack(side="right")
        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Sync.Horizontal.TProgressbar",
            troughcolor="#e9efed",
            background=GREEN,
            lightcolor=GREEN,
            darkcolor=GREEN,
            borderwidth=0,
            thickness=6,
        )
        self.bar = ttk.Progressbar(card, style="Sync.Horizontal.TProgressbar", maximum=100, value=0)
        self.bar.pack(fill="x", pady=(10, 9))
        self.last = label(card, "", 9, DIM)
        self.last.pack(fill="x")
        metrics = tk.Frame(card, bg=WHITE)
        metrics.pack(fill="x", pady=(12, 2))
        self.metrics = []
        for j, title in enumerate(("全局文件", "个人项目", "本地文件", "索引条目")):
            metrics.columnconfigure(j, weight=1, uniform="cell")
            box = tk.Frame(metrics, bg="#f2f7f4", padx=12, pady=5)
            box.grid(row=0, column=j, sticky="nsew", padx=(0, 5 if j < 3 else 0))
            v = label(box, "–", 15, FG, True)
            v.pack(fill="x")
            self.metrics.append(v)
            label(box, title, 9, DIM).pack(fill="x")
        self.info = label(body, "", 9, DIM, wraplength=w - 72)
        self.info.pack(fill="x", pady=(10, 2))
        self.files = FilePanel(self, body, s, w)
        controls = tk.Frame(body, bg=BG)
        controls.pack(fill="x", pady=(10, 10))
        self.view = button(controls, "打开资产库", open_view, "primary")
        self.view.pack(side="left", padx=(0, 9))
        self.action = button(controls, "立即同步", self.action_event, "pale")
        self.action.pack(side="left")
        self.add = button(controls, "整理云端资产", self.organize, "pale")
        self.add.pack(side="right")
        self.add.config(state="disabled")
        options = tk.Frame(body, bg=BG)
        options.pack(fill="x")
        label(options, "打开此窗口后", 9, DIM).pack(side="left", padx=(0, 8))
        picker = ttk.Combobox(
            options,
            state="readonly",
            textvariable=self.interval,
            values=list(RATES),
            width=13,
            font=("Microsoft YaHei UI", 9),
        )
        picker.bind("<<ComboboxSelected>>", self.set_rate)
        picker.pack(side="left")
        self.when = label(options, "", 9, DIM)
        self.when.pack(side="right")
        opts = tk.Frame(body, bg=BG)
        opts.pack(fill="x", pady=(10, 4))
        self.connect = tk.Checkbutton(
            opts,
            text="允许从本机资产库网页编辑",
            bg=BG,
            fg=FG,
            activebackground=BG,
            selectcolor=WHITE,
            variable=self.interactive,
            font=("Microsoft YaHei UI", 9),
            command=self.toggle_web,
        )
        self.connect.pack(side="left")
        self.manual_button = button(opts, "补录编号", self.add_ids)
        self.manual_button.config(font=("Microsoft YaHei UI", 9), pady=2, padx=7)
        self.manual_button.pack(side="right")
        self.status = label(body, "正在等待首次云端目录核对。", 9, DIM, wraplength=w - 56)
        self.status.pack(fill="x", pady=(1, 4))
        label(
            body, "最小化可继续同步。关闭本窗口会停止同步和网页编辑。", 9, DIM, wraplength=w - 52
        ).pack(fill="x")
        self.describe()
        root.protocol("WM_DELETE_WINDOW", self.exit)
        root.bind("<F5>", lambda e: None if self.busy else self.begin())
        root.update_idletasks()
        w = max(w, root.winfo_reqwidth())
        root.geometry(str(w) + "x" + str(root.winfo_reqheight()) + "+52+62")
        root.resizable(True, True)
        if not preview:
            root.after(150, self.begin)
            if "--resume" not in sys.argv[1:]:
                root.after(320, open_view)
            root.after(125, self.tick)

    def log(self):
        if self.preview:
            return
        a = self.result
        link = self.bridge.info() if self.bridge and self.connected and not self.closing else None
        try:
            live(
                dict(
                    status=self.state,
                    editor=link,
                    version=a.get("version", ""),
                    checked=a.get("checked", ""),
                    lastOK=a.get("lastOK", ""),
                    lastCloud=a.get("lastCloud", ""),
                    lastLocal=a.get("lastLocal", ""),
                    interval=RATES[self.interval.get()],
                    warnings=len(a.get("warnings", [])),
                    **self.step,
                )
            )
        except OSError:
            pass
        self.last_live = time.monotonic()

    def set_rate(self, _=None):
        try:
            atomic(ROOT / "interval.txt", self.interval.get())
        except OSError:
            pass
        self.schedule()
        self.log()

    def schedule(self):
        seconds = RATES[self.interval.get()]
        self.next = time.monotonic() + seconds if seconds and not self.busy else None
        self.when.config(
            text="下次 "
            + (datetime.datetime.now() + datetime.timedelta(seconds=seconds)).strftime("%H:%M")
            if self.next
            else ("本轮结束后计时" if self.busy else "可随时手动同步")
        )

    def describe(self):
        v = self.result
        m = v.get("stats") or engine.current_size(v)
        for l, val in zip(self.metrics, [m["global"], m["projects"], m["local"], v.get("count", "–")]):
            l.config(text=str(val))
        self.files.refresh(True)
        self.last.config(text="上次索引更新  " + (v.get("lastOK") or "尚未完成").replace("T", " "))
        issues = v.get("warnings") or []
        if issues:
            self.info.config(text="。".join(issues[:2])[:58] + "。详见资产库的「同步详情」。", fg=WARN)
        else:
            ch = v.get("changes") or []
            msg = (
                "   ".join(c["label"] + " " + str(c["count"]) for c in ch[:3])
                if ch
                else "已核对 "
                + str(m["assets"])
                + " 条项目资产、"
                + str(m["nodes"])
                + " 个节点和 "
                + str(m["edges"])
                + " 条连线。"
            )
            if self.manual:
                msg = "已核实 " + str(len(v.get("accepted", []))) + " 个补录编号。" + msg
            self.info.config(text=msg, fg=DIM)

    def action_event(self):
        if self.editing:
            return
        if self.busy:
            self.cancel.set()
            self.msg.config(text="正在停止，保留上次快照")
            self.action.config(state="disabled")
        else:
            self.begin()

    def begin(self, manual=()):
        if self.busy or self.closing or self.files.busy:
            return
        self.files.mode_busy(True)
        self.manual = manual
        self.cancel = threading.Event()
        self.busy = True
        self.state = "working"
        self.progress = 0
        self.manual_button.config(state="disabled")
        if self.editor:
            self.editor.set_busy(True)
        self.action.config(text="停止本轮", state="normal")
        self.add.config(state="disabled")
        self.step = {"phase": "account", "current": 0, "total": 1}
        self.msg.config(text="正在连接 Updream", fg=GREEN)
        self.schedule()
        self.log()

        def worker():
            try:

                def report(phase, i, n):
                    self.q.put(("progress", (phase, i, n)))

                res = reconcile.run_cycle(self.cancel, report, manual)
                self.q.put(("finish", res))
            except Cancelled:
                self.q.put(("stop", None))
            except Exception as e:
                s = e.code if isinstance(e, Fault) else "SAVE" if isinstance(e, OSError) else "RETRY"
                self.q.put(
                    ("fail", engine.MESSAGES.get(s, file_message(s)) + "  [" + type(e).__name__ + "]")
                )

        threading.Thread(target=worker, name="updream-library", daemon=False).start()

    def exit(self):
        self.closing = True
        self.next = None
        self.cancel.set()
        self.state = "stopped"
        self.log()
        self.close_bridge()
        if self.busy:
            self.root.withdraw()
        else:
            self.root.destroy()

    def close_bridge(self):
        if self.bridge:
            self.bridge.close()
            self.bridge = None

    def toggle_web(self):
        try:
            atomic(ROOT / "web-edit.txt", "on" if self.interactive.get() else "off")
        except OSError:
            pass
        self.update_access()
        self.log()

    def update_access(self):
        self.files.mode_busy(self.busy)
        self.add.config(state="normal" if self.connected and not self.busy else "disabled")
        if self.closing or self.preview or not self.connected or not self.interactive.get():
            self.close_bridge()
        elif not self.bridge:
            try:
                self.bridge = EditBridge(self.q)
            except OSError:
                pass
        if not self.connected:
            self.status.config(text="全局目录还未核实，暂时只能浏览。请先完成一次同步。", fg=WARN)
        elif self.bridge:
            self.status.config(text="网页编辑已连接本机 127.0.0.1。也可直接点「整理云端资产」。", fg=DIM)
        else:
            self.status.config(text="网页编辑未连接。可以直接点「整理云端资产」修改。", fg=DIM)

    def organize(self):
        if self.closing or not self.connected or self.busy:
            return
        if self.editor:
            self.editor.win.lift()
            self.editor.win.focus_force()
            return
        self.editor = Organizer(self.root, self.submit_native, lambda: setattr(self, "editor", None))

    def submit_native(self, req, callback):
        self.start_save(Ticket(req, callback))

    def start_save(self, task):
        if not task.claim():
            return
        if (
            self.closing
            or not self.connected
            or self.busy
            or self.files.busy
            or (task.callback is None and not self.bridge)
        ):
            task.finish({"ok": False, "code": "EDIT_BUSY" if self.busy else "EDIT_OFF"})
            return
        self.files.mode_busy(True)
        self.editing = task
        self.busy = True
        self.state = "working"
        self.progress = 0
        self.manual = ()
        self.resume_timer = (self.next, self.interval.get())
        self.cancel = threading.Event()
        self.step = dict(phase="edit", current=0, total=4)
        self.msg.config(text="正在核对云端名称和分类", fg=GREEN)
        self.action.config(state="disabled", text="正在保存")
        self.add.config(state="disabled")
        self.manual_button.config(state="disabled")
        self.connect.config(state="disabled")
        if self.editor:
            self.editor.set_busy(True)
        self.schedule()
        self.log()

        def worker():
            try:
                result = engine.apply_edit(task.payload, progress=lambda *v: self.q.put(("progress", v)))
                self.q.put(("saved", result))
            except Exception as ex:
                code = ex.code if isinstance(ex, Fault) and ex.code in engine.MESSAGES else "EDIT_FAILED"
                self.q.put(("save_error", code))

        threading.Thread(target=worker, name="updream-save-single", daemon=False).start()

    def finish_save(self, what, value):
        task = self.editing
        self.editing = None
        self.busy = False
        self.state = "ready"
        recover = False
        if what == "saved":
            self.result = value
            receipt = value["editReceipt"]
            self.describe()
            self.msg.config(text="已同步到 Updream，读回一致", fg=GREEN)
            self.pct.config(text="保存成功")
            self.bar.config(value=100)
            response = {
                "ok": True,
                "receipt": receipt,
                "version": value["version"],
                "checked": value["checked"],
            }
        else:
            recover = value in (
                "SAVED_PENDING",
                "VERIFY_FAILED",
                "UNCERTAIN",
                "REPLACED",
                "CONFLICT",
                "FOLDER_CHANGED",
                "NOT_FOUND",
                "WRONG_OWNER",
                "AUTH_INVALID",
            )
            if recover:
                self.connected = False
            self.msg.config(text="请核对本次修改", fg=WARN)
            self.pct.config(text="")
            self.info.config(text=engine.MESSAGES.get(value, "请先同步，再查看云端结果。"), fg=WARN)
            response = {
                "ok": False,
                "code": value,
                "message": engine.MESSAGES.get(value, "请先核对结果"),
            }
        self.action.config(state="normal", text="立即同步")
        self.manual_button.config(state="normal")
        self.connect.config(state="normal")
        if self.closing:
            self.state = "stopped"
        self.update_access()
        self.schedule()
        old_next, rate = self.resume_timer
        if not self.closing and old_next and rate == self.interval.get():
            self.next = old_next
            due = datetime.datetime.now() + datetime.timedelta(
                seconds=max(0, old_next - time.monotonic())
            )
            self.when.config(text="下次 " + due.strftime("%H:%M"))
        self.log()
        task.finish(response)
        if self.editor:
            if what == "saved" and task.callback is None:
                self.editor.reload()
            self.editor.set_busy(not self.connected)
        if self.closing:
            self.root.destroy()
            return
        if recover:
            self.root.after(800, self.begin)

    def refresh_external(self):
        """Reflect a separate local writer without interrupting a draft or resetting the timer."""
        self.files.refresh()
        self.next_probe = time.monotonic() + 1.5
        try:
            mark = DB.stat().st_mtime_ns
            if mark == self.seen_db:
                return
            with Catalog() as db:
                current = db.read()
        except (OSError, RuntimeError, sqlite3.Error):
            return
        self.seen_db = mark
        if all(self.result.get(k) == current.get(k) for k in ("version", "checked", "lastOK")):
            return
        self.result = current
        self.manual = ()
        self.connected = bool(current.get("fullLibrary"))
        self.state = "ready"
        self.describe()
        self.update_access()
        self.msg.config(text="已载入资产库最新变动", fg=GREEN)
        self.pct.config(text="已更新")
        self.bar.config(value=100)
        if self.editor:
            self.editor.reload()
            self.editor.set_busy(not self.connected)
        self.log()

    def tick(self):
        while not self.q.empty():
            what, v = self.q.get_nowait()
            if what == "request":
                self.start_save(v)
                continue
            if what in ("saved", "save_error"):
                self.finish_save(what, v)
                if self.closing:
                    return
                continue
            if what == "progress":
                phase, i, n = v
                lo, hi = BOUNDS[phase]
                self.progress = max(self.progress, lo + (hi - lo) * i / max(n, 1))
                self.step = dict(phase=phase, current=i, total=n)
                if not self.cancel.is_set():
                    self.msg.config(text=STAGES[phase])
                    self.pct.config(
                        text=(f"{i} / {n}" if n > 1 else "")
                        + "    "
                        + str(min(99, int(self.progress)))
                        + "%"
                    )
                self.bar.config(value=self.progress)
                if time.monotonic() - self.last_live > 1:
                    self.log()
            else:
                self.busy = False
                if what == "finish":
                    self.result = v
                    self.state = "ready"
                    self.describe()
                    self.connected = bool(v.get("fullLibrary"))
                    files = v.get("file_sync") or {}
                    warn = bool(v["warnings"] or files.get("issues") or files.get("pending"))
                    self.msg.config(
                        text="有待核对项目，请看传输详情"
                        if warn and files
                        else "部分来源待重试"
                        if warn
                        else "原文件与索引已核对"
                        if files
                        else "索引已刷新",
                        fg=WARN if warn else GREEN,
                    )
                    self.bar.config(value=100)
                    self.pct.config(text="本轮结束")
                else:
                    self.state = "error" if what == "fail" else "ready"
                    if what == "fail":
                        self.connected = False
                    self.msg.config(
                        text="本轮未完成" if what == "fail" else "已停止，保留原索引", fg=WARN
                    )
                    self.info.config(text=v or "可重新点击立即同步。", fg=WARN)
                    self.pct.config(text="")
                if self.closing:
                    self.state = "stopped"
                    self.log()
                    self.root.destroy()
                    return
                self.files.refresh(True)
                self.action.config(text="立即同步", state="normal")
                self.manual_button.config(state="normal")
                self.update_access()
                if self.editor:
                    if what == "finish":
                        self.editor.reload()
                    self.editor.set_busy(not self.connected)
                self.schedule()
                self.log()
                self.root.update_idletasks()
                if self.root.winfo_reqheight() > self.root.winfo_height():
                    self.root.geometry(
                        str(self.root.winfo_width()) + "x" + str(self.root.winfo_reqheight())
                    )
        if not self.closing:
            if not self.preview and not self.busy and time.monotonic() >= self.next_probe:
                self.refresh_external()
            if self.next and time.monotonic() >= self.next:
                self.begin()
            if time.monotonic() - self.last_live > 25:
                self.log()
        self.root.after(200, self.tick)

    def add_ids(self):
        if self.busy or self.closing:
            return
        w = tk.Toplevel(self.root)
        w.title("补录全局资产")
        w.configure(bg=WHITE)
        w.transient(self.root)
        w.grab_set()
        self.next = None

        def dismiss():
            w.destroy()
            self.schedule()

        w.protocol("WM_DELETE_WINDOW", dismiss)
        block = tk.Frame(w, bg=WHITE, padx=22, pady=20)
        block.pack(fill="both", expand=True)
        label(block, "补录全局资产", 14, FG, True).pack(fill="x")
        label(
            block,
            "每行粘贴一个文件的资产 ID，或选择在全局资产列表保存的 HTML。只在本机提取文件编号，网页不会上传。",
            10,
            DIM,
            wraplength=int(422 * self.scale),
        ).pack(fill="x", pady=(7, 14))
        area = tk.Text(
            block, font=("Consolas", 11), width=47, height=7, relief="flat", bg=BG, fg=FG, padx=9, pady=9
        )
        area.pack(fill="both", expand=True)
        msg = label(
            block, "最多 500 个。不要输入密钥或验证码。", 9, DIM, wraplength=int(425 * self.scale)
        )
        msg.pack(fill="x", pady=10)
        row = tk.Frame(block, bg=WHITE)
        row.pack(fill="x")

        def from_page():
            pages = filedialog.askopenfilenames(
                parent=w,
                title="选择本人保存的全局资产列表页面，可多选",
                filetypes=[("已保存的网页", "*.html *.htm")],
            )
            if not pages:
                return
            try:
                keys = []
                total = 0
                for file in pages:
                    p = Path(file)
                    total += p.stat().st_size
                    if p.is_symlink() or p.suffix.lower() not in (".htm", ".html") or total > 32_000_000:
                        raise ValueError()
                    keys.extend(extract_ids(p.read_text(encoding="utf8", errors="ignore"), True))
                keys = list(dict.fromkeys(keys))
                if len(keys) > 500:
                    raise ValueError()
            except Exception:
                msg.config(
                    text="页面不可读或超出限制。可分批选择，每批至多 32 MB 和 500 个文件编号。", fg=WARN
                )
                return
            if not keys:
                msg.config(
                    text="页面里未找到资产文件编号。可将需要的素材引用到项目，稍后再同步。", fg=WARN
                )
                return
            area.delete("1.0", "end")
            area.insert("1.0", "\n".join(keys))
            msg.config(text=f"找到 {len(keys)} 个文件编号，确认后只查询这些编号。", fg=GREEN)

        def submit():
            try:
                keys = extract_ids(area.get("1.0", "end").strip())
            except ValueError:
                keys = []
            if not keys:
                msg.config(text="请仅填写全局文件的数字 ID，每次最多 500 个。", fg=WARN)
                return
            w.destroy()
            self.begin(keys)

        button(row, "从已保存的网页提取", from_page).pack(side="left")
        button(row, "核对并同步", submit, "primary").pack(side="right")


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    win = tk.Tk()
    win.withdraw()
    lock = None
    try:
        lock = Lock()
        if not lock.ok:
            open_view()
            return
        win.controller = SyncWindow(win)
        if "--resume" in sys.argv[1:]:
            win.deiconify()
            win.iconify()
        else:
            win.deiconify()
        win.mainloop()
    except Exception as e:
        messagebox.showerror(
            "创作资产库",
            "同步组件无法启动（"
            + type(e).__name__
            + "）。请检查安装目录和数据目录。原有 HTML 可以单独打开。",
        )
    finally:
        if lock:
            lock.close()


def diagnostic():
    # Open neither the browser nor the network during a launcher check.
    from storage import BASE, CLI, FF, TEMPLATE

    if not all(f.is_file() for f in (TEMPLATE, DB, LIB, CLI, FF)) or not BASE.is_dir():
        raise RuntimeError("MISSING_FILES")
    with Catalog() as db:
        if db.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("BAD_DB")
        s = db.read()
    root = tk.Tk()
    root.withdraw()
    ui = SyncWindow(root, True)
    ui.schedule()
    root.update_idletasks()
    print("OK: cached items =", s["count"], "interval seconds =", RATES[ui.interval.get()])
    ui.exit()


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        diagnostic()
    else:
        main()
