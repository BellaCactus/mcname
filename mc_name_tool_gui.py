import itertools
import json
import os
import queue
import re
import string
import threading
import time
import tkinter as tk
from dataclasses import dataclass, asdict
from tkinter import ttk, filedialog, messagebox, colorchooser

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# optional: pillow for animated gifs + resizing + icon from png
try:
    from PIL import Image, ImageTk, ImageSequence
    PIL_OK = True
except Exception:
    PIL_OK = False


MOJANG_PROFILE_URL = "https://api.mojang.com/users/profiles/minecraft/{}"
DEFAULT_ALPHABET = string.ascii_lowercase + string.digits + "_"
SETTINGS_FILE = "settings.json"


@dataclass
class ResultRow:
    username: str
    status: str  # taken | available | unknown
    code: int    # http status, 0 if no-connection/exception


@dataclass
class AppSettings:
    # theme
    theme: str = "dark"   # keep this but we’ll make dark good
    accent: str = "#b072ff"

    # background
    background_path: str = ""
    background_enabled: bool = True
    background_animate: bool = True
    background_dim: float = 0.18  # lower default so gif is more visible

    # icon
    icon_path: str = ""   # .ico recommended on windows

    # filters
    show_available: bool = True
    show_taken: bool = True
    show_unknown: bool = True
    min_len: int = 3
    max_len: int = 16
    contains: str = ""
    startswith: str = ""
    endswith: str = ""
    allowed_regex: str = ""
    table_search: str = ""


def make_session() -> requests.Session:
    s = requests.Session()
    retry = Retry(
        total=6,
        connect=6,
        read=6,
        status=6,
        backoff_factor=0.6,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({"User-Agent": "mc-name-tool/2.1"})
    return s


def mojang_check(username: str, session: requests.Session) -> ResultRow:
    url = MOJANG_PROFILE_URL.format(username)
    try:
        r = session.get(url, timeout=(10, 25))
    except requests.exceptions.RequestException:
        return ResultRow(username, "unknown", 0)

    if r.status_code == 200:
        return ResultRow(username, "taken", 200)
    if r.status_code in (204, 404):
        return ResultRow(username, "available", r.status_code)
    return ResultRow(username, "unknown", r.status_code)


def valid_username(name: str) -> bool:
    if not (3 <= len(name) <= 16):
        return False
    allowed = string.ascii_letters + string.digits + "_"
    return all(ch in allowed for ch in name)


def gen_edit_distance_1(base: str, alphabet: str) -> list[str]:
    base = base.lower()
    candidates = set()

    for i in range(len(base) + 1):
        for ch in alphabet:
            candidates.add(base[:i] + ch + base[i:])

    for i in range(len(base)):
        candidates.add(base[:i] + base[i + 1:])

    for i in range(len(base)):
        for ch in alphabet:
            if ch != base[i]:
                candidates.add(base[:i] + ch + base[i + 1:])

    candidates.add("_" + base)
    candidates.add(base + "_")
    if base:
        candidates.add(base + base[-1])

    out = [c for c in candidates if valid_username(c)]
    out.sort(key=lambda s: (abs(len(s) - len(base)), len(s), s))
    return out


def gen_prefix_closest(prefix: str, alphabet: str, suffix_max_len: int, max_candidates: int) -> list[str]:
    prefix = prefix.lower()
    out = []
    seen = set()

    def push(name: str):
        if name in seen:
            return
        if valid_username(name):
            seen.add(name)
            out.append(name)

    common_suffixes = [
        "", "_", "__", "x", "xx", "1", "11", "12", "123", "321",
        "0", "00", "007", "69", "420",
        "a", "aa", "aaa", "b", "c", "d",
        "cat", "kit", "qt", "cute", "girl", "angel",
        "mc", "sky", "sb", "d2",
        "nz", "au", "uk", "us",
    ]

    for suf in common_suffixes:
        if len(suf) <= suffix_max_len:
            push(prefix + suf)

    for ch in alphabet:
        if suffix_max_len >= 1:
            push(prefix + ch)

    for L in range(2, suffix_max_len + 1):
        for tup in itertools.product(alphabet, repeat=L):
            if len(out) >= max_candidates:
                return out[:max_candidates]
            push(prefix + "".join(tup))

    return out[:max_candidates]


# ---------- tiny color helpers ----------
def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join([c * 2 for c in h])
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _mix(a: str, b: str, t: float) -> str:
    # t=0 -> a, t=1 -> b
    t = max(0.0, min(1.0, float(t)))
    ar, ag, ab = _hex_to_rgb(a)
    br, bg, bb = _hex_to_rgb(b)
    rr = int(ar + (br - ar) * t)
    rg = int(ag + (bg - ag) * t)
    rb = int(ab + (bb - ab) * t)
    return _rgb_to_hex((rr, rg, rb))


class NameToolApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("mc name tool (gui)")
        self.root.geometry("1060x700")
        self.root.minsize(980, 620)

        self.session = make_session()
        self.stop_event = threading.Event()
        self.worker_threads: list[threading.Thread] = []
        self.task_q: queue.Queue[str] = queue.Queue()
        self.result_q: queue.Queue[ResultRow] = queue.Queue()

        self.rows: list[ResultRow] = []
        self.tree_items: dict[str, ResultRow] = {}
        self.total_planned = 0

        self.settings = self._load_settings()

        self._build_background_layer()
        self._build_ui()
        self._apply_theme()
        self._apply_icon()
        self._apply_background()
        self._poll_results()

    # ---------- settings ----------
    def _load_settings(self) -> AppSettings:
        try:
            if os.path.exists(SETTINGS_FILE):
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return AppSettings(**{**asdict(AppSettings()), **data})
        except Exception:
            pass
        return AppSettings()

    def _save_settings(self):
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(asdict(self.settings), f, indent=2)
        except Exception:
            pass

    # ---------- background ----------
    def _build_background_layer(self):
        self.bg_label = tk.Label(self.root, borderwidth=0, highlightthickness=0)
        self.bg_label.place(x=0, y=0, relwidth=1, relheight=1)

        self._bg_frames = []
        self._bg_frame_index = 0
        self._bg_photo = None
        self._bg_anim_after_id = None

        self.content = ttk.Frame(self.root)
        self.content.place(x=12, y=12, relwidth=1, relheight=1, width=-24, height=-24)

    def _stop_bg_animation(self):
        if self._bg_anim_after_id is not None:
            try:
                self.root.after_cancel(self._bg_anim_after_id)
            except Exception:
                pass
        self._bg_anim_after_id = None

    def _apply_background(self):
        self._stop_bg_animation()

        if not self.settings.background_enabled:
            self.bg_label.configure(image="", text="")
            self._bg_frames = []
            return

        path = (self.settings.background_path or "").strip()
        if not path or not os.path.exists(path):
            self.bg_label.configure(image="", text="")
            self._bg_frames = []
            return

        if not PIL_OK:
            # basic tkinter PhotoImage (no resize, limited formats)
            try:
                img = tk.PhotoImage(file=path)
                self._bg_photo = img
                self.bg_label.configure(image=self._bg_photo)
            except Exception:
                self.bg_label.configure(image="", text="")
            return

        try:
            base = Image.open(path)
            frames = [frame.copy() for frame in ImageSequence.Iterator(base)]
            if not frames:
                frames = [base]

            self._bg_frames = frames
            self._bg_frame_index = 0
            self._render_bg_frame(0)

            if self.settings.background_animate and len(self._bg_frames) > 1:
                self._bg_tick()
        except Exception:
            self.bg_label.configure(image="", text="")
            self._bg_frames = []

    def _render_bg_frame(self, idx: int):
        if not PIL_OK or not self._bg_frames:
            return

        frame = self._bg_frames[idx % len(self._bg_frames)]
        w = max(1, self.root.winfo_width())
        h = max(1, self.root.winfo_height())
        fr = frame.convert("RGBA").resize((w, h), Image.LANCZOS)

        dim = max(0.0, min(1.0, float(self.settings.background_dim)))
        if dim > 0:
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, int(255 * dim)))
            fr = Image.alpha_composite(fr, overlay)

        self._bg_photo = ImageTk.PhotoImage(fr)
        self.bg_label.configure(image=self._bg_photo)

    def _bg_tick(self):
        if not self._bg_frames or not PIL_OK:
            return
        self._bg_frame_index = (self._bg_frame_index + 1) % len(self._bg_frames)
        self._render_bg_frame(self._bg_frame_index)
        self._bg_anim_after_id = self.root.after(60, self._bg_tick)

    # ---------- icon ----------
    def _apply_icon(self):
        path = (self.settings.icon_path or "").strip()
        if not path or not os.path.exists(path):
            return

        # windows: .ico best
        try:
            if path.lower().endswith(".ico"):
                self.root.iconbitmap(path)
                return
        except Exception:
            pass

        # fallback: png/gif -> iconphoto
        try:
            if PIL_OK:
                im = Image.open(path).convert("RGBA")
                im = im.resize((64, 64), Image.LANCZOS)
                ico = ImageTk.PhotoImage(im)
                self.root.iconphoto(True, ico)
                # keep ref alive
                self._icon_ref = ico
            else:
                ico = tk.PhotoImage(file=path)
                self.root.iconphoto(True, ico)
                self._icon_ref = ico
        except Exception:
            pass

    # ---------- theme ----------
    def _apply_theme(self):
        style = ttk.Style()

        # IMPORTANT: clam is the one that lets us really recolor stuff
        try:
            style.theme_use("clam")
        except Exception:
            pass

        accent = self.settings.accent or "#b072ff"

        # base dark palette like your screenshot, just less “white boxes”
        app_bg = "#0f0f14"
        panel_base = "#15151d"
        panel_tint = _mix(panel_base, accent, 0.14)      # accent replaces the “white card” feel
        panel_border = _mix("#2a2a36", accent, 0.22)
        text = "#e9e9ef"
        muted = "#9aa0aa"

        entry_bg = _mix("#101018", accent, 0.10)
        entry_fg = "#f1f1f6"
        heading_bg = _mix("#1a1a24", accent, 0.18)

        tree_bg = _mix("#12121a", accent, 0.06)

        self.root.configure(bg=app_bg)
        self.bg_label.configure(bg=app_bg)

        # frames/labels
        style.configure("TFrame", background=panel_tint)
        style.configure("Card.TFrame", background=panel_tint)
        style.configure("TLabel", background=panel_tint, foreground=text)
        style.configure("Muted.TLabel", background=panel_tint, foreground=muted)
        style.configure("TLabelframe", background=panel_tint, foreground=text, bordercolor=panel_border)
        style.configure("TLabelframe.Label", background=panel_tint, foreground=text)

        # buttons
        style.configure("TButton", padding=7, background=panel_base, foreground=text, bordercolor=panel_border)
        style.map("TButton",
                  background=[("active", _mix(panel_base, accent, 0.22)), ("!disabled", panel_base)],
                  foreground=[("disabled", muted), ("!disabled", text)])

        style.configure("Accent.TButton", padding=7, background=accent, foreground="#0b0b0f", bordercolor=accent)
        style.map("Accent.TButton",
                  background=[("active", _mix(accent, "#ffffff", 0.10)), ("!disabled", accent)],
                  foreground=[("!disabled", "#0b0b0f")])

        # entries/combobox
        style.configure("TEntry", fieldbackground=entry_bg, background=entry_bg, foreground=entry_fg, bordercolor=panel_border)
        style.configure("TCombobox", fieldbackground=entry_bg, background=entry_bg, foreground=entry_fg, bordercolor=panel_border)

        # checkbuttons
        style.configure("TCheckbutton", background=panel_tint, foreground=text)

        # treeview
        style.configure(
            "Treeview",
            background=tree_bg,
            fieldbackground=tree_bg,
            foreground=text,
            rowheight=24,
            bordercolor=panel_border,
            lightcolor=panel_border,
            darkcolor=panel_border
        )
        style.map("Treeview",
                  background=[("selected", _mix(tree_bg, accent, 0.28))],
                  foreground=[("selected", "#ffffff")])

        style.configure("Treeview.Heading", background=heading_bg, foreground=text, bordercolor=panel_border)
        style.map("Treeview.Heading", background=[("active", _mix(heading_bg, accent, 0.18))])

        # progressbar
        style.configure("TProgressbar", background=accent, troughcolor=_mix("#0d0d12", accent, 0.06), bordercolor=panel_border)

        try:
            self.content.configure(style="Card.TFrame")
        except Exception:
            pass

    # ---------- ui ----------
    def _build_ui(self):
        pad = {"padx": 10, "pady": 8}

        header = ttk.Frame(self.content, style="Card.TFrame")
        header.pack(fill="x", **pad)

        ttk.Label(header, text="mc name tool", font=("Segoe UI", 14, "bold")).grid(row=0, column=0, sticky="w")

        self.status_var = tk.StringVar(value="idle.")
        ttk.Label(header, textvariable=self.status_var, style="Muted.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 0))
        header.columnconfigure(1, weight=1)

        # top right buttons
        btns = ttk.Frame(header)
        btns.grid(row=0, column=2, sticky="e")

        ttk.Button(btns, text="accent", command=self.pick_accent).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="background", command=self.pick_background).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="bg toggle", command=self.toggle_background).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="dim -", command=lambda: self.bump_dim(-0.08)).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="dim +", command=lambda: self.bump_dim(+0.08)).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="icon", command=self.pick_icon).pack(side="left")

        main = ttk.Frame(self.content, style="Card.TFrame")
        main.pack(fill="both", expand=True, **pad)

        left = ttk.Frame(main, style="Card.TFrame")
        left.pack(side="left", fill="y", padx=(0, 10))

        scan = ttk.LabelFrame(left, text="scan")
        scan.pack(fill="x", pady=(0, 10), padx=2)

        ttk.Label(scan, text="base:").grid(row=0, column=0, sticky="w", padx=6, pady=6)
        self.base_var = tk.StringVar(value="bella")
        ttk.Entry(scan, textvariable=self.base_var, width=18).grid(row=0, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(scan, text="mode:").grid(row=1, column=0, sticky="w", padx=6, pady=6)
        self.mode_var = tk.StringVar(value="prefix (bella + closest)")
        self.mode_box = ttk.Combobox(
            scan,
            textvariable=self.mode_var,
            values=["prefix (bella + closest)", "1-edit fuzzy (insert/delete/replace)"],
            state="readonly",
            width=22
        )
        self.mode_box.grid(row=1, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(scan, text="max checks:").grid(row=2, column=0, sticky="w", padx=6, pady=6)
        self.max_checks_var = tk.StringVar(value="200")
        ttk.Entry(scan, textvariable=self.max_checks_var, width=10).grid(row=2, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(scan, text="threads:").grid(row=3, column=0, sticky="w", padx=6, pady=6)
        self.threads_var = tk.StringVar(value="4")
        ttk.Entry(scan, textvariable=self.threads_var, width=10).grid(row=3, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(scan, text="suffix max len:").grid(row=4, column=0, sticky="w", padx=6, pady=6)
        self.suffix_len_var = tk.StringVar(value="4")
        ttk.Entry(scan, textvariable=self.suffix_len_var, width=10).grid(row=4, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(scan, text="alphabet:").grid(row=5, column=0, sticky="w", padx=6, pady=6)
        self.alpha_var = tk.StringVar(value=DEFAULT_ALPHABET)
        ttk.Entry(scan, textvariable=self.alpha_var, width=22).grid(row=5, column=1, sticky="w", padx=6, pady=6)

        btn_row = ttk.Frame(scan)
        btn_row.grid(row=6, column=0, columnspan=2, sticky="ew", padx=6, pady=6)

        self.start_btn = ttk.Button(btn_row, text="start", style="Accent.TButton", command=self.start_scan)
        self.start_btn.pack(side="left")

        self.cancel_btn = ttk.Button(btn_row, text="cancel", command=self.cancel_scan, state="disabled")
        self.cancel_btn.pack(side="left", padx=(8, 0))

        self.export_btn = ttk.Button(btn_row, text="export csv", command=self.export_csv, state="disabled")
        self.export_btn.pack(side="left", padx=(8, 0))

        filt = ttk.LabelFrame(left, text="filters")
        filt.pack(fill="x", pady=(0, 10), padx=2)

        self.show_av_var = tk.BooleanVar(value=self.settings.show_available)
        self.show_tk_var = tk.BooleanVar(value=self.settings.show_taken)
        self.show_uk_var = tk.BooleanVar(value=self.settings.show_unknown)

        cbrow = ttk.Frame(filt)
        cbrow.grid(row=0, column=0, columnspan=2, sticky="w", padx=6, pady=(6, 2))
        ttk.Checkbutton(cbrow, text="available", variable=self.show_av_var, command=self._on_filter_change).pack(side="left")
        ttk.Checkbutton(cbrow, text="taken", variable=self.show_tk_var, command=self._on_filter_change).pack(side="left", padx=(10, 0))
        ttk.Checkbutton(cbrow, text="unknown", variable=self.show_uk_var, command=self._on_filter_change).pack(side="left", padx=(10, 0))

        ttk.Label(filt, text="len min/max:").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        self.min_len_var = tk.StringVar(value=str(self.settings.min_len))
        self.max_len_var = tk.StringVar(value=str(self.settings.max_len))
        mm = ttk.Frame(filt)
        mm.grid(row=1, column=1, sticky="w", padx=6, pady=4)
        ttk.Entry(mm, textvariable=self.min_len_var, width=4).pack(side="left")
        ttk.Label(mm, text="..").pack(side="left", padx=4)
        ttk.Entry(mm, textvariable=self.max_len_var, width=4).pack(side="left")

        ttk.Label(filt, text="contains:").grid(row=2, column=0, sticky="w", padx=6, pady=4)
        self.contains_var = tk.StringVar(value=self.settings.contains)
        ttk.Entry(filt, textvariable=self.contains_var, width=16).grid(row=2, column=1, sticky="w", padx=6, pady=4)

        ttk.Label(filt, text="starts with:").grid(row=3, column=0, sticky="w", padx=6, pady=4)
        self.startswith_var = tk.StringVar(value=self.settings.startswith)
        ttk.Entry(filt, textvariable=self.startswith_var, width=16).grid(row=3, column=1, sticky="w", padx=6, pady=4)

        ttk.Label(filt, text="ends with:").grid(row=4, column=0, sticky="w", padx=6, pady=4)
        self.endswith_var = tk.StringVar(value=self.settings.endswith)
        ttk.Entry(filt, textvariable=self.endswith_var, width=16).grid(row=4, column=1, sticky="w", padx=6, pady=4)

        ttk.Label(filt, text="allowed regex:").grid(row=5, column=0, sticky="w", padx=6, pady=4)
        self.allowed_var = tk.StringVar(value=self.settings.allowed_regex)
        ttk.Entry(filt, textvariable=self.allowed_var, width=16).grid(row=5, column=1, sticky="w", padx=6, pady=4)

        ttk.Button(filt, text="apply filters", command=self.apply_filters).grid(row=6, column=0, columnspan=2, sticky="ew", padx=6, pady=(8, 6))

        right = ttk.Frame(main, style="Card.TFrame")
        right.pack(side="left", fill="both", expand=True)

        top_right = ttk.Frame(right)
        top_right.pack(fill="x", pady=(0, 8))

        ttk.Label(top_right, text="table search:").pack(side="left")
        self.table_search_var = tk.StringVar(value=self.settings.table_search)
        ent = ttk.Entry(top_right, textvariable=self.table_search_var, width=24)
        ent.pack(side="left", padx=(8, 0))
        ent.bind("<KeyRelease>", lambda _e: self._on_filter_change())

        self.progress = ttk.Progressbar(top_right, mode="determinate", maximum=1)
        self.progress.pack(side="right", fill="x", expand=True, padx=(10, 0))

        table_frame = ttk.Frame(right)
        table_frame.pack(fill="both", expand=True)

        cols = ("username", "status", "http")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings")
        for c in cols:
            self.tree.heading(c, text=c)
        self.tree.column("username", width=360, anchor="w")
        self.tree.column("status", width=120, anchor="center")
        self.tree.column("http", width=80, anchor="center")

        yscroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="left", fill="y")

        bottom = ttk.Frame(self.content, style="Card.TFrame")
        bottom.pack(fill="x", **pad)

        self.checked_var = tk.StringVar(value="checked: 0")
        self.avail_var = tk.StringVar(value="available: 0")
        self.taken_var = tk.StringVar(value="taken: 0")
        self.unk_var = tk.StringVar(value="unknown: 0")

        ttk.Label(bottom, textvariable=self.checked_var).pack(side="left")
        ttk.Label(bottom, textvariable=self.avail_var).pack(side="left", padx=(16, 0))
        ttk.Label(bottom, textvariable=self.taken_var).pack(side="left", padx=(16, 0))
        ttk.Label(bottom, textvariable=self.unk_var).pack(side="left", padx=(16, 0))

        self._reset_counts()

        self.root.bind("<Configure>", self._on_resize)

        for v in [self.min_len_var, self.max_len_var, self.contains_var, self.startswith_var, self.endswith_var, self.allowed_var]:
            v.trace_add("write", lambda *_: self._on_filter_change())

    def _on_resize(self, _evt):
        if PIL_OK and self._bg_frames and self.settings.background_enabled:
            self.root.after(120, lambda: self._render_bg_frame(self._bg_frame_index))

    # ---------- background controls ----------
    def toggle_background(self):
        self.settings.background_enabled = not self.settings.background_enabled
        self._save_settings()
        self._apply_background()

    def bump_dim(self, delta: float):
        self.settings.background_dim = max(0.0, min(0.75, self.settings.background_dim + delta))
        self._save_settings()
        if self.settings.background_enabled:
            self._apply_background()

    # ---------- pickers ----------
    def pick_accent(self):
        c = colorchooser.askcolor(title="pick accent color", initialcolor=self.settings.accent)
        if c and c[1]:
            self.settings.accent = c[1]
            self._save_settings()
            self._apply_theme()
            if self.settings.background_enabled:
                self._apply_background()

    def pick_background(self):
        types = [("Images", "*.gif *.png *.jpg *.jpeg *.webp"), ("All files", "*.*")]
        path = filedialog.askopenfilename(title="choose background image", filetypes=types)
        if not path:
            return

        self.settings.background_path = path
        if path.lower().endswith(".gif") and PIL_OK:
            animate = messagebox.askyesno("gif", "animate this gif background?")
            self.settings.background_animate = bool(animate)

        self.settings.background_enabled = True
        self._save_settings()
        self._apply_background()

        if path.lower().endswith(".gif") and not PIL_OK:
            messagebox.showinfo(
                "tip",
                "gif picked, but Pillow isn't installed.\n"
                "install it for best results:\npy -m pip install pillow"
            )

    def pick_icon(self):
        types = [("Icon (.ico)", "*.ico"), ("Images", "*.png *.gif *.jpg *.jpeg *.webp"), ("All files", "*.*")]
        path = filedialog.askopenfilename(title="choose window icon", filetypes=types)
        if not path:
            return
        self.settings.icon_path = path
        self._save_settings()
        self._apply_icon()

    # ---------- counters ----------
    def _reset_counts(self):
        self.checked = 0
        self.available = 0
        self.taken = 0
        self.unknown = 0
        self.rows = []
        self.tree_items = {}
        self.total_planned = 0
        self._update_counters()
        self.progress.configure(value=0, maximum=1)

    def _update_counters(self):
        self.checked_var.set(f"checked: {self.checked}")
        self.avail_var.set(f"available: {self.available}")
        self.taken_var.set(f"taken: {self.taken}")
        self.unk_var.set(f"unknown: {self.unknown}")

    def _clear_table(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.tree_items.clear()

    def _safe_int(self, s: str, default: int) -> int:
        try:
            return int(s)
        except Exception:
            return default

    # ---------- filtering ----------
    def _on_filter_change(self):
        try:
            if getattr(self, "_filter_after_id", None) is not None:
                self.root.after_cancel(self._filter_after_id)
        except Exception:
            pass
        self._filter_after_id = self.root.after(180, self.apply_filters)

    def _row_matches_filters(self, r: ResultRow) -> bool:
        if r.status == "available" and not self.show_av_var.get():
            return False
        if r.status == "taken" and not self.show_tk_var.get():
            return False
        if r.status == "unknown" and not self.show_uk_var.get():
            return False

        mn = self._safe_int(self.min_len_var.get().strip(), 3)
        mx = self._safe_int(self.max_len_var.get().strip(), 16)
        if len(r.username) < mn or len(r.username) > mx:
            return False

        c = self.contains_var.get().strip().lower()
        sw = self.startswith_var.get().strip().lower()
        ew = self.endswith_var.get().strip().lower()
        u = r.username.lower()

        if c and c not in u:
            return False
        if sw and not u.startswith(sw):
            return False
        if ew and not u.endswith(ew):
            return False

        rx = self.allowed_var.get().strip()
        if rx:
            try:
                if not re.search(rx, r.username):
                    return False
            except re.error:
                return False

        q = self.table_search_var.get().strip().lower()
        if q and q not in u and q not in r.status.lower() and q not in str(r.code):
            return False

        return True

    def apply_filters(self):
        self.settings.show_available = self.show_av_var.get()
        self.settings.show_taken = self.show_tk_var.get()
        self.settings.show_unknown = self.show_uk_var.get()
        self.settings.min_len = self._safe_int(self.min_len_var.get().strip(), 3)
        self.settings.max_len = self._safe_int(self.max_len_var.get().strip(), 16)
        self.settings.contains = self.contains_var.get().strip()
        self.settings.startswith = self.startswith_var.get().strip()
        self.settings.endswith = self.endswith_var.get().strip()
        self.settings.allowed_regex = self.allowed_var.get().strip()
        self.settings.table_search = self.table_search_var.get().strip()
        self._save_settings()

        self._clear_table()
        for r in self.rows:
            if self._row_matches_filters(r):
                item = self.tree.insert("", "end", values=(r.username, r.status, r.code))
                self.tree_items[item] = r

    # ---------- scanning ----------
    def start_scan(self):
        base = self.base_var.get().strip()
        if not base:
            messagebox.showerror("no base name", "type a base name first.")
            return

        mode = self.mode_var.get()
        max_checks = self._safe_int(self.max_checks_var.get().strip(), 200)
        threads = max(1, min(12, self._safe_int(self.threads_var.get().strip(), 4)))
        suffix_len = max(0, min(12, self._safe_int(self.suffix_len_var.get().strip(), 4)))
        alphabet = self.alpha_var.get().strip() or DEFAULT_ALPHABET

        self.stop_event.clear()
        self._reset_counts()
        self._clear_table()
        self.export_btn.config(state="disabled")

        self.start_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.status_var.set("generating candidates...")

        if "prefix" in mode:
            candidates = gen_prefix_closest(base, alphabet, suffix_len, max_candidates=max_checks)
        else:
            candidates = gen_edit_distance_1(base, alphabet)[:max_checks]

        if not candidates:
            messagebox.showinfo("nothing generated", "no valid candidates were generated.")
            self.start_btn.config(state="normal")
            self.cancel_btn.config(state="disabled")
            self.status_var.set("idle.")
            return

        while not self.task_q.empty():
            try:
                self.task_q.get_nowait()
            except Exception:
                break

        for name in candidates[:max_checks]:
            self.task_q.put(name)

        self.total_planned = min(len(candidates), max_checks)
        self.progress.configure(value=0, maximum=max(1, self.total_planned))

        self.status_var.set(f"scanning {self.total_planned} names...")

        self.worker_threads = []
        for _ in range(threads):
            t = threading.Thread(target=self._worker_loop, daemon=True)
            self.worker_threads.append(t)
            t.start()

    def cancel_scan(self):
        self.stop_event.set()
        self.status_var.set("cancelling...")

    def _worker_loop(self):
        min_delay = 0.06
        while not self.stop_event.is_set():
            try:
                name = self.task_q.get_nowait()
            except queue.Empty:
                return
            row = mojang_check(name, self.session)
            self.result_q.put(row)
            time.sleep(min_delay)

    def _poll_results(self):
        did_any = False
        while True:
            try:
                row = self.result_q.get_nowait()
            except queue.Empty:
                break

            did_any = True
            self.rows.append(row)
            self.checked += 1

            if row.status == "available":
                self.available += 1
            elif row.status == "taken":
                self.taken += 1
            else:
                self.unknown += 1

            self._update_counters()
            try:
                self.progress.configure(value=self.checked)
            except Exception:
                pass

        if did_any:
            self.apply_filters()
            self.status_var.set("scanning...")

        if self.start_btn["state"] == "disabled":
            all_workers_done = all((not t.is_alive()) for t in self.worker_threads)
            tasks_empty = self.task_q.empty()

            if (tasks_empty and all_workers_done) or self.stop_event.is_set():
                self.start_btn.config(state="normal")
                self.cancel_btn.config(state="disabled")
                if self.rows:
                    self.export_btn.config(state="normal")
                self.status_var.set("stopped." if self.stop_event.is_set() else "done.")

        self.root.after(120, self._poll_results)

    # ---------- export ----------
    def export_csv(self):
        if not self.rows:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
            title="save results as csv",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("username,status,http_code\n")
                for r in self.rows:
                    f.write(f"{r.username},{r.status},{r.code}\n")
            messagebox.showinfo("saved", f"saved to:\n{path}")
        except Exception as e:
            messagebox.showerror("save failed", str(e))


def main():
    root = tk.Tk()
    NameToolApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
