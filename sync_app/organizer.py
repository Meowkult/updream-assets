"""Keyboard-friendly local editor. Only changes personal Updream asset names and folder assignments."""

import io
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from cloud_api import can_edit, folder_items, revision
from engine import MESSAGES, edit_request, validate_request
from PIL import Image, ImageTk
from storage import Catalog, Fault

GREEN = "#146653"
DARK = "#193d34"
MUTED = "#647971"
BG = "#f1f5f3"
PAPER = "#fff"
WARN = "#99521d"
FONT = "Microsoft YaHei UI"


def label(frame, text="", size=10, fg=DARK, weight="normal", **kw):
    return tk.Label(
        frame,
        text=text,
        anchor="w",
        justify="left",
        bg=frame.cget("bg"),
        fg=fg,
        font=(FONT, size, weight),
        **kw,
    )


def button(frame, text, command, primary=False):
    bg = GREEN if primary else "#e6f0ec"
    return tk.Button(
        frame,
        text=text,
        command=command,
        cursor="hand2",
        font=(FONT, 10, "bold"),
        bg=bg,
        fg=PAPER if primary else DARK,
        activebackground="#a7d0c5",
        activeforeground=DARK,
        relief="flat",
        padx=14,
        pady=8,
        border=0,
        disabledforeground="#91a59d",
    )


class Organizer:
    def __init__(self, root, submit, on_close):
        self.win = w = tk.Toplevel(root)
        self.submit = submit
        self.on_close = on_close
        self.selected = ""
        self.photo = None
        self.state = {}
        self.rows = {}
        self.folders = {}
        self.busy = False
        self.submitting = False
        self.loading = True
        self.closed = False
        self.values = []
        self.keymap = []
        self.last_undo = None
        self.q = tk.StringVar(w)
        self.name = tk.StringVar(w)
        w.title("整理云端资产   ·   Updream 个人空间")
        w.config(bg=BG)
        self.scale = s = max(1, w.winfo_fpixels("1i") / 96)
        width = int(min(960 * s, w.winfo_screenwidth() * 0.95))
        height = int(min(670 * s, w.winfo_screenheight() * 0.91))
        w.geometry(f"{width}x{height}+30+36")
        w.minsize(min(width, int(s * 755)), min(height, int(s * 586)))
        w.columnconfigure(0, weight=5, uniform="panel")
        w.columnconfigure(1, weight=5, uniform="panel")
        w.rowconfigure(1, weight=1)
        top = tk.Frame(w, bg=BG, padx=21, pady=14)
        top.grid(row=0, column=0, columnspan=2, sticky="ew")
        label(top, "整理云端资产", 16, DARK, "bold").pack(side="left")
        self.count = label(top, "", 9, GREEN, "bold")
        self.count.pack(side="right")
        left = tk.Frame(w, bg=PAPER, padx=14, pady=12)
        left.grid(row=1, column=0, sticky="nsew", padx=(18, 5))
        label(left, "搜索文件名、目录或资产 ID · 筛选含子目录", 9, MUTED).pack(fill="x")
        self.search = ttk.Entry(left, textvariable=self.q, font=(FONT, 10))
        self.search.pack(fill="x", pady=(5, 8))
        self.filter = ttk.Combobox(left, state="readonly", font=(FONT, 10))
        self.filter.pack(fill="x", pady=(0, 10))
        self.filter.bind("<<ComboboxSelected>>", lambda _: self.filter_rows())
        treebox = tk.Frame(left, bg=PAPER)
        treebox.pack(fill="both", expand=True)
        style = ttk.Style(w)
        style.configure(
            "Assets.Treeview",
            rowheight=int(32 * s),
            font=(FONT, 9),
            background=PAPER,
            fieldbackground=PAPER,
            borderwidth=0,
            foreground=DARK,
        )
        style.map(
            "Assets.Treeview", background=[("selected", "#d8eee6")], foreground=[("selected", GREEN)]
        )
        self.tree = t = ttk.Treeview(
            treebox,
            columns=("name", "folder"),
            show="headings",
            selectmode="browse",
            style="Assets.Treeview",
        )
        t.heading("name", text="云端文件名", anchor="w")
        t.heading("folder", text="所在文件夹", anchor="w")
        t.column("name", width=int(width * 0.23), minwidth=80)
        t.column("folder", width=int(width * 0.14), minwidth=64)
        scroll = ttk.Scrollbar(treebox, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        t.bind("<<TreeviewSelect>>", self.choose)
        right = tk.Frame(w, bg=PAPER, padx=17, pady=13)
        right.grid(row=1, column=1, sticky="nsew", padx=(5, 18))
        self.original = label(right, "", 11, DARK, "bold", wraplength=int(width * 0.39))
        self.original.pack(fill="x")
        self.meta = label(right, "", 9, MUTED, wraplength=int(width * 0.39))
        self.meta.pack(fill="x", pady=(3, 7))
        self.image = tk.Label(right, bg="#edf3f0", fg=MUTED, font=(FONT, 10))
        form = tk.Frame(right, bg=PAPER)
        form.pack(side="bottom", fill="x", pady=(8, 0))
        self.image.pack(fill="both", expand=True)
        label(form, "云端名称", 9, MUTED).pack(fill="x")
        row = tk.Frame(form, bg=PAPER)
        row.pack(fill="x", pady=(5, 9))
        self.suffix = label(row, "", 10, MUTED, "bold")
        self.suffix.pack(side="right", padx=(5, 0))
        self.entry = ttk.Entry(row, font=(FONT, 10), textvariable=self.name)
        self.entry.pack(side="left", fill="x", expand=True)
        label(form, "云端分类 · 所属文件夹", 9, MUTED).pack(fill="x")
        self.dest = ttk.Combobox(form, state="readonly", font=(FONT, 10))
        self.dest.pack(fill="x", pady=(5, 6))
        self.dest.bind("<<ComboboxSelected>>", lambda _: self.changed())
        self.feedback = label(form, "", 9, GREEN, wraplength=int(width * 0.395), height=2)
        self.feedback.pack(fill="x", pady=(0, 6))
        buttons = tk.Frame(form, bg=PAPER)
        buttons.pack(fill="x")
        self.save = button(buttons, "保存并同步", self.commit, True)
        self.save.pack(side="right")
        self.undo = button(buttons, "撤销上次保存", self.revert)
        self.undo.pack(side="left")
        self.reset = button(buttons, "重置", self.reset_form)
        self.reset.config(padx=6)
        self.reset.pack(side="left", padx=5)
        bottom = tk.Frame(w, bg=BG, padx=20, pady=10)
        bottom.grid(row=2, column=0, columnspan=2, sticky="ew")
        label(
            bottom,
            "保存仅提交选中的云端记录。开启原文件双向同步后，下次同步会跟进已配对的本地文件。画布、收藏与别名保持原样。",
            9,
            MUTED,
            wraplength=width - 60,
        ).pack(fill="x")
        self.q.trace_add("write", lambda *_: self.filter_rows())
        self.name.trace_add("write", lambda *_: self.changed())
        w.bind("<Control-f>", lambda *_: self.search.focus_set())
        w.bind("<Control-s>", lambda *_: self.commit())
        w.protocol("WM_DELETE_WINDOW", self.close)
        self.reload(True)
        self.search.focus_set()

    def reload(self, force=False):
        if self.closed:
            return
        dirty = self.dirty() if self.selected and not force else False
        previous = self.selected
        draft = (self.name.get(), self.dest.get()) if dirty else None
        with Catalog() as db:
            latest = db.read()
        newer = {v["id"]: v for v in latest["global"] if can_edit(v)}
        if dirty and previous in newer and revision(newer[previous]) != revision(self.rows[previous]):
            self.feedback.config(text="云端已变化，草稿已保留。点「重置」可载入新版本。", fg=WARN)
            self.outdated = True
            self.controls()
            return
        self.loading = True
        self.state = latest
        self.rows = newer
        self.folders = {f["id"]: f["path"] for f in folder_items(latest)}
        self.keymap = list(self.folders)
        self.values = [self.folders[k] for k in self.keymap]
        old_filter = self.filter.get()
        self.filter.config(values=["所有文件夹"] + self.values)
        self.filter.current(1 + self.values.index(old_filter) if old_filter in self.values else 0)
        self.dest.config(values=self.values)
        self.loading = False
        self.filter_rows(initial=True)
        if draft and previous == self.selected and draft[1] in self.values:
            self.name.set(draft[0])
            self.dest.current(self.values.index(draft[1]))
            self.changed()

    def dirty(self):
        if not self.selected or self.selected not in self.rows:
            return False
        r = self.rows[self.selected]
        return self.full_name() != r["name"] or self.dest.get() != r["folder"]

    def full_name(self):
        ext = self.suffix.cget("text")
        stem = self.name.get().strip()
        original = self.rows.get(self.selected, {}).get("name", "")
        if ext and stem != original[: -len(ext)] and stem.casefold().endswith(ext.casefold()):
            stem = stem[: -len(ext)]
        return stem + ext

    def discard(self):
        return not self.dirty() or messagebox.askyesno(
            "尚未保存", "放弃当前名称和分类的草稿？", parent=self.win
        )

    def filter_rows(self, initial=False):
        if self.loading or self.closed:
            return
        phrase = self.q.get().casefold().split()
        folder = self.filter.current() - 1
        candidates = []
        for k, x in self.rows.items():
            if (
                folder >= 0
                and x["parent"] != self.keymap[folder]
                and not x["folder"].startswith(self.values[folder] + "/")
            ):
                continue
            hay = " ".join([k, x["name"], x["folder"], *x.get("previous", [])]).casefold()
            if all(v in hay for v in phrase):
                candidates.append(k)
        exact = self.q.get().casefold().strip()

        def score(k):
            x = self.rows[k]
            match = exact in (k, x["name"].casefold(), Path(x["name"]).stem.casefold())
            return (not match, x["folder"], x["name"], k)

        candidates.sort(key=score)
        self.count.config(
            text=f"{len(candidates)} / {len(self.rows)} 个文件    ·    {len(self.values)} 个文件夹"
        )
        self.tree.delete(*self.tree.get_children())
        for k in candidates:
            x = self.rows[k]
            self.tree.insert("", "end", iid=k, values=(x["name"], x["folder"].split("/")[-1]))
        prioritize = bool(
            candidates
            and exact
            and not initial
            and not self.dirty()
            and not score(candidates[0])[0]
            and self.selected in candidates
            and score(self.selected)[0]
        )
        if self.selected in candidates and not prioritize:
            self.tree.selection_set(self.selected)
            self.tree.see(self.selected)
            if initial:
                self.load(self.selected)
        elif not initial and self.dirty():
            self.feedback.config(text="右侧有未保存的草稿。选择其他文件前会提示。", fg=WARN)
        elif candidates:
            self.tree.selection_set(candidates[0])
            self.load(candidates[0])
        else:
            self.load("")

    def choose(self, event=None):
        s = self.tree.selection()
        if not s or self.loading or s[0] == self.selected:
            return
        if self.busy or not self.discard():
            if self.tree.exists(self.selected) and self.selected:
                self.tree.selection_set(self.selected)
            else:
                self.tree.selection_remove(s[0])
            return
        self.load(s[0])

    def load(self, number):
        self.loading = True
        self.selected = number
        self.outdated = False
        x = self.rows.get(number)
        self.image.config(image="", text="暂无预览")
        self.photo = None
        if not x:
            self.original.config(text="没有匹配的文件")
            self.meta.config(text="")
            self.name.set("")
            self.suffix.config(text="")
            self.dest.set("")
        else:
            self.original.config(text=x["name"])
            self.meta.config(text=x["folder"] + "   ·   ID " + number)
            ext = Path(x["name"]).suffix
            self.suffix.config(text=ext)
            self.name.set(x["name"][: -len(ext)] if ext else x["name"])
            if x["parent"] in self.keymap:
                self.dest.current(self.keymap.index(x["parent"]))
            else:
                self.dest.set("")
            try:
                with Catalog() as db:
                    row = db.db.execute("SELECT body FROM previews WHERE id=?", (x["thumb"],)).fetchone()
                if row:
                    with Image.open(io.BytesIO(row[0])) as img:
                        img.thumbnail(
                            (int(self.scale * 350), int(self.scale * 192)), Image.Resampling.LANCZOS
                        )
                        self.photo = ImageTk.PhotoImage(img.copy(), master=self.win)
                        self.image.config(image=self.photo, text="")
            except (OSError, ValueError, tk.TclError):
                pass
        self.loading = False
        self.changed()

    def changed(self):
        if self.loading or self.closed:
            return
        if self.outdated:
            self.feedback.config(text="这份素材在云端发生了变化。请点「重置」后再改。", fg=WARN)
        else:
            self.feedback.config(
                text="保存后会立即更新这份 Updream 全局资产。"
                if self.dirty()
                else "可改名、调整文件夹或同时修改两项。",
                fg=GREEN if self.dirty() else MUTED,
            )
        self.controls()

    def controls(self):
        if self.closed:
            return
        ok = not self.busy and not self.submitting
        enabled = ok and bool(self.selected) and not self.outdated
        self.search.config(state="normal" if ok else "disabled")
        self.filter.config(state="readonly" if ok else "disabled")
        self.entry.config(state="normal" if enabled else "disabled")
        self.dest.config(state="readonly" if enabled else "disabled")
        self.save.config(state="normal" if enabled and self.dirty() else "disabled")
        self.reset.config(state="normal" if ok and (self.dirty() or self.outdated) else "disabled")
        undo = self.state.get("editReceipt") or {}
        valid = (
            enabled
            and not self.dirty()
            and self.selected == undo.get("id")
            and revision(self.rows[self.selected]) == undo.get("revision")
            and self.folders.get(undo.get("oldTarget")) == undo.get("oldPath")
        )
        self.undo.config(state="normal" if valid else "disabled")

    def set_busy(self, flag):
        self.busy = flag
        self.controls()

    def reset_form(self):
        if self.discard():
            self.reload(True)

    def commit(self):
        if self.save.cget("state") == "disabled" or self.busy or self.submitting:
            return
        i = self.dest.current()
        if i < 0:
            return
        data = self.rows[self.selected]
        name = self.full_name()
        self.send(edit_request(self.state, data, self.keymap[i], name))

    def revert(self):
        last = self.state.get("editReceipt") or {}
        if (
            not last
            or self.selected != last["id"]
            or self.undo.cget("state") == "disabled"
            or self.submitting
            or self.busy
        ):
            return
        if messagebox.askyesno(
            "撤销上次保存",
            "恢复为「" + last["oldName"] + "」并放回「" + last["oldPath"] + "」？",
            parent=self.win,
        ):
            self.send(
                edit_request(self.state, self.rows[self.selected], last["oldTarget"], last["oldName"])
            )

    def send(self, payload):
        try:
            validate_request(self.state, payload)
        except Fault as e:
            self.feedback.config(text=MESSAGES.get(e.code, "请核对名称和文件夹。"), fg=WARN)
            return
        self.submitting = True
        self.controls()
        self.feedback.config(text="核对中，请稍候。提交后将读回云端结果。", fg=GREEN)
        self.submit(payload, self.done)

    def done(self, res):
        self.submitting = False
        if self.closed:
            return
        if res["ok"]:
            self.loading = True
            self.filter.current(0)
            self.q.set("")
            self.loading = False
            self.reload(True)
            self.feedback.config(text="已保存并重新核对云端记录。", fg=GREEN)
        else:
            self.feedback.config(
                text=res.get("message") or MESSAGES.get(res.get("code"), "请先核对结果。"), fg=WARN
            )
        self.controls()

    def close(self):
        if self.submitting:
            self.feedback.config(text="正在保存，请等待核对完成。", fg=WARN)
            return
        if not self.discard():
            return
        self.closed = True
        self.on_close()
        self.win.destroy()
