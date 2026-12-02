#!/usr/bin/env python3
"""FileSorter: sort by type & date, unsort, or re-sort by calendar period.  Run: python FileSorter.py"""
import calendar
import json
import shutil
import struct
import threading
import tkinter as tk
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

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
JUNK = {".ds_store", "thumbs.db", "desktop.ini"}
DATE_MODES = ["Modified", "Created", "Photo taken (EXIF)"]
TYPE_CHOICES = ["Images"] + [t for t in TYPES if t != "Images"] + ["Others", "All types"]


# ---------- core logic ----------
def get_type(p: Path) -> str:
    return EXT_TO_TYPE.get(p.suffix.lower(), "Others")


def _parse_tiff(t):
    e = {b"II": "<", b"MM": ">"}.get(t[:2])
    if not e:
        return None

    def ifd(off):
        n = struct.unpack(e + "H", t[off:off + 2])[0]
        out = {}
        for i in range(n):
            ent = t[off + 2 + i * 12: off + 14 + i * 12]
            tag, _, cnt, val = struct.unpack(e + "HHII", ent)
            out[tag] = (cnt, val, ent[8:12])
        return out

    def text(en):
        cnt, val, raw = en
        b = raw[:cnt] if cnt <= 4 else t[val:val + cnt]
        return b.split(b"\x00")[0].decode("ascii", "ignore").strip()

    d0 = ifd(struct.unpack(e + "I", t[4:8])[0])
    s = None
    if 0x8769 in d0:
        sub = ifd(d0[0x8769][1])
        s = next((text(sub[k]) for k in (0x9003, 0x9004) if k in sub), None)
    if not s and 0x0132 in d0:
        s = text(d0[0x0132])
    return datetime.strptime(s, "%Y:%m:%d %H:%M:%S") if s else None


def exif_date(p: Path):
    """Date a JPEG photo was taken (EXIF); None if unavailable."""
    try:
        with open(p, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return None
            while True:
                if f.read(1) != b"\xff":
                    return None
                mk = f.read(1)
                while mk == b"\xff":
                    mk = f.read(1)
                if not mk or mk[0] in (0xDA, 0xD9):
                    return None
                if 0xD0 <= mk[0] <= 0xD7 or mk[0] == 0x01:
                    continue
                size = int.from_bytes(f.read(2), "big")
                if size < 2:
                    return None
                if mk[0] == 0xE1:
                    data = f.read(size - 2)
                    if data.startswith(b"Exif\x00\x00"):
                        return _parse_tiff(data[6:])
                else:
                    f.seek(size - 2, 1)
    except (OSError, ValueError, IndexError, struct.error):
        return None


_cache = {}


def get_date(p: Path, mode: str) -> datetime:
    st = p.stat()
    key = (str(p), mode, st.st_mtime_ns)
    if key in _cache:
        return _cache[key]
    dt = None
    if mode.startswith("Photo") and p.suffix.lower() in (".jpg", ".jpeg", ".jpe"):
        dt = exif_date(p)
    if dt is None:
        ts = (getattr(st, "st_birthtime", None) or st.st_ctime) if mode == "Created" else st.st_mtime
        dt = datetime.fromtimestamp(ts)
    _cache[key] = dt
    return dt


def target_dir_for(dest, ftype, dt, layout):
    y, m = f"{dt:%Y}", f"{dt:%Y-%m}"
    return dest / y / m / ftype if layout == "Date / Type" else dest / ftype / y / m


def unique_path(target: Path, taken: set) -> Path:
    cand, i = target, 1
    while cand.exists() or cand in taken:
        cand = target.with_name(f"{target.stem}_{i}{target.suffix}")
        i += 1
    return cand


def iter_files(src, dest, recursive, hidden):
    for f in (src.rglob("*") if recursive else src.glob("*")):
        if not f.is_file() or f.is_symlink() or f.name == LOG_NAME:
            continue
        if not hidden and any(x.startswith(".") for x in f.relative_to(src).parts):
            continue
        if dest != src and dest in f.parents:
            continue
        yield f


def build_plan(src, dest, layout, date_mode, recursive, hidden, date_from=None, date_to=None,
               only_type=None, flat_name=None, taken=None, skip=None):
    plan, taken = [], taken if taken is not None else set()
    for f in iter_files(src, dest, recursive, hidden):
        if skip and f in skip:
            continue
        ftype, dt = get_type(f), get_date(f, date_mode)
        if only_type and ftype != only_type:
            continue
        if (date_from and dt.date() < date_from) or (date_to and dt.date() > date_to):
            continue
        tdir = dest / flat_name if flat_name else target_dir_for(dest, ftype, dt, layout)
        if f.parent == tdir:
            continue
        target = unique_path(tdir / f.name, taken)
        taken.add(target)
        plan.append((f, target, ftype, dt))
    return plan


def build_flatten_plan(src, dest, date_mode, hidden):
    plan, taken = [], set()
    for f in iter_files(src, dest, True, hidden):
        if f.parent == dest:
            continue
        target = unique_path(dest / f.name, taken)
        taken.add(target)
        plan.append((f, target, get_type(f), get_date(f, date_mode)))
    return plan


def remove_empty_dirs(root: Path) -> int:
    removed = 0
    dirs = [d for d in root.rglob("*") if d.is_dir() and not d.is_symlink()]
    for d in sorted(dirs, key=lambda x: len(x.parts), reverse=True):
        try:
            entries = list(d.iterdir())
            if all(e.is_file() and e.name.lower() in JUNK for e in entries):
                for e in entries:
                    e.unlink()
                d.rmdir()
                removed += 1
        except OSError:
            pass
    return removed


def clean_name(name):
    return "".join(c for c in name if c not in '\\/:*?"<>|').strip()


# ---------- calendar widget ----------
class CalendarView(ttk.Frame):
    """Month grid showing how many files each day has; click two days to pick a range."""

    def __init__(self, parent, on_change):
        super().__init__(parent)
        self.on_change, self.counts = on_change, {}
        self.start = self.end = None
        t = date.today()
        self.year, self.month = t.year, t.month
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for txt, dy, dm in (("«", -1, 0), ("‹", 0, -1)):
            ttk.Button(bar, text=txt, width=3, command=lambda a=dy, b=dm: self.nav(a, b)).pack(side="left")
        self.title = ttk.Label(bar, anchor="center", font=("TkDefaultFont", 11, "bold"))
        self.title.pack(side="left", fill="x", expand=True)
        for txt, dy, dm in (("›", 0, 1), ("»", 1, 0)):
            ttk.Button(bar, text=txt, width=3, command=lambda a=dy, b=dm: self.nav(a, b)).pack(side="left")
        grid = tk.Frame(self)
        grid.pack(pady=4)
        for c, n in enumerate(calendar.day_abbr):
            tk.Label(grid, text=n, width=6, fg="#555").grid(row=0, column=c)
        self.cells = []
        for r in range(6):
            for c in range(7):
                lb = tk.Label(grid, width=6, height=2, relief="flat", bd=1)
                lb.grid(row=r + 1, column=c, padx=1, pady=1)
                lb.bind("<Button-1>", lambda e, w=lb: self.click(w))
                self.cells.append([lb, None])
        self.render()

    def nav(self, dy, dm):
        m = self.month + dm
        self.year += dy + (m - 1) // 12
        self.month = (m - 1) % 12 + 1
        self.render()

    def set_counts(self, counts):
        self.counts = counts
        if counts:
            last = max(counts)
            self.year, self.month = last.year, last.month
        self.render()

    def select(self, d1, d2=None):
        self.start, self.end = d1, d2
        if d1:
            self.year, self.month = d1.year, d1.month
        self.render()
        self.on_change(self.start, self.end)

    def select_month(self):
        last = calendar.monthrange(self.year, self.month)[1]
        self.select(date(self.year, self.month, 1), date(self.year, self.month, last))

    def click(self, w):
        d = next(x[1] for x in self.cells if x[0] is w)
        if not d:
            return
        if self.start is None or self.end is not None:
            self.select(d)
        else:
            self.select(*sorted((self.start, d)))

    def render(self):
        total = sum(n for d, n in self.counts.items() if (d.year, d.month) == (self.year, self.month))
        self.title.config(text=f"{calendar.month_name[self.month]} {self.year}  ({total} files)")
        days = [d for wk in calendar.Calendar(0).monthdayscalendar(self.year, self.month) for d in wk]
        days += [0] * (42 - len(days))
        for cell, dn in zip(self.cells, days):
            lb = cell[0]
            if not dn:
                cell[1] = None
                lb.config(text="", bg="#ececec")
                continue
            d = date(self.year, self.month, dn)
            cell[1], n = d, self.counts.get(d, 0)
            bg, fg = ("#f6f6f6", "#999") if not n else (("#e4f2e1" if n <= 2 else "#bfe3b8" if n <= 9 else "#8fcf86"), "#222")
            if self.start and (d == self.start or d == self.end):
                bg, fg = "#1f6feb", "#fff"
            elif self.start and self.end and self.start < d < self.end:
                bg, fg = "#b9d3fb", "#222"
            lb.config(text=f"{dn}\n{n or ' '}", bg=bg, fg=fg)


# ---------- period dialog ----------
class PeriodDialog(tk.Toplevel):
    def __init__(self, app, src):
        super().__init__(app)
        self.app, self.src, self.entries = app, src, []
        self.periods = [dict(p) for p in app.periods]
        self.title("Choose periods on the calendar")
        self.geometry("980x620")
        self.transient(app)
        self.type_var = tk.StringVar(value=app.period_type.get())
        self.mode_var = tk.StringVar(value=app.date_mode.get())
        self.d_from, self.d_to = tk.StringVar(), tk.StringVar()
        self.name, self._auto = tk.StringVar(), ""
        pad = {"padx": 6, "pady": 4}

        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Label(top, text="File type:").pack(side="left")
        cb = ttk.Combobox(top, textvariable=self.type_var, values=TYPE_CHOICES, state="readonly", width=14)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self.refilter())
        ttk.Label(top, text="Dates by:").pack(side="left", padx=(12, 0))
        cb2 = ttk.Combobox(top, textvariable=self.mode_var, values=DATE_MODES, state="readonly", width=18)
        cb2.pack(side="left", padx=6)
        cb2.bind("<<ComboboxSelected>>", lambda e: self.scan())
        self.info = ttk.Label(top, text="")
        self.info.pack(side="left", padx=12)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=8)
        left = ttk.Frame(body)
        left.pack(side="left", fill="y")
        self.cal = CalendarView(left, self.on_pick)
        self.cal.pack()
        ttk.Label(left, text="Green = has files (darker = more). Click a start day, then an end day.",
                  foreground="#666").pack(anchor="w", pady=2)
        row = ttk.Frame(left)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="From").pack(side="left")
        ttk.Entry(row, textvariable=self.d_from, width=11).pack(side="left", padx=4)
        ttk.Label(row, text="To").pack(side="left")
        ttk.Entry(row, textvariable=self.d_to, width=11).pack(side="left", padx=4)
        ttk.Button(row, text="Whole month", command=self.cal.select_month).pack(side="left", padx=4)
        self.sel_info = ttk.Label(left, text="No dates selected")
        self.sel_info.pack(anchor="w")
        row2 = ttk.Frame(left)
        row2.pack(fill="x", pady=6)
        ttk.Label(row2, text="Folder name:").pack(side="left")
        ttk.Entry(row2, textvariable=self.name, width=26).pack(side="left", padx=4)
        ttk.Button(row2, text="Add period", command=self.add).pack(side="left", padx=4)

        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True, padx=(14, 0))
        ttk.Label(right, text="Periods (each becomes its own folder):").pack(anchor="w")
        self.tree = ttk.Treeview(right, columns=("name", "from", "to", "n"), show="headings", height=14)
        for c, t, w in (("name", "Folder name", 200), ("from", "From", 90), ("to", "To", 90), ("n", "Files", 50)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w)
        self.tree.pack(fill="both", expand=True, pady=4)
        self.tree.bind("<Double-1>", lambda e: self.rename())
        rb = ttk.Frame(right)
        rb.pack(fill="x")
        ttk.Button(rb, text="Rename…", command=self.rename).pack(side="left", padx=2)
        ttk.Button(rb, text="Remove", command=self.remove).pack(side="left", padx=2)
        ttk.Label(right, text="Overlapping periods: the earlier one wins.\nFiles outside every period stay where they are.",
                  foreground="#666").pack(anchor="w", pady=6)

        bot = ttk.Frame(self)
        bot.pack(fill="x", padx=8, pady=8)
        ttk.Button(bot, text="Use these periods", command=self.ok).pack(side="right", padx=4)
        ttk.Button(bot, text="Cancel", command=self.destroy).pack(side="right")

        self.scan()
        self.grab_set()

    # --- data ---
    def scan(self):
        self.info.config(text="Scanning…")
        self.update_idletasks()
        mode = self.mode_var.get()
        self.entries = []
        for f in iter_files(self.src, self.src, True, self.app.hidden.get()):
            self.entries.append((get_type(f), get_date(f, mode).date()))
        self.refilter()

    def matching(self):
        t = self.type_var.get()
        return [d for ft, d in self.entries if t == "All types" or ft == t]

    def refilter(self):
        ds = self.matching()
        self.cal.set_counts(Counter(ds))
        self.info.config(text=f"{len(ds)} file(s) found")
        self.fill()

    def count(self, d1, d2):
        return sum(1 for d in self.matching() if d1 <= d <= d2)

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        for p in self.periods:
            self.tree.insert("", "end", values=(p["name"], p["from"], p["to"], self.count(p["from"], p["to"])))

    # --- actions ---
    def auto_name(self, d1, d2):
        t = self.type_var.get()
        return f"{t} {d1}" if d1 == d2 else f"{t} {d1} to {d2}"

    def on_pick(self, d1, d2):
        self.d_from.set(str(d1) if d1 else "")
        self.d_to.set(str(d2 or d1 or ""))
        if d1:
            e = d2 or d1
            self.sel_info.config(text=f"{self.count(d1, e)} file(s) in {d1} → {e}")
            new = self.auto_name(d1, e)
            if self.name.get() in ("", self._auto):
                self.name.set(new)
            self._auto = new

    def add(self):
        try:
            d1 = datetime.strptime(self.d_from.get().strip(), "%Y-%m-%d").date()
            d2 = datetime.strptime(self.d_to.get().strip() or self.d_from.get().strip(), "%Y-%m-%d").date()
        except ValueError:
            messagebox.showwarning("FileSorter", "Click days on the calendar, or type dates like 2026-03-31.", parent=self)
            return
        d1, d2 = min(d1, d2), max(d1, d2)
        name = clean_name(self.name.get()) or clean_name(self.auto_name(d1, d2))
        self.periods.append({"name": name, "from": d1, "to": d2})
        self.fill()

    def selected(self):
        sel = self.tree.selection()
        return self.tree.index(sel[0]) if sel else None

    def rename(self):
        i = self.selected()
        if i is None:
            return
        new = simpledialog.askstring("Rename folder", "Folder name:", initialvalue=self.periods[i]["name"], parent=self)
        if new and clean_name(new):
            self.periods[i]["name"] = clean_name(new)
            self.fill()

    def remove(self):
        i = self.selected()
        if i is not None:
            del self.periods[i]
            self.fill()

    def ok(self):
        self.app.periods = self.periods
        self.app.period_type.set(self.type_var.get())
        self.app.date_mode.set(self.mode_var.get())
        self.app.update_summary()
        self.destroy()


# ---------- main app ----------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("FileSorter: organize by type & date")
        self.geometry("980x720")
        self.minsize(820, 520)
        self.plan, self.busy, self.periods = [], False, []
        self.src, self.dest = tk.StringVar(), tk.StringVar()
        self.layout = tk.StringVar(value="Type / Date")
        self.date_mode = tk.StringVar(value="Modified")
        self.copy, self.recursive = tk.BooleanVar(), tk.BooleanVar()
        self.hidden, self.remove_empty = tk.BooleanVar(), tk.BooleanVar()
        self.mode = tk.StringVar(value="sort")
        self.period_type = tk.StringVar(value="Images")
        self._build()

    def _build(self):
        pad = {"padx": 8, "pady": 4}
        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=(10, 0))
        top.columnconfigure(1, weight=1)
        for r, (lbl, var) in enumerate((("Folder to organize:", self.src), ("Save to (optional):", self.dest))):
            ttk.Label(top, text=lbl).grid(row=r, column=0, sticky="w", **pad)
            ttk.Entry(top, textvariable=var).grid(row=r, column=1, sticky="ew", **pad)
            ttk.Button(top, text="Browse…", command=lambda v=var: self._pick(v)).grid(row=r, column=2, **pad)

        opts = ttk.LabelFrame(self, text="Options")
        opts.pack(fill="x", padx=10, pady=8)
        ttk.Label(opts, text="Folder order:").grid(row=0, column=0, **pad)
        ttk.Combobox(opts, textvariable=self.layout, state="readonly", width=12,
                     values=["Type / Date", "Date / Type"]).grid(row=0, column=1, **pad)
        ttk.Label(opts, text="Dates by:").grid(row=0, column=2, **pad)
        ttk.Combobox(opts, textvariable=self.date_mode, state="readonly", width=18,
                     values=DATE_MODES).grid(row=0, column=3, **pad)
        ttk.Checkbutton(opts, text="Copy (keep originals)", variable=self.copy).grid(row=0, column=4, **pad)
        ttk.Checkbutton(opts, text="Include subfolders", variable=self.recursive).grid(row=0, column=5, **pad)
        ttk.Checkbutton(opts, text="Hidden files", variable=self.hidden).grid(row=0, column=6, **pad)
        ttk.Checkbutton(opts, text="Remove empty folders afterwards (move mode)",
                        variable=self.remove_empty).grid(row=1, column=0, columnspan=5, sticky="w", **pad)

        mode = ttk.LabelFrame(self, text="What to do")
        mode.pack(fill="x", padx=10, pady=(0, 8))
        reset = lambda: self.btn_run.config(state="disabled")
        ttk.Radiobutton(mode, text="Sort everything by type & date", variable=self.mode, value="sort",
                        command=reset).grid(row=0, column=0, columnspan=3, sticky="w", **pad)
        ttk.Radiobutton(mode, text="Unsort: move every file from the subfolders back into the main folder "
                        "(then remove the emptied folders)", variable=self.mode, value="unsort",
                        command=reset).grid(row=1, column=0, columnspan=3, sticky="w", **pad)
        ttk.Radiobutton(mode, text="Re-sort by period (pick dates on a calendar, name each folder)",
                        variable=self.mode, value="period", command=reset).grid(row=2, column=0, sticky="w", **pad)
        ttk.Button(mode, text="Choose periods on calendar…", command=self.open_calendar).grid(row=2, column=1, **pad)
        self.summary = ttk.Label(mode, text="No periods chosen yet", foreground="#666")
        self.summary.grid(row=2, column=2, sticky="w", **pad)
        ttk.Label(mode, text="Tip: for an already sorted folder, run Unsort first, then Re-sort by period.",
                  foreground="#666").grid(row=3, column=0, columnspan=3, sticky="w", **pad)

        btns = ttk.Frame(self)
        btns.pack(fill="x", padx=10)
        self.btn_preview = ttk.Button(btns, text="1. Preview", command=self.preview)
        self.btn_preview.pack(side="left", padx=4)
        self.btn_run = ttk.Button(btns, text="2. Organize", command=self.run, state="disabled")
        self.btn_run.pack(side="left", padx=4)
        ttk.Button(btns, text="Undo a previous run…", command=self.undo).pack(side="right", padx=4)
        ttk.Button(btns, text="Remove empty folders…", command=self.clean_empty).pack(side="right", padx=4)

        bottom = ttk.Frame(self)
        bottom.pack(side="bottom", fill="x", padx=10, pady=(0, 8))
        self.progress = ttk.Progressbar(bottom, mode="determinate")
        self.progress.pack(fill="x")
        self.status = ttk.Label(bottom, text="Choose a folder, then click Preview.")
        self.status.pack(anchor="w", pady=(4, 0))

        cols = ("file", "type", "date", "to")
        self.tree = ttk.Treeview(self, columns=cols, show="headings")
        for c, t, w in zip(cols, ("File", "Type", "Date", "Will go to"), (260, 100, 90, 400)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=8)
        sb.pack(side="left", fill="y", pady=8, padx=(0, 10))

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
        return src, (Path(d).expanduser().resolve() if d else src)

    def update_summary(self):
        n = len(self.periods)
        self.summary.config(text=f"{n} period(s): " + ", ".join(p["name"] for p in self.periods[:3])
                            + ("…" if n > 3 else "") if n else "No periods chosen yet")
        self.btn_run.config(state="disabled")

    def open_calendar(self):
        src, _ = self._paths()
        if src:
            self.mode.set("period")
            PeriodDialog(self, src)

    # ----- actions -----
    def preview(self):
        src, dest = self._paths()
        if not src:
            return
        dm, mode, hid = self.date_mode.get(), self.mode.get(), self.hidden.get()
        try:
            if mode == "unsort":
                plan = build_flatten_plan(src, dest, dm, hid)
            elif mode == "period":
                if not self.periods:
                    messagebox.showwarning("FileSorter", "Click 'Choose periods on calendar…' first.")
                    return
                plan, seen, taken = [], set(), set()
                t = self.period_type.get()
                for p in self.periods:
                    plan += build_plan(src, dest, self.layout.get(), dm, True, hid, date_from=p["from"],
                                       date_to=p["to"], only_type=None if t == "All types" else t,
                                       flat_name=p["name"], taken=taken, skip=seen)
                    seen.update(x[0] for x in plan)
            else:
                plan = build_plan(src, dest, self.layout.get(), dm, self.recursive.get(), hid)
        except OSError as e:
            messagebox.showerror("FileSorter", str(e))
            return
        self.plan = plan
        self.tree.delete(*self.tree.get_children())
        for f, t, ftype, dt in plan:
            rel = str(t.parent.relative_to(dest))
            self.tree.insert("", "end", values=(f.name, ftype, f"{dt:%Y-%m-%d}", "(main folder)" if rel == "." else rel))
        n = len(plan)
        self.status.config(text=f"{n} file(s) will be {'copied' if self.copy.get() else 'moved'}. "
                           "Click Organize to apply." if n else "Nothing to do.")
        self.btn_run.config(state="normal" if n else "disabled")
        self.progress["value"] = 0

    def run(self):
        if self.busy or not self.plan:
            return
        src, dest = self._paths()
        if not src:
            return
        copy = self.copy.get()
        clean = (self.remove_empty.get() or self.mode.get() == "unsort") and not copy
        msg = f"{'Copy' if copy else 'Move'} {len(self.plan)} file(s)?\nYou can undo the file moves afterwards."
        if clean:
            msg += "\nEmpty folders in the source will be deleted afterwards."
        if not messagebox.askyesno("Confirm", msg):
            return
        self.busy = True
        self.btn_run.config(state="disabled")
        self.btn_preview.config(state="disabled")
        self.progress.config(maximum=len(self.plan), value=0)
        threading.Thread(target=self._worker, args=(src, dest, copy, clean), daemon=True).start()

    def _worker(self, src, dest, copy, clean):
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
        removed = remove_empty_dirs(src) if clean else 0
        self.after(0, self._finish, len(log), errors, dest, removed)

    def _tick(self, i):
        self.progress["value"] = i
        self.status.config(text=f"Working… {i}/{len(self.plan)}")

    def _finish(self, done, errors, dest, removed=0):
        self.busy = False
        self.btn_preview.config(state="normal")
        self.plan = []
        self.tree.delete(*self.tree.get_children())
        msg = f"Done: {done} file(s) organized."
        if errors:
            msg += f" {errors} skipped due to errors."
        if removed:
            msg += f" {removed} empty folder(s) removed."
        self.status.config(text=msg + f" Undo log: {dest / LOG_NAME}")
        messagebox.showinfo("FileSorter", msg)

    def clean_empty(self):
        src, _ = self._paths()
        if not src or not messagebox.askyesno(
                "Remove empty folders", f"Delete every empty folder inside:\n{src}\n\nThis cannot be undone."):
            return
        n = remove_empty_dirs(src)
        self.status.config(text=f"{n} empty folder(s) removed.")
        messagebox.showinfo("FileSorter", f"{n} empty folder(s) removed.")

    def undo(self):
        path = filedialog.askopenfilename(title="Select organize_log.json", initialdir=self.src.get().strip() or None,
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
        for par in {Path(e["to"]).parent for e in entries}:  # tidy folders left empty
            for _ in range(3):
                try:
                    par.rmdir()
                except OSError:
                    break
                par = par.parent
        self.status.config(text=f"Undone: {restored} file(s) restored.")
        messagebox.showinfo("FileSorter", f"Undone: {restored} file(s).")


if __name__ == "__main__":
    App().mainloop()