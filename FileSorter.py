#!/usr/bin/env python3
"""
FileSorter: desktop app that organizes files into Type/Date folders.
Run:  python FileSorter.py
"""
import json
import shutil
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

TYPES = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".heic", ".tiff", ".ico"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm", ".m4v"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".md", ".epub"},
    "Spreadsheets": {".xls", ".xlsx", ".csv", ".ods", ".tsv"},
    "Presentations": {".ppt", ".pptx", ".odp", ".key"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".java", ".c", ".cpp", ".cs", ".go",
             ".rs", ".php", ".json", ".xml", ".sql", ".sh", ".ipynb", ".yml", ".yaml"},
    "Installers": {".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".apk"},
    "Fonts": {".ttf", ".otf", ".woff", ".woff2"},
}
EXT_TO_TYPE = {e: t for t, exts in TYPES.items() for e in exts}
LOG_NAME = "organize_log.json"


# ---------- core logic ----------
def get_type(p: Path) -> str:
    return EXT_TO_TYPE.get(p.suffix.lower(), "Others")


def get_date(p: Path, mode: str) -> datetime:
    st = p.stat()
    if mode == "Created":
        ts = getattr(st, "st_birthtime", None) or st.st_ctime
    else:
        ts = st.st_mtime
    return datetime.fromtimestamp(ts)


def target_dir_for(dest: Path, ftype: str, dt: datetime, layout: str) -> Path:
    y, m = f"{dt:%Y}", f"{dt:%Y-%m}"
    return dest / y / m / ftype if layout == "Date / Type" else dest / ftype / y / m


def unique_path(target: Path, taken: set) -> Path:
    cand, i = target, 1
    while cand.exists() or cand in taken:
        cand = target.with_name(f"{target.stem}_{i}{target.suffix}")
        i += 1
    return cand


def build_plan(src, dest, layout, date_mode, recursive, hidden):
    plan, taken = [], set()
    it = src.rglob("*") if recursive else src.glob("*")
    for f in it:
        if not f.is_file() or f.is_symlink() or f.name == LOG_NAME:
            continue
        if not hidden and any(part.startswith(".") for part in f.relative_to(src).parts):
            continue
        if dest != src:
            try:
                f.relative_to(dest)
                continue
            except ValueError:
                pass
        ftype, dt = get_type(f), get_date(f, date_mode)
        tdir = target_dir_for(dest, ftype, dt, layout)
        if f.parent == tdir:
            continue
        target = unique_path(tdir / f.name, taken)
        taken.add(target)
        plan.append((f, target, ftype, dt))
    return plan


# ---------- GUI ----------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("FileSorter: organize by type & date")
        self.geometry("920x600")
        self.minsize(780, 480)
        self.plan = []
        self.busy = False

        self.src = tk.StringVar()
        self.dest = tk.StringVar()
        self.layout = tk.StringVar(value="Type / Date")
        self.date_mode = tk.StringVar(value="Modified")
        self.copy = tk.BooleanVar(value=False)
        self.recursive = tk.BooleanVar(value=False)
        self.hidden = tk.BooleanVar(value=False)

        self._build()

    def _build(self):
        pad = {"padx": 8, "pady": 4}
        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=(10, 0))
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="Folder to organize:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.src).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(top, text="Browse…", command=lambda: self._pick(self.src)).grid(row=0, column=2, **pad)

        ttk.Label(top, text="Save to (optional):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.dest).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(top, text="Browse…", command=lambda: self._pick(self.dest)).grid(row=1, column=2, **pad)

        opts = ttk.LabelFrame(self, text="Options")
        opts.pack(fill="x", padx=10, pady=8)
        ttk.Label(opts, text="Folder order:").grid(row=0, column=0, **pad)
        ttk.Combobox(opts, textvariable=self.layout, state="readonly", width=14,
                     values=["Type / Date", "Date / Type"]).grid(row=0, column=1, **pad)
        ttk.Label(opts, text="Date used:").grid(row=0, column=2, **pad)
        ttk.Combobox(opts, textvariable=self.date_mode, state="readonly", width=10,
                     values=["Modified", "Created"]).grid(row=0, column=3, **pad)
        ttk.Checkbutton(opts, text="Copy (keep originals)", variable=self.copy).grid(row=0, column=4, **pad)
        ttk.Checkbutton(opts, text="Include subfolders", variable=self.recursive).grid(row=0, column=5, **pad)
        ttk.Checkbutton(opts, text="Hidden files", variable=self.hidden).grid(row=0, column=6, **pad)

        btns = ttk.Frame(self)
        btns.pack(fill="x", padx=10)
        self.btn_preview = ttk.Button(btns, text="1. Preview", command=self.preview)
        self.btn_preview.pack(side="left", padx=4)
        self.btn_run = ttk.Button(btns, text="2. Organize", command=self.run, state="disabled")
        self.btn_run.pack(side="left", padx=4)
        self.btn_undo = ttk.Button(btns, text="Undo a previous run…", command=self.undo)
        self.btn_undo.pack(side="right", padx=4)

        cols = ("file", "type", "date", "to")
        self.tree = ttk.Treeview(self, columns=cols, show="headings")
        for c, t, w in zip(cols, ("File", "Type", "Date", "Will go to"), (260, 100, 90, 400)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=8)
        sb.pack(side="left", fill="y", pady=8, padx=(0, 10))

        bottom = ttk.Frame(self)
        bottom.pack(side="bottom", fill="x", padx=10, pady=(0, 8))
        self.progress = ttk.Progressbar(bottom, mode="determinate")
        self.progress.pack(fill="x")
        self.status = ttk.Label(bottom, text="Choose a folder, then click Preview.")
        self.status.pack(anchor="w", pady=(4, 0))

    # ----- helpers -----
    def _pick(self, var):
        d = filedialog.askdirectory()
        if d:
            var.set(d)
            self.btn_run.config(state="disabled")

    def _paths(self):
        s = self.src.get().strip()
        if not s or not Path(s).expanduser().is_dir():
            messagebox.showwarning("FileSorter", "Please choose a valid folder to organize.")
            return None, None
        src = Path(s).expanduser().resolve()
        d = self.dest.get().strip()
        dest = Path(d).expanduser().resolve() if d else src
        return src, dest

    def _set_status(self, text):
        self.status.config(text=text)

    # ----- actions -----
    def preview(self):
        src, dest = self._paths()
        if not src:
            return
        try:
            self.plan = build_plan(src, dest, self.layout.get(), self.date_mode.get(),
                                   self.recursive.get(), self.hidden.get())
        except OSError as e:
            messagebox.showerror("FileSorter", str(e))
            return
        self.tree.delete(*self.tree.get_children())
        for f, t, ftype, dt in self.plan:
            self.tree.insert("", "end", values=(f.name, ftype, f"{dt:%Y-%m-%d}", str(t.parent.relative_to(dest))))
        n = len(self.plan)
        self._set_status(f"{n} file(s) will be {'copied' if self.copy.get() else 'moved'}. "
                         "Click Organize to apply." if n else "Nothing to organize.")
        self.btn_run.config(state="normal" if n else "disabled")
        self.progress["value"] = 0

    def run(self):
        if self.busy or not self.plan:
            return
        src, dest = self._paths()
        if not src:
            return
        verb = "copy" if self.copy.get() else "move"
        if not messagebox.askyesno("Confirm", f"{verb.capitalize()} {len(self.plan)} file(s)?\n"
                                   "You can undo this afterwards."):
            return
        self.busy = True
        self.btn_run.config(state="disabled")
        self.btn_preview.config(state="disabled")
        self.progress.config(maximum=len(self.plan), value=0)
        threading.Thread(target=self._worker, args=(dest, self.copy.get()), daemon=True).start()

    def _worker(self, dest, copy):
        log, errors = [], 0
        for i, (f, t, _, _) in enumerate(self.plan, 1):
            try:
                t.parent.mkdir(parents=True, exist_ok=True)
                (shutil.copy2 if copy else shutil.move)(str(f), str(t))
                log.append({"from": str(f), "to": str(t), "copied": copy})
            except OSError:
                errors += 1
            self.after(0, self._tick, i)
        if log:
            (dest / LOG_NAME).write_text(json.dumps(log, indent=2))
        self.after(0, self._finish, len(log), errors, dest)

    def _tick(self, i):
        self.progress["value"] = i
        self._set_status(f"Working… {i}/{len(self.plan)}")

    def _finish(self, done, errors, dest):
        self.busy = False
        self.btn_preview.config(state="normal")
        self.plan = []
        self.tree.delete(*self.tree.get_children())
        msg = f"Done: {done} file(s) organized."
        if errors:
            msg += f" {errors} skipped due to errors."
        self._set_status(msg + f" Undo log: {dest / LOG_NAME}")
        messagebox.showinfo("FileSorter", msg)

    def undo(self):
        start = self.src.get().strip() or None
        path = filedialog.askopenfilename(title="Select organize_log.json", initialdir=start,
                                          filetypes=[("Log file", "*.json")])
        if not path:
            return
        try:
            entries = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            messagebox.showerror("FileSorter", "Could not read that log file.")
            return
        restored = 0
        for e in reversed(entries):
            new, old = Path(e["to"]), Path(e["from"])
            if not new.exists():
                continue
            try:
                if e["copied"]:
                    new.unlink()
                else:
                    old.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(new), str(unique_path(old, set())))
                restored += 1
            except OSError:
                pass
        self._set_status(f"Undone: {restored} file(s) restored.")
        messagebox.showinfo("FileSorter", f"Undone: {restored} file(s).")


if __name__ == "__main__":
    App().mainloop()