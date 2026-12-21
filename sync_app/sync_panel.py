"""Status and controls for original-media transfers. Runs only inside the existing desktop window."""

import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import reconcile as rec
import storage as st
from file_bridge import MIRROR, STORE, load

FG = "#183b31"
GREEN = "#176856"
MUTED = "#516760"
WARN = "#945515"
WHITE = "#ffffff"
PANEL = "#e4f1eb"
DESCR = {
    "LOCAL_MISSING": "本地文件缺失，云端原件保留",
    "CLOUD_MISSING": "云端文件缺失，本地原件保留",
    "BOTH_CHANGED": "两端同时修改，保留双方",
    "DUPLICATE": "目的地同名，未覆盖",
    "UNSAFE_PATH": "路径不安全，已跳过",
    "UNSAFE_NAME": "名称在 Windows 上不可用",
    "BAD_PATH": "文件路径过长或无效",
    "CLOUD_TYPE": "不是可同步的媒体文件",
    "LOCAL_CHANGED": "原件传输中有变化，需复核",
    "STILL_WRITING": "文件仍在写入，下一轮复核",
    "CLOUD_REPLACED": "云端原件已换，需复核",
    "FORMAT": "当前不支持该格式",
    "SIZE_LIMIT": "超过大小限制，仅保留本地",
    "VERSION_COLLISION": "该版本已有另一份关联",
    "AMBIGUOUS": "仅找到副本，保留原件关联等待核对",
    "CANCELLED": "用户已停止，成功的操作已保留",
    "NETWORK_ERROR": "连接中断，请先核对结果",
    "EMPTY_FILE": "文件暂时为空，等写入完成再试",
    "ALIAS_CONFLICT": "同内容的原配对已变化，请核实",
    "CLOUD_EMPTY": "云端返回空清单，已暂停写入",
    "PARTIAL": "未能取得完整云端清单，已暂停写入",
    "MEDIA_RESPONSE": "读取媒体失败，请核对文件格式与完整性",
    "CONTENT_CHANGED": "平台回读内容有差异，未登记为成功",
    "RATE_LIMIT": "平台繁忙，暂缓传输",
    "FILE_SYNC_ERROR": "需要检查本轮传输",
    "VERIFY_FAILED": "读回核对失败",
    "FOLDER_DEPTH": "超过可用目录深度",
    "AUTH_INVALID": "Updream 登录已失效",
    "UNVERIFIED": "云端文件暂时无法核实",
    "WRONG_OWNER": "账号与资产库不一致",
    "BAD_BINDINGS": "配对记录异常，暂停同步",
    "NEED_REFRESH": "请先核对个人全局索引",
    "PLAN_CHANGED": "两端已有变化，请重新预览",
    "NO_FFMPEG": "缺少视频检查组件",
    "FOLDER_CLASH": "目标名称已被使用",
    "EXTENSION": "请保留原扩展名",
    "EDIT_BUSY": "已有同步任务，稍后再试",
}
OP = {
    "upload": "上传",
    "download": "下载",
    "bind": "关联",
    "alias": "同图",
    "push-path": "更新官网位置",
    "pull-path": "更新本机位置",
    "relink": "更新关联",
    "push-version": "上传新版本",
    "pull-version": "下载新版本",
}


def message(code):
    if code.startswith("PENDING_"):
        return "上次提交待核对，未重复上传"
    return DESCR.get(code, "需要复核（" + code + "）")


class FilePanel:
    def __init__(self, app, body, state, w):
        self.app = app
        self.owner = state["owner"]
        self.busy = False
        self.locked = False
        self.window = None
        self.preview_cancel = None
        self.lines = []
        self.mode = tk.BooleanVar(app.root, value=False)
        self.lastmark = None
        self.inbox = queue.Queue()
        host = tk.Frame(body, bg=PANEL, padx=10, pady=6)
        host.pack(fill="x", pady=(5, 0))
        row = tk.Frame(host, bg=PANEL)
        row.pack(fill="x")
        self.box = tk.Checkbutton(
            row,
            text="原文件双向同步",
            command=self.switch,
            variable=self.mode,
            bg=PANEL,
            fg=FG,
            activebackground=PANEL,
            selectcolor=WHITE,
            font=("Microsoft YaHei UI", 10, "bold"),
            cursor="hand2",
        )
        self.box.pack(side="left")
        self.detail = tk.Button(
            row,
            text="传输详情",
            command=self.open,
            bg=WHITE,
            fg=GREEN,
            relief="flat",
            font=("Microsoft YaHei UI", 9, "bold"),
            borderwidth=0,
            highlightthickness=0,
            padx=11,
            pady=3,
            cursor="hand2",
        )
        self.detail.pack(side="right")
        self.stat = tk.Label(
            host,
            text="",
            bg=PANEL,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
            justify="left",
            anchor="w",
            wraplength=w - 88,
        )
        self.stat.pack(fill="x", padx=4, pady=(2, 1))
        self.refresh(True)

    def refresh(self, force=False):
        if self.busy:
            return
        try:
            sig = STORE.stat().st_mtime_ns if STORE.exists() else 0
            if sig == self.lastmark and not force:
                return
            c = load(self.owner)
            self.lastmark = sig
            self.mode.set(c["enabled"])
            q = rec.status(c)
            n = max(q["pending"], q["issues"])
            note = f"已配对 {q['linked']} 份　同内容记录 {q['aliases']} 份　仅本地 {q['excluded']} 份"
            if n:
                note += "　待核对 " + str(n) + " 项"
            self.stat.config(text=note, fg=WARN if n else MUTED)
            caption = (
                "同步素材库中的新增文件、改名和移动。删除不联动，冲突不覆盖。"
                if self.mode.get()
                else "当前只刷新索引。开启后，将在同步时向个人资产库上传和下载原文件。"
            )
            self.app.headnote.config(text=caption)
            self.locked = False
            if self.window is not None and self.window.winfo_exists():
                self.populate(c)
        except Exception:
            self.locked = True
            self.stat.config(text="文件配对信息无法读取，已暂停传输。", fg=WARN)
        self.mode_busy(self.app.busy)

    def mode_busy(self, value):
        self.box.config(state="disabled" if value or self.busy or self.locked else "normal")
        if self.window is not None and self.window.winfo_exists():
            self.inspect.config(state="disabled" if value or self.busy or self.locked else "normal")

    def switch(self):
        if self.app.busy or self.busy:
            self.refresh(True)
            return
        value = self.mode.get()
        if value and not messagebox.askokcancel(
            "开启原文件双向同步",
            f"本机素材目录\n{st.BASE}\n\n"
            "启用后，下次启动、定时或点击「立即同步」时，将按目录上传和下载符合条件的原文件，"
            "并跟进两端的改名与移动。包括当前目录中的所有子文件夹。\n\n"
            "如需先检查范围，点「取消」，再打开「传输详情 → 只读预览下次同步」。",
            default=messagebox.CANCEL,
            parent=self.app.root,
        ):
            self.mode.set(False)
            return
        self.busy = True
        self.mode_busy(True)
        self.app.action.config(state="disabled")
        self.stat.config(text="正在核对同步设置…")

        def worker():
            try:
                rec.enable(value)
                self.inbox.put(None)
            except Exception as e:
                self.inbox.put(rec.errcode(e))

        threading.Thread(target=worker, name="updream-sync-option", daemon=False).start()
        self.app.root.after(120, self.finish)

    def finish(self):
        try:
            reason = self.inbox.get_nowait()
        except queue.Empty:
            self.app.root.after(120, self.finish)
            return
        self.busy = False
        self.refresh(True)
        if not self.app.busy:
            self.app.action.config(state="normal")
        if reason:
            self.stat.config(text=message(reason), fg=WARN)

    def open_folder(self, root):
        p = Path(root)
        if p.is_dir() and p.resolve().is_relative_to(st.BASE.resolve()):
            os.startfile(str(p))
        else:
            messagebox.showinfo("原文件", "尚未建立新下载目录。", parent=self.window)

    def open(self):
        if self.window is not None and self.window.winfo_exists():
            self.window.lift()
            self.refresh(True)
            return
        w = tk.Toplevel(self.app.root)
        self.window = w
        w.title("Updream · 原文件双向同步")
        w.configure(bg=WHITE)
        w.geometry(
            str(int(min(w.winfo_screenwidth() * 0.89, 920 * self.app.scale)))
            + "x"
            + str(int(min(w.winfo_screenheight() * 0.82, 600 * self.app.scale)))
        )
        w.protocol("WM_DELETE_WINDOW", self.close)
        area = tk.Frame(w, bg=WHITE, padx=20, pady=16)
        area.pack(fill="both", expand=True)
        tk.Label(
            area, text="原文件传输与核对", bg=WHITE, fg=FG, font=("Microsoft YaHei UI", 15, "bold")
        ).pack(anchor="w")
        self.summary = tk.Label(
            area,
            text="",
            bg=WHITE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=("Microsoft YaHei UI", 9),
            wraplength=int(680 * self.app.scale),
        )
        self.summary.pack(fill="x", pady=(3, 10))
        search = tk.Frame(area, bg=WHITE)
        search.pack(fill="x", pady=(0, 10))
        self.query = tk.StringVar(w, value="")
        self.hit = tk.Label(
            search, text="", bg=WHITE, fg=MUTED, font=("Microsoft YaHei UI", 9), width=12
        )
        self.hit.pack(side="right")
        tk.Button(
            search,
            command=lambda: self.query.set(""),
            text="清空",
            bg=PANEL,
            fg=GREEN,
            relief="flat",
            padx=11,
            pady=2,
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right", padx=(9, 0))
        tk.Label(search, text="搜索文件或目录", bg=WHITE, fg=FG, font=("Microsoft YaHei UI", 9)).pack(
            side="left", padx=(0, 8)
        )
        entry = ttk.Entry(search, textvariable=self.query, font=("Microsoft YaHei UI", 10))
        entry.pack(side="left", fill="x", expand=True, ipady=2)
        w.bind("<Control-f>", lambda event: entry.focus_set())
        body = tk.Frame(area, bg=WHITE)
        body.pack(fill="both", expand=True)
        self.table = ttk.Treeview(
            body, columns=("action", "location", "status"), show="headings", selectmode="browse"
        )
        for key, n, width, flex in [
            ("action", "项目", 115, False),
            ("location", "素材或位置", 366, True),
            ("status", "核对结果", 238, True),
        ]:
            self.table.heading(key, text=n)
            self.table.column(key, width=int(width * self.app.scale), minwidth=65, stretch=flex)
        v = ttk.Scrollbar(body, orient="vertical", command=self.table.yview)
        h = ttk.Scrollbar(body, orient="horizontal", command=self.table.xview)
        self.table.config(yscrollcommand=v.set, xscrollcommand=h.set)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.table.grid(row=0, column=0, sticky="nsew")
        v.grid(row=0, column=1, sticky="ns")
        h.grid(row=1, column=0, sticky="ew")
        self.table.tag_configure("hold", foreground=WARN)
        self.hint = tk.Label(
            area,
            text="单击任意一行可查看完整路径。原件不会自动删除。",
            fg=MUTED,
            bg=WHITE,
            anchor="w",
            justify="left",
            font=("Microsoft YaHei UI", 9),
            wraplength=int(677 * self.app.scale),
        )
        self.hint.pack(fill="x", pady=7)

        def select(_):
            items = self.table.selection()
            if items:
                self.hint.config(text="　".join(str(t) for t in self.table.item(items[0], "values")))

        self.table.bind("<<TreeviewSelect>>", select)
        lower = tk.Frame(area, bg=WHITE)
        lower.pack(fill="x", pady=(1, 0))
        self.inspect = tk.Button(
            lower,
            text="只读预览下次同步",
            command=self.preview,
            bg=GREEN,
            fg=WHITE,
            activebackground=MUTED,
            activeforeground=WHITE,
            relief="flat",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=12,
            pady=6,
        )
        self.inspect.pack(side="right")
        for caption, callback in [
            ("打开本地素材库", lambda: self.open_folder(st.BASE)),
            ("云端下载目录", lambda: self.open_folder(st.BASE / MIRROR)),
            ("查看传输记录", lambda: self.refresh(True)),
        ]:
            tk.Button(
                lower,
                text=caption,
                command=callback,
                relief="flat",
                borderwidth=0,
                bg=PANEL,
                fg=GREEN,
                font=("Microsoft YaHei UI", 9),
                padx=12,
                pady=6,
            ).pack(side="left", padx=(0, 6))
        self.query.trace_add("write", lambda *_: self.filter())
        self.mode_busy(self.app.busy)
        self.refresh(True)

    def close(self):
        if self.preview_cancel:
            self.preview_cancel.set()
        if self.window is not None and self.window.winfo_exists():
            self.window.destroy()
        self.window = None

    def filter(self):
        if self.window is None or not self.window.winfo_exists():
            return
        words = self.query.get().casefold().split()
        self.table.delete(*self.table.get_children())
        hits = 0
        for values, pause in self.lines:
            label = " ".join(values).casefold()
            if not all(w in label for w in words):
                continue
            self.table.insert("", "end", values=values, tags=("hold",) if pause else ())
            hits += 1
        self.hit.config(text=f"{hits} / {len(self.lines)} 项")

    def preview(self):
        if self.app.busy or self.busy or self.locked:
            return
        self.busy = True
        self.mode_busy(True)
        self.app.action.config(state="disabled")
        self.preview_cancel = threading.Event()
        cancel = self.preview_cancel
        self.summary.config(text="正在联网只读核对目录和本地原件。不会执行传输，关闭此窗口可停止预览。")
        self.lines = []
        self.filter()
        box = queue.Queue()

        def worker():
            try:
                box.put((rec.exchange(cancel=cancel), None))
            except st.Cancelled:
                box.put((None, "CANCELLED"))
            except Exception as e:
                box.put((None, rec.errcode(e)))

        def complete():
            try:
                plan, reason = box.get_nowait()
            except queue.Empty:
                self.app.root.after(120, complete)
                return
            self.preview_cancel = None
            self.busy = False
            if self.app.closing:
                return
            self.mode_busy(self.app.busy)
            self.refresh(True)
            if not self.app.busy:
                self.app.action.config(state="normal")
            if self.window is None or not self.window.winfo_exists() or cancel.is_set():
                return
            if reason:
                self.summary.config(text="预览未完成。" + message(reason))
                return
            self.show_plan(plan)

        threading.Thread(target=worker, name="updream-readonly-preview", daemon=True).start()
        self.app.root.after(120, complete)

    def show_plan(self, q):
        self.lines = []

        def add(label, src, dst, pause=False):
            self.lines.append(((label, src or "个人全局库", dst or "按原记录配对"), pause))

        for item in q["conflicts"]:
            add("需核对", item.get("rel"), message(item["reason"]), True)
        for a in q["changes"]:
            op = a["op"]
            target = "/".join(n for n in (a.get("dest"), a.get("name")) if n)
            if op == "pull-version":
                target = "保留 " + a["preserve"]
            if op == "download":
                target = "官网文件 → 本地"
            add(
                OP.get(op, "核对"),
                a.get("rel") or a.get("source"),
                a.get("to") or a.get("paired") or target,
            )
            for other in a.get("also", []):
                add("本地副本", other, "保留原件，避免重复上传")
        for item in q["duplicates"]:
            add("本地副本", item["path"], "已配对 " + item["paired"])
        for path in q["skipped"]:
            add("仅本地", path, "超过上传大小限制", True)
        self.summary.config(
            text=f"只读预览　待执行 {q['pending']} 项　需核对 {q['issues']} 项　仅本地 {q['excluded']} 项"
            + "\n本次预览没有写入。自动同步设置保持原样，请返回同步中心切换模式或执行「立即同步」。"
        )
        self.hint.config(text="单击一行查看完整路径。点「查看传输记录」返回上次实际结果。")
        self.query.set("")
        self.filter()

    def populate(self, c):
        q = rec.status(c)
        origin = q["origins"]
        self.summary.config(
            text=("已开启" if q["enabled"] else "已暂停")
            + "　·　上次运行 "
            + (q["last"].get("at") or "尚未同步").replace("T", " ")
            + "\n已上传 "
            + str(origin.get("uploaded", 0))
            + "　已下载 "
            + str(origin.get("downloaded", 0))
            + "　直接配对 "
            + str(origin.get("matched", 0))
            + "　磁盘副本 "
            + str(q["duplicate_paths"])
            + "　仅本地 "
            + str(q["excluded"])
            + "\n同步范围为 "
            + str(st.BASE)
            + " 与 Updream 个人全局资产。单端删除不会影响另一端。"
        )
        self.lines = []
        self.hint.config(text="单击任意一行可查看完整路径。原件不会自动删除。")

        def row(what, rel, why, pause=False):
            self.lines.append(((what, rel or "全局资产", why), pause))

        for entry in c["tasks"].values():
            row("待复核", entry.get("rel") or entry.get("path"), "未重复提交", True)
        for x in c.get("issues", []):
            if not x["reason"].startswith("PENDING_"):
                row("需处理", x.get("rel"), message(x["reason"]), True)
        for r in c.get("skipLimit", []):
            row("仅本地", r, "超过上传大小限制", True)
        for x in c.get("recent", [])[:30]:
            row(OP.get(x["op"], "核对"), x.get("rel"), x.get("folder") or "已核对")
        for x in sorted(
            c["links"].values(), key=lambda e: e["file"]["folder"] + "/" + e["file"]["name"]
        ):
            row(
                {"downloaded": "已下载", "uploaded": "已上传", "matched": "已有配对"}.get(
                    x["origin"], "已配对"
                ),
                x["rel"],
                x["file"]["folder"] + "/" + x["file"]["name"],
            )
            for other in x.get("also", []):
                row("本地同内容", other, "保留原路径，未重复上传")
        for x in c["aliases"].values():
            row("云端同内容", x["file"]["folder"] + "/" + x["file"]["name"], "保留原记录")
        self.filter()
