from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

from . import __version__
from .app import WallpaperApp
from .ipc import IPC
from .overlay import STYLES, render_quote_image
from .paths import get_asset_path
from .quotes import QUOTE_PROVIDERS, normalize_provider
from .tray import SystemTray
from .wallpaper import WALLPAPER_FIT_MODES, get_startup_enabled, set_startup_enabled


class MainWindow:
    BG = "#0b0e14"
    PANEL = "#121722"
    PANEL_2 = "#1a2232"
    BORDER = "#242e42"
    TEXT = "#f1f5f9"
    MUTED = "#94a3b8"
    ACCENT = "#38bdf8"
    INDIGO = "#818cf8"
    GREEN = "#34d399"
    WARN = "#fbbf24"
    ERR = "#fb7185"

    def __init__(self, app: WallpaperApp):
        self.app = app
        self.root = tk.Tk()
        self.root.title("PrismWall")
        self.root.geometry("1200x800")
        self.root.minsize(980, 660)
        self.root.configure(bg=self.BG)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self._load_window_icons()

        self.status = tk.StringVar(value="Ready")
        self.header_state = tk.StringVar(value="")
        self.quote_badge_var = tk.StringVar(value=f"Source: {app.quote_last_source or 'Ready'}")
        self.quote_warning_var = tk.StringVar(value="")
        self.cache_stats_var = tk.StringVar(value="")
        self.library_stats_var = tk.StringVar(value="")

        self.interval = tk.StringVar(value=str(app.interval))
        self.min_width = tk.StringVar(value=str(app.min_width))
        self.pattern = tk.StringVar(value=app.pattern)
        self.source_filter = tk.StringVar(value="all")
        self.fit_mode = tk.StringVar(value=app.fit_mode)
        self.landscape = tk.BooleanVar(value=app.landscape)
        self.paused = tk.BooleanVar(value=app.paused)
        self.startup_enabled = tk.BooleanVar(value=get_startup_enabled())
        self.favorites_only = tk.BooleanVar(value=False)

        self.quote_enabled = tk.BooleanVar(value=app.quote_enabled)
        self.quote_tags = tk.StringVar(value=app.quote_tags)
        self.quote_font_size = tk.IntVar(value=app.quote_font_size)
        self.quote_color = tk.StringVar(value=app.quote_color)
        self.quote_bg_opacity = tk.IntVar(value=app.quote_bg_opacity)
        self.quote_width = tk.IntVar(value=app.quote_width)
        self.quote_hpos = tk.IntVar(value=app.quote_hpos)
        self.quote_vpos = tk.IntVar(value=app.quote_vpos)
        self.quote_style = tk.StringVar(value=app.quote_style if app.quote_style in STYLES else "glass")
        self.quote_rotation_interval = tk.StringVar(value=str(app.quote_rotation_interval))
        self.quote_provider_vars: dict[str, tk.BooleanVar] = {}
        active_providers = {normalize_provider(p) for p in app.quote_providers}
        for key, _label in QUOTE_PROVIDERS:
            self.quote_provider_vars[key] = tk.BooleanVar(value=key in active_providers)

        self.wallhaven_query = tk.StringVar(value="landscape")
        self.wallhaven_sort = tk.StringVar(value="random")

        self.preview_photo: ImageTk.PhotoImage | None = None
        self.quote_preview_photo: ImageTk.PhotoImage | None = None
        self.header_logo_photo: ImageTk.PhotoImage | None = None
        self._quote_base_cache: tuple[str, Image.Image, int] | None = None
        self._quote_preview_job: str | None = None
        self._search_job: str | None = None

        self._thumb_cache: OrderedDict[str, ImageTk.PhotoImage] = OrderedDict()
        self._thumb_pending: set[str] = set()
        self._thumb_queue: queue.Queue[tuple[str, Image.Image]] = queue.Queue()
        self._thumb_executor_lock = threading.Lock()
        self._library_cards: dict[str, tk.Frame] = {}
        self._library_thumb_labels: dict[str, tk.Label] = {}
        self._selected_library_path: Path | None = app.current
        self._recent_thumbs: list[ImageTk.PhotoImage] = []
        self._recent_labels: dict[str, tk.Label] = {}
        self._feed_thumbs: list[ImageTk.PhotoImage] = []
        self._hero_gen = 0
        self._hero_queue: queue.Queue[tuple[int, Path, Image.Image, int, int, float]] = queue.Queue()
        self._mini_win: tk.Toplevel | None = None
        self._mini_pause_btn: ttk.Button | None = None
        self._mini_icon_photo: ImageTk.PhotoImage | None = None

        self._source_widgets: dict[str, dict[str, object]] = {}

        self._configure_style()
        self._build()
        self._update_header_badges()
        self._refresh_cache_stats()

        self.ipc = IPC()
        self.ipc.listen(lambda command: self.root.after(0, lambda: self._handle_command(command)))

        ico_path = get_asset_path("prismwall.ico")
        self.tray = SystemTray(
            icon_path=ico_path if ico_path.is_file() else None,
            tooltip=f"PrismWall v{__version__} (Ctrl+Alt+Right/Left)",
            on_show=lambda: self.root.after(0, self.show),
            on_mini=lambda: self.root.after(0, self.toggle_mini_bar),
            on_next=lambda: self.root.after(0, self.app.next_async),
            on_previous=lambda: self.root.after(0, self.app.previous_async),
            on_toggle_pause=lambda: self.root.after(0, self._toggle_pause),
            on_new_quote=lambda: self.root.after(0, self._fetch_quote),
            on_quit=lambda: self.root.after(0, self.quit),
            is_paused=lambda: self.app.paused,
        )
        self.tray.start()

        self._refresh_folders()
        self._refresh_library()
        self._refresh_history()
        self.root.after(150, self._drain_events)

    def _load_window_icons(self) -> None:
        try:
            png_path = get_asset_path("prismwall.png")
            if png_path.is_file():
                with Image.open(png_path) as img:
                    self._icon_photo = ImageTk.PhotoImage(img.resize((64, 64), Image.Resampling.LANCZOS))
                    self.root.iconphoto(True, self._icon_photo)
            ico_path = get_asset_path("prismwall.ico")
            if os.name == "nt" and ico_path.is_file():
                self.root.iconbitmap(default=str(ico_path))
        except Exception:
            pass

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=self.BG)
        style.configure("Panel.TFrame", background=self.PANEL)
        style.configure("Card.TFrame", background=self.PANEL_2)
        style.configure("TLabel", background=self.BG, foreground=self.TEXT, font=("Segoe UI", 10))
        style.configure("Panel.TLabel", background=self.PANEL, foreground=self.TEXT, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=self.BG, foreground=self.MUTED, font=("Segoe UI", 9))
        style.configure("PanelMuted.TLabel", background=self.PANEL, foreground=self.MUTED, font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=self.BG, foreground=self.TEXT, font=("Segoe UI", 18, "bold"))
        style.configure("Section.TLabel", background=self.BG, foreground=self.ACCENT, font=("Segoe UI", 9, "bold"))
        style.configure("PanelSection.TLabel", background=self.PANEL, foreground=self.ACCENT, font=("Segoe UI", 9, "bold"))

        style.configure("TButton", background=self.PANEL_2, foreground=self.TEXT, borderwidth=0, padding=(12, 7), font=("Segoe UI", 9, "bold"))
        style.map("TButton", background=[("disabled", "#151b27"), ("active", "#263249")], foreground=[("disabled", "#475569"), ("active", self.TEXT)])

        style.configure("Accent.TButton", background=self.ACCENT, foreground="#04101c", borderwidth=0, padding=(14, 8), font=("Segoe UI", 9, "bold"))
        style.map("Accent.TButton", background=[("disabled", "#1e3a4c"), ("active", "#7dd3fc")], foreground=[("disabled", "#64748b"), ("active", "#04101c")])

        style.configure("Danger.TButton", background="#3b1824", foreground="#fda4af", borderwidth=0, padding=(12, 7), font=("Segoe UI", 9, "bold"))
        style.map("Danger.TButton", background=[("disabled", "#1c1419"), ("active", "#be123c")], foreground=[("disabled", "#64748b"), ("active", "#ffffff")])

        style.configure("TCheckbutton", background=self.BG, foreground=self.TEXT, font=("Segoe UI", 10))
        style.map("TCheckbutton", background=[("active", self.BG)])
        style.configure("Panel.TCheckbutton", background=self.PANEL, foreground=self.TEXT, font=("Segoe UI", 9))
        style.map("Panel.TCheckbutton", background=[("active", self.PANEL)])

        style.configure("TLabelframe", background=self.PANEL, foreground=self.ACCENT, bordercolor=self.BORDER, relief="solid")
        style.configure("TLabelframe.Label", background=self.PANEL, foreground=self.ACCENT, font=("Segoe UI", 9, "bold"))

        style.configure("TNotebook", background=self.BG, borderwidth=0, tabmargins=(0, 0, 0, 6))
        style.configure("TNotebook.Tab", background=self.PANEL, foreground=self.MUTED, padding=(18, 9), font=("Segoe UI", 9, "bold"), borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", self.PANEL_2), ("active", "#161d2b")], foreground=[("selected", self.ACCENT), ("active", self.TEXT)])

        style.configure("TEntry", fieldbackground=self.PANEL_2, foreground=self.TEXT, insertcolor=self.ACCENT, bordercolor=self.BORDER, padding=6)
        style.configure("TCombobox", fieldbackground=self.PANEL_2, background=self.PANEL_2, foreground=self.TEXT, arrowcolor=self.ACCENT)
        style.map("TCombobox", fieldbackground=[("readonly", self.PANEL_2)], selectbackground=[("readonly", self.PANEL_2)], selectforeground=[("readonly", self.TEXT)])
        style.configure("Horizontal.TProgressbar", troughcolor=self.BG, background=self.ACCENT, bordercolor=self.BORDER, lightcolor=self.ACCENT, darkcolor=self.ACCENT)

    def _bind_mousewheel_scope(self, widget: tk.Widget, canvas: tk.Canvas) -> None:
        def _on_wheel(event):
            canvas.yview_scroll(int(-event.delta / 120), "units")
            return "break"

        def _enter(_event):
            canvas.bind_all("<MouseWheel>", _on_wheel)

        def _leave(_event):
            canvas.unbind_all("<MouseWheel>")

        widget.bind("<Enter>", _enter)
        widget.bind("<Leave>", _leave)

    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=(18, 14, 18, 12))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 12))

        brand = ttk.Frame(header)
        brand.pack(side="left")
        png_path = get_asset_path("prismwall.png")
        if png_path.is_file():
            try:
                with Image.open(png_path) as img:
                    self.header_logo_photo = ImageTk.PhotoImage(img.resize((34, 34), Image.Resampling.LANCZOS))
                    tk.Label(brand, image=self.header_logo_photo, bg=self.BG).pack(side="left", padx=(0, 10))
            except Exception:
                pass
        title_col = ttk.Frame(brand)
        title_col.pack(side="left")
        title_row = ttk.Frame(title_col)
        title_row.pack(anchor="w")
        ttk.Label(title_row, text="PrismWall", style="Title.TLabel").pack(side="left")
        tk.Label(title_row, text=f"v{__version__}", bg=self.PANEL_2, fg=self.ACCENT, font=("Segoe UI", 8, "bold"), padx=7, pady=2).pack(side="left", padx=(10, 0), pady=(4, 0))
        ttk.Label(title_col, textvariable=self.header_state, style="Muted.TLabel").pack(anchor="w")

        quick = ttk.Frame(header)
        quick.pack(side="right", pady=4)
        ttk.Button(quick, text="‹ Prev", command=self.app.previous_async).pack(side="left", padx=(0, 6))
        ttk.Button(quick, text="Next ›", style="Accent.TButton", command=self.app.next_async).pack(side="left", padx=(0, 6))
        self.header_pause_btn = ttk.Button(quick, text="Resume", command=self._toggle_pause)
        self.header_pause_btn.pack(side="left", padx=(0, 6))
        self.header_quote_btn = ttk.Button(quick, text="Quotes: Off", command=self._toggle_quote_quick)
        self.header_quote_btn.pack(side="left", padx=(0, 6))
        ttk.Button(quick, text="Mini Bar", command=self._dock_to_mini_bar).pack(side="left")

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill="both", expand=True)
        now = ttk.Frame(self.notebook, padding=14)
        library = ttk.Frame(self.notebook, padding=14)
        sources = ttk.Frame(self.notebook, padding=14)
        quotes = ttk.Frame(self.notebook, padding=14)
        settings = ttk.Frame(self.notebook, padding=14)
        self.notebook.add(now, text="  NOW PLAYING  ")
        self.notebook.add(library, text="  LIBRARY  ")
        self.notebook.add(sources, text="  ONLINE SOURCES  ")
        self.notebook.add(quotes, text="  QUOTE STUDIO  ")
        self.notebook.add(settings, text="  SETTINGS  ")

        self._build_now(now)
        self._build_library(library)
        self._build_sources(sources)
        self._build_quotes(quotes)
        self._build_settings(settings)

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(10, 0))
        self.status_dot = tk.Label(footer, text="●", bg=self.BG, fg=self.GREEN, font=("Segoe UI", 11))
        self.status_dot.pack(side="left")
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel").pack(side="left", padx=(8, 0))
        ttk.Button(footer, text="Minimize to Tray", command=self.hide).pack(side="right")

    def _update_header_badges(self) -> None:
        mins = max(1, round(self.app.interval / 60)) if self.app.interval >= 60 else self.app.interval
        unit = "m" if self.app.interval >= 60 else "s"
        state_str = f"Paused · {self.app.fit_mode.title()} fit" if self.app.paused else f"Rotating every {mins}{unit} · {self.app.fit_mode.title()} fit"
        self.header_state.set(state_str)
        self.header_pause_btn.configure(text="Resume" if self.app.paused else "Pause")
        self.header_quote_btn.configure(text=f"Quotes: {'On' if self.app.quote_enabled else 'Off'}")
        if self._mini_pause_btn and self._mini_pause_btn.winfo_exists():
            self._mini_pause_btn.configure(text="▶" if self.app.paused else "⏸")

    def _toggle_pause(self) -> None:
        new_paused = not self.app.paused
        self.paused.set(new_paused)
        self.app.set_paused(new_paused)
        self._update_header_badges()

    def _toggle_quote_quick(self) -> None:
        self.app.quote_enabled = not self.app.quote_enabled
        self.quote_enabled.set(self.app.quote_enabled)
        self.app.save_settings()
        self.app.quote_wake_event.set()
        if self.app.current and self.app.current.exists():
            self.app.apply_current_async()
        self._update_header_badges()

    def _ensure_mini_bar(self) -> tk.Toplevel:
        if self._mini_win and self._mini_win.winfo_exists():
            return self._mini_win
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.94)
        except Exception:
            pass
        win.configure(bg=self.BORDER, padx=1, pady=1)
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        win.geometry(f"+{max(20, sw - 330)}+{max(20, sh - 108)}")

        inner = tk.Frame(win, bg=self.PANEL, padx=8, pady=6)
        inner.pack(fill="both", expand=True)

        drag = tk.Label(inner, text="⠿", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 10, "bold"), cursor="fleur", padx=4)
        drag.pack(side="left")

        png_path = get_asset_path("prismwall.png")
        if png_path.is_file():
            try:
                with Image.open(png_path) as img:
                    self._mini_icon_photo = ImageTk.PhotoImage(img.resize((20, 20), Image.Resampling.LANCZOS))
                icon_lbl = tk.Label(inner, image=self._mini_icon_photo, bg=self.PANEL, cursor="fleur")
                icon_lbl.pack(side="left", padx=(2, 6))
                self._bind_drag(icon_lbl, win)
            except Exception:
                pass
        self._bind_drag(drag, win)

        ttk.Button(inner, text="‹ Prev", command=self.app.previous_async).pack(side="left", padx=2)
        ttk.Button(inner, text="Next ›", style="Accent.TButton", command=self.app.next_async).pack(side="left", padx=2)
        self._mini_pause_btn = ttk.Button(inner, text="▶" if self.app.paused else "⏸", width=3, command=self._toggle_pause)
        self._mini_pause_btn.pack(side="left", padx=2)
        ttk.Button(inner, text="❝", width=3, command=self._fetch_quote).pack(side="left", padx=2)
        ttk.Button(inner, text="↗", width=3, command=self.show).pack(side="left", padx=(4, 0))
        self._mini_win = win
        return win

    @staticmethod
    def _bind_drag(widget: tk.Widget, win: tk.Toplevel) -> None:
        state = {"x": 0, "y": 0}

        def start(e):
            state["x"] = e.x_root - win.winfo_x()
            state["y"] = e.y_root - win.winfo_y()

        def move(e):
            win.geometry(f"+{e.x_root - state['x']}+{e.y_root - state['y']}")

        widget.bind("<Button-1>", start)
        widget.bind("<B1-Motion>", move)

    def _dock_to_mini_bar(self) -> None:
        mini = self._ensure_mini_bar()
        mini.deiconify()
        mini.lift()
        self.root.withdraw()
        self.status.set("Mini-bar active · Ctrl+Alt+Right/Left also works anywhere")

    def toggle_mini_bar(self) -> None:
        if self._mini_win and self._mini_win.winfo_exists() and self._mini_win.winfo_viewable():
            self._mini_win.withdraw()
        else:
            mini = self._ensure_mini_bar()
            mini.deiconify()
            mini.lift()

    def _build_now(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=3)
        parent.columnconfigure(1, weight=2)
        parent.rowconfigure(0, weight=1)

        preview_card = tk.Frame(parent, bg="#07090d", highlightbackground=self.BORDER, highlightthickness=1)
        preview_card.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        self.preview_label = tk.Label(
            preview_card,
            text="NO WALLPAPER ACTIVE\n\nAdd a local folder in Library or fetch wallpapers in Online Sources.",
            bg="#07090d",
            fg=self.MUTED,
            font=("Segoe UI", 12, "bold"),
            justify="center",
        )
        self.preview_label.pack(fill="both", expand=True, padx=10, pady=10)

        side = tk.Frame(parent, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=18, pady=16)
        side.grid(row=0, column=1, sticky="nsew")

        ttk.Label(side, text="CURRENT WALLPAPER", style="PanelSection.TLabel").pack(anchor="w")
        self.now_title = tk.Label(side, text="Nothing playing", bg=self.PANEL, fg=self.TEXT, font=("Segoe UI", 15, "bold"), wraplength=340, justify="left")
        self.now_title.pack(anchor="w", pady=(8, 4))
        self.now_meta = tk.Label(side, text="Select a wallpaper or fetch from Bing, Wallhaven, NASA, or Wikimedia.", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9), wraplength=340, justify="left")
        self.now_meta.pack(anchor="w", pady=(0, 14))

        actions = tk.Frame(side, bg=self.PANEL)
        actions.pack(fill="x", pady=(0, 8))
        ttk.Button(actions, text="‹ Previous", command=self.app.previous_async).pack(side="left", expand=True, fill="x")
        ttk.Button(actions, text="Next ›", style="Accent.TButton", command=self.app.next_async).pack(side="left", expand=True, fill="x", padx=(8, 0))

        actions2 = tk.Frame(side, bg=self.PANEL)
        actions2.pack(fill="x", pady=(0, 12))
        self.now_fav_btn = ttk.Button(actions2, text="☆ Favorite", command=self.app.favorite)
        self.now_fav_btn.pack(side="left", expand=True, fill="x")
        ttk.Button(actions2, text="Open Folder", command=self._reveal_current).pack(side="left", expand=True, fill="x", padx=(8, 0))

        fit_row = tk.Frame(side, bg=self.PANEL)
        fit_row.pack(fill="x", pady=(2, 12))
        tk.Label(fit_row, text="Fit mode", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        fit_box = ttk.Combobox(fit_row, textvariable=self.fit_mode, values=tuple(WALLPAPER_FIT_MODES.keys()), state="readonly", width=12)
        fit_box.pack(side="right")
        fit_box.bind("<<ComboboxSelected>>", lambda _e: self._change_fit_mode())

        ttk.Checkbutton(side, text="Pause auto-rotation", variable=self.paused, style="Panel.TCheckbutton", command=lambda: self._on_pause_check()).pack(anchor="w", pady=(0, 12))

        tk.Label(side, text="RECENTLY PLAYED (CLICK TO APPLY)", bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(4, 6))
        self.recent_frame = tk.Frame(side, bg=self.PANEL)
        self.recent_frame.pack(fill="both", expand=True)

    def _on_pause_check(self) -> None:
        self.app.set_paused(self.paused.get())
        self._update_header_badges()

    def _change_fit_mode(self) -> None:
        self.app.fit_mode = self.fit_mode.get()
        self.app.save_settings()
        self._update_header_badges()
        if self.app.current and self.app.current.exists():
            self.app.apply_current_async()

    def _reveal_current(self) -> None:
        if self.app.current and self.app.current.exists():
            self._reveal_path(self.app.current)

    @staticmethod
    def _reveal_path(path: Path) -> None:
        if os.name == "nt" and path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])

    def _build_library(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=0, minsize=255)
        parent.columnconfigure(1, weight=1)
        parent.rowconfigure(0, weight=1)

        left = tk.Frame(parent, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=12, pady=12)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left.rowconfigure(2, weight=1)
        left.columnconfigure(0, weight=1)

        tk.Label(left, text="WATCHED FOLDERS", bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        tk.Label(left, textvariable=self.library_stats_var, bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8)).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 8))

        self.folders = tk.Listbox(left, bg=self.BG, fg=self.TEXT, selectbackground=self.ACCENT, selectforeground="#04101c", relief="flat", highlightthickness=1, highlightbackground=self.BORDER, font=("Segoe UI", 9))
        self.folders.grid(row=2, column=0, columnspan=2, sticky="nsew")

        ttk.Button(left, text="+ Add Folder", style="Accent.TButton", command=self._add_folder).grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(left, text="Remove", command=self._remove_folder).grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=(10, 0))
        ttk.Button(left, text="Rescan Folders", command=self._rescan_only).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))

        right = ttk.Frame(parent)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)

        filters = tk.Frame(right, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=12, pady=10)
        filters.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        tk.Label(filters, text="Search", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        search_entry = ttk.Entry(filters, textvariable=self.pattern, width=22)
        search_entry.pack(side="left", padx=(6, 12))
        search_entry.bind("<KeyRelease>", lambda _e: self._debounced_library_refresh())

        tk.Label(filters, text="Source", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        src_box = ttk.Combobox(filters, textvariable=self.source_filter, values=("all", "local", "bing", "wallhaven", "nasa", "wikimedia"), state="readonly", width=11)
        src_box.pack(side="left", padx=(6, 12))
        src_box.bind("<<ComboboxSelected>>", lambda _e: self._refresh_library())

        ttk.Checkbutton(filters, text="Favorites", variable=self.favorites_only, style="Panel.TCheckbutton", command=self._refresh_library).pack(side="left")

        self.sel_info_var = tk.StringVar(value="Click a thumbnail to select · Double-click to apply")
        action_bar = tk.Frame(right, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=12, pady=8)
        action_bar.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        tk.Label(action_bar, textvariable=self.sel_info_var, bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(action_bar, text="Remove", style="Danger.TButton", command=self._delete_selected_library).pack(side="right", padx=(6, 0))
        ttk.Button(action_bar, text="Reveal", command=self._reveal_selected_library).pack(side="right", padx=(6, 0))
        ttk.Button(action_bar, text="☆ Favorite", command=self._favorite_selected_library).pack(side="right", padx=(6, 0))
        ttk.Button(action_bar, text="Set as Wallpaper", style="Accent.TButton", command=self._apply_selected_library).pack(side="right")

        grid_wrap = tk.Frame(right, bg=self.BG)
        grid_wrap.grid(row=1, column=0, sticky="nsew")
        grid_wrap.rowconfigure(0, weight=1)
        grid_wrap.columnconfigure(0, weight=1)
        self.lib_canvas = tk.Canvas(grid_wrap, bg=self.BG, highlightthickness=0, borderwidth=0)
        lib_scroll = ttk.Scrollbar(grid_wrap, orient="vertical", command=self.lib_canvas.yview)
        self.lib_canvas.configure(yscrollcommand=lib_scroll.set)
        self.lib_canvas.grid(row=0, column=0, sticky="nsew")
        lib_scroll.grid(row=0, column=1, sticky="ns")
        self.lib_grid = ttk.Frame(self.lib_canvas)
        self._lib_win = self.lib_canvas.create_window((0, 0), window=self.lib_grid, anchor="nw")
        self.lib_grid.bind("<Configure>", lambda _e: self.lib_canvas.configure(scrollregion=self.lib_canvas.bbox("all")))
        self.lib_canvas.bind("<Configure>", lambda e: self.lib_canvas.itemconfigure(self._lib_win, width=e.width))
        self._bind_mousewheel_scope(self.lib_canvas, self.lib_canvas)

    def _debounced_library_refresh(self) -> None:
        if self._search_job:
            self.root.after_cancel(self._search_job)
        self._search_job = self.root.after(200, self._refresh_library)

    def _rescan_only(self) -> None:
        self.app.pattern = self.pattern.get().strip()
        self.app.save_settings()
        self.app.scan()
        self._refresh_library()

    def _build_sources(self, parent: ttk.Frame) -> None:
        ttk.Label(parent, text="ONLINE WALLPAPER SOURCES", style="Section.TLabel").pack(anchor="w")
        ttk.Label(parent, text="Live progress per source with duplicate skipping and one-click cancellation.", style="Muted.TLabel").pack(anchor="w", pady=(2, 12))

        grid = ttk.Frame(parent)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        defs = [
            ("bing", "BING DAILY", "Microsoft Photo of the Day in 4K UHD (8 recent images)", self.app.download_bing, None),
            ("wallhaven", "WALLHAVEN", "High-res curated wallpapers (1920x1080+ SFW)", lambda: self.app.download_wallhaven(self.wallhaven_query.get(), self.wallhaven_sort.get()), "wallhaven"),
            ("nasa", "NASA ASTRONOMY", "Deep-space & cosmos photography from NASA APOD", self.app.download_nasa, None),
            ("wikimedia", "WIKIMEDIA FEATURED", "Award-winning Wikimedia Commons featured photography", self.app.download_wikimedia, None),
        ]

        for idx, (key, title, desc, fetch_cmd, extra) in enumerate(defs):
            r, c = divmod(idx, 2)
            card = tk.Frame(grid, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=16, pady=14)
            card.grid(row=r, column=c, sticky="nsew", padx=(0 if c == 0 else 8, 0), pady=(0 if r == 0 else 10, 0))

            top = tk.Frame(card, bg=self.PANEL)
            top.pack(fill="x")
            tk.Label(top, text=title, bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 10, "bold")).pack(side="left")
            status_lbl = tk.Label(top, text="Ready", bg=self.PANEL_2, fg=self.MUTED, font=("Segoe UI", 8, "bold"), padx=8, pady=2)
            status_lbl.pack(side="right")

            tk.Label(card, text=desc, bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9), anchor="w", justify="left").pack(fill="x", pady=(6, 10))

            if extra == "wallhaven":
                row = tk.Frame(card, bg=self.PANEL)
                row.pack(fill="x", pady=(0, 10))
                ttk.Entry(row, textvariable=self.wallhaven_query).pack(side="left", fill="x", expand=True)
                ttk.Combobox(row, textvariable=self.wallhaven_sort, values=("random", "toplist", "date_added", "favorites"), state="readonly", width=10).pack(side="left", padx=(6, 0))

            prog = ttk.Progressbar(card, mode="determinate", maximum=100, value=0)
            prog.pack(fill="x", pady=(0, 10))

            btn_row = tk.Frame(card, bg=self.PANEL)
            btn_row.pack(fill="x")
            fetch_btn = ttk.Button(btn_row, text="Fetch Wallpapers", style="Accent.TButton", command=fetch_cmd)
            fetch_btn.pack(side="left", fill="x", expand=True)
            cancel_btn = ttk.Button(btn_row, text="Cancel", style="Danger.TButton", command=lambda k=key: self.app.cancel_source(k), state="disabled")
            cancel_btn.pack(side="left", padx=(8, 0))

            self._source_widgets[key] = {"status": status_lbl, "progress": prog, "fetch": fetch_btn, "cancel": cancel_btn}

        tk.Label(parent, text="RECENTLY DOWNLOADED PREVIEW & ACTIVITY", bg=self.BG, fg=self.ACCENT, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(14, 6))
        self.feed_strip = tk.Frame(parent, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, height=96, padx=8, pady=8)
        self.feed_strip.pack(fill="x", pady=(0, 8))
        self.feed_strip.pack_propagate(False)
        self.feed_placeholder = tk.Label(self.feed_strip, text="Fetched wallpapers will appear here in real time as they download.", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9))
        self.feed_placeholder.pack(expand=True)

        self.source_log = tk.Listbox(parent, height=5, bg=self.PANEL, fg=self.MUTED, relief="flat", highlightthickness=1, highlightbackground=self.BORDER, font=("Segoe UI", 9))
        self.source_log.pack(fill="both", expand=True)

    def _build_quotes(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=3)
        parent.columnconfigure(1, weight=2)
        parent.rowconfigure(0, weight=1)

        left_wrap = ttk.Frame(parent)
        left_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        left_wrap.rowconfigure(0, weight=1)
        left_wrap.columnconfigure(0, weight=1)

        canvas = tk.Canvas(left_wrap, bg=self.BG, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(left_wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        content = ttk.Frame(canvas)
        win = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        self._bind_mousewheel_scope(left_wrap, canvas)

        top = ttk.Frame(content)
        top.pack(fill="x", pady=(0, 10))
        ttk.Label(top, text="QUOTE STUDIO", style="Section.TLabel").pack(side="left")
        tk.Label(top, textvariable=self.quote_badge_var, bg=self.PANEL_2, fg=self.GREEN, font=("Segoe UI", 8, "bold"), padx=8, pady=2).pack(side="right")

        ttk.Checkbutton(content, text="Enable quote overlay on desktop wallpaper", variable=self.quote_enabled, command=self._on_quote_toggle).pack(anchor="w", pady=(0, 8))

        text_card = tk.Frame(content, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=12, pady=12)
        text_card.pack(fill="x", pady=(0, 10))
        text_card.columnconfigure(1, weight=1)

        tk.Label(text_card, text="Quote", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).grid(row=0, column=0, sticky="nw", padx=(0, 10))
        self.quote_text_box = tk.Text(text_card, height=3, bg=self.BG, fg=self.TEXT, insertbackground=self.ACCENT, relief="flat", highlightthickness=1, highlightbackground=self.BORDER, wrap="word", font=("Segoe UI", 10), padx=8, pady=6)
        self.quote_text_box.grid(row=0, column=1, sticky="ew")
        self.quote_text_box.insert("1.0", self.app.quote_text)
        self.quote_text_box.bind("<KeyRelease>", lambda _e: self._live_quote_preview())

        tk.Label(text_card, text="Author", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(8, 0))
        self.quote_author = ttk.Entry(text_card)
        self.quote_author.grid(row=1, column=1, sticky="ew", pady=(8, 0))
        self.quote_author.insert(0, self.app.quote_author)
        self.quote_author.bind("<KeyRelease>", lambda _e: self._live_quote_preview())

        self.quote_warn_lbl = tk.Label(text_card, textvariable=self.quote_warning_var, bg=self.PANEL, fg=self.WARN, font=("Segoe UI", 8), wraplength=480, justify="left")
        self.quote_warn_lbl.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        src_card = tk.Frame(content, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=12, pady=12)
        src_card.pack(fill="x", pady=(0, 10))
        src_head = tk.Frame(src_card, bg=self.PANEL)
        src_head.pack(fill="x", pady=(0, 8))
        tk.Label(src_head, text="QUOTE SOURCES (CHECK ONE OR MORE)", bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 9, "bold")).pack(side="left")
        ttk.Button(src_head, text="Edit Custom Quotes…", command=self._open_custom_quotes_dialog).pack(side="right")

        checks = tk.Frame(src_card, bg=self.PANEL)
        checks.pack(fill="x")
        checks.columnconfigure(0, weight=1)
        checks.columnconfigure(1, weight=1)
        for idx, (key, label) in enumerate(QUOTE_PROVIDERS):
            r, c = divmod(idx, 2)
            ttk.Checkbutton(checks, text=label, variable=self.quote_provider_vars[key], style="Panel.TCheckbutton", command=self._sync_quote_providers).grid(row=r, column=c, sticky="w", pady=2, padx=(0, 8))

        btn_row = tk.Frame(src_card, bg=self.PANEL)
        btn_row.pack(fill="x", pady=(10, 0))
        self.fetch_quote_btn = ttk.Button(btn_row, text="New Quote Now", style="Accent.TButton", command=self._fetch_quote)
        self.fetch_quote_btn.pack(side="left")
        ttk.Button(btn_row, text="Apply to Desktop", command=self._apply_quote_now).pack(side="left", padx=8)
        tk.Label(btn_row, text="Rotate every (s)", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(10, 6))
        ttk.Entry(btn_row, textvariable=self.quote_rotation_interval, width=7).pack(side="left")

        style_card = tk.Frame(content, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=12, pady=12)
        style_card.pack(fill="x", pady=(0, 8))
        style_card.columnconfigure(1, weight=1)
        tk.Label(style_card, text="TYPOGRAPHY & LAYOUT", bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        tk.Label(style_card, text="Preset Style", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w", pady=4)
        style_cb = ttk.Combobox(style_card, textvariable=self.quote_style, values=tuple(STYLES.keys()), state="readonly")
        style_cb.grid(row=1, column=1, sticky="ew", pady=4)
        style_cb.bind("<<ComboboxSelected>>", lambda _e: self._live_quote_preview())

        tk.Label(style_card, text="Text Color", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).grid(row=2, column=0, sticky="w", pady=4)
        self._make_color_picker(style_card).grid(row=2, column=1, sticky="w", pady=4)

        sliders = [
            ("Font Size", self.quote_font_size, 14, 140),
            ("Panel Opacity %", self.quote_bg_opacity, 0, 100),
            ("Text Width %", self.quote_width, 15, 95),
            ("Horizontal %", self.quote_hpos, 0, 100),
            ("Vertical %", self.quote_vpos, 0, 100),
        ]
        for row_idx, (label, var, mn, mx) in enumerate(sliders, start=3):
            tk.Label(style_card, text=label, bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).grid(row=row_idx, column=0, sticky="w", pady=3)
            s = tk.Scale(
                style_card,
                variable=var,
                from_=mn,
                to=mx,
                orient="horizontal",
                bg=self.PANEL,
                fg=self.TEXT,
                troughcolor=self.BG,
                activebackground=self.ACCENT,
                highlightthickness=0,
                bd=0,
                sliderrelief="flat",
                command=lambda _v: self._live_quote_preview(),
            )
            s.grid(row=row_idx, column=1, sticky="ew", pady=2)

        preview_card = tk.Frame(parent, bg="#07090d", highlightbackground=self.BORDER, highlightthickness=1)
        preview_card.grid(row=0, column=1, sticky="nsew")
        tk.Label(preview_card, text="LIVE OVERLAY PREVIEW", bg="#07090d", fg=self.ACCENT, font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        self.quote_preview = tk.Label(preview_card, text="Choose a wallpaper and enter quote text to preview.", bg="#07090d", fg=self.MUTED, justify="center", wraplength=320)
        self.quote_preview.pack(fill="both", expand=True, padx=12, pady=12)

    def _on_quote_toggle(self) -> None:
        self.app.quote_enabled = self.quote_enabled.get()
        self.app.save_settings()
        self.app.quote_wake_event.set()
        self._update_header_badges()
        self._live_quote_preview()

    def _sync_quote_providers(self) -> list[str]:
        selected = [key for key, var in self.quote_provider_vars.items() if var.get()]
        if not selected:
            selected = ["dummyjson"]
            self.quote_provider_vars["dummyjson"].set(True)
        self.app.quote_providers = selected
        self.app.quote_source = selected[0]
        self.app.save_settings()
        return selected

    def _make_color_picker(self, parent):
        frame = tk.Frame(parent, bg=self.PANEL)
        self.color_swatch = tk.Button(frame, text="  ", width=4, bg=self.quote_color.get(), activebackground=self.quote_color.get(), relief="flat", command=self._choose_color)
        self.color_swatch.pack(side="left", padx=(0, 6))
        ttk.Button(frame, text="Pick…", command=self._choose_color).pack(side="left", padx=(0, 6))
        for color in ("#ffffff", "#38bdf8", "#34d399", "#fbbf24", "#fb7185", "#c084fc", "#f1f5f9", "#111827"):
            tk.Button(frame, width=2, height=1, bg=color, activebackground=color, relief="flat", command=lambda c=color: self._set_color(c)).pack(side="left", padx=1)
        return frame

    def _set_color(self, value: str) -> None:
        self.quote_color.set(value)
        self.color_swatch.configure(bg=value, activebackground=value)
        self._live_quote_preview()

    def _choose_color(self) -> None:
        chosen = colorchooser.askcolor(color=self.quote_color.get(), title="Choose quote color")
        if chosen and chosen[1]:
            self._set_color(chosen[1])

    def _open_custom_quotes_dialog(self) -> None:
        quotes_file = self.app.paths.config / "quotes.txt"
        quotes_file.parent.mkdir(parents=True, exist_ok=True)
        if not quotes_file.exists():
            quotes_file.write_text("# One quote per line formatted as: Quote text | Author\nBuild something you'd use every day. | You\n", encoding="utf-8")

        dlg = tk.Toplevel(self.root)
        dlg.title("Custom Quotes Editor")
        dlg.geometry("620x420")
        dlg.configure(bg=self.BG)
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text="Edit your custom quotes (one per line: Quote | Author)", bg=self.BG, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(14, 8))
        editor = tk.Text(dlg, bg=self.PANEL, fg=self.TEXT, insertbackground=self.ACCENT, relief="flat", highlightthickness=1, highlightbackground=self.BORDER, font=("Consolas", 10), padx=10, pady=8)
        editor.pack(fill="both", expand=True, padx=16)
        editor.insert("1.0", quotes_file.read_text(encoding="utf-8"))

        row = ttk.Frame(dlg, padding=16)
        row.pack(fill="x")

        def save_quotes():
            quotes_file.write_text(editor.get("1.0", "end-1c") + "\n", encoding="utf-8")
            self.quote_provider_vars["custom"].set(True)
            self._sync_quote_providers()
            self.status.set("Saved custom quotes file")
            dlg.destroy()

        ttk.Button(row, text="Save Custom Quotes", style="Accent.TButton", command=save_quotes).pack(side="right")
        ttk.Button(row, text="Cancel", command=dlg.destroy).pack(side="right", padx=(0, 8))

    def _build_settings(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1)

        rot_card = tk.Frame(parent, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=18, pady=16)
        rot_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        tk.Label(rot_card, text="ROTATION & DISPLAY", bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 12))

        tk.Label(rot_card, text="Rotation Interval (seconds)", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        int_row = tk.Frame(rot_card, bg=self.PANEL)
        int_row.pack(fill="x", pady=(4, 12))
        ttk.Entry(int_row, textvariable=self.interval, width=10).pack(side="left")
        for label, secs in (("1m", 60), ("5m", 300), ("15m", 900), ("30m", 1800), ("1h", 3600)):
            ttk.Button(int_row, text=label, command=lambda s=secs: self.interval.set(str(s))).pack(side="left", padx=(6, 0))

        tk.Label(rot_card, text="Minimum Width (pixels, 0 = any)", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        w_row = tk.Frame(rot_card, bg=self.PANEL)
        w_row.pack(fill="x", pady=(4, 12))
        ttk.Entry(w_row, textvariable=self.min_width, width=10).pack(side="left")
        for label, px in (("Any", 0), ("1080p", 1920), ("1440p", 2560), ("4K", 3840)):
            ttk.Button(w_row, text=label, command=lambda v=px: self.min_width.set(str(v))).pack(side="left", padx=(6, 0))

        tk.Label(rot_card, text="Windows Fit Mode", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        ttk.Combobox(rot_card, textvariable=self.fit_mode, values=tuple(WALLPAPER_FIT_MODES.keys()), state="readonly", width=16).pack(anchor="w", pady=(4, 12))

        ttk.Checkbutton(rot_card, text="Prefer landscape wallpapers", variable=self.landscape, style="Panel.TCheckbutton").pack(anchor="w", pady=4)
        ttk.Checkbutton(rot_card, text="Pause automatic rotation", variable=self.paused, style="Panel.TCheckbutton", command=self._on_pause_check).pack(anchor="w", pady=4)
        ttk.Checkbutton(rot_card, text="Launch PrismWall when Windows starts", variable=self.startup_enabled, style="Panel.TCheckbutton", command=self._toggle_startup).pack(anchor="w", pady=4)

        ttk.Button(rot_card, text="Save Settings & Rescan", style="Accent.TButton", command=self._apply_settings).pack(anchor="w", pady=(14, 0))

        sys_card = tk.Frame(parent, bg=self.PANEL, highlightbackground=self.BORDER, highlightthickness=1, padx=18, pady=16)
        sys_card.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        tk.Label(sys_card, text="STORAGE & APP HEALTH", bg=self.PANEL, fg=self.ACCENT, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 12))

        tk.Label(sys_card, text="Render Cache (auto-capped at 3 files / 32 MB)", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        tk.Label(sys_card, textvariable=self.cache_stats_var, bg=self.PANEL, fg=self.TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(4, 10))
        ttk.Button(sys_card, text="Clear Render Cache", command=self._clear_cache_now).pack(anchor="w", pady=(0, 18))

        tk.Label(sys_card, text="Data Directory", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        tk.Label(sys_card, text=str(self.app.paths.root), bg=self.PANEL, fg=self.TEXT, font=("Segoe UI", 9), wraplength=420, justify="left").pack(anchor="w", pady=(2, 10))
        ttk.Button(sys_card, text="Open Data Folder", command=lambda: self._open_dir(self.app.paths.root)).pack(anchor="w", pady=(0, 22))

        tk.Label(sys_card, text="Global Shortcuts (work anytime)", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        tk.Label(sys_card, text="Ctrl+Alt+Right (Next) · Ctrl+Alt+Left (Prev)\nCtrl+Alt+Space (Pause/Resume) · Ctrl+Alt+Q (Quote)", bg=self.PANEL, fg=self.TEXT, font=("Consolas", 9), justify="left").pack(anchor="w", pady=(2, 16))

        ttk.Button(sys_card, text="Quit PrismWall Completely", style="Danger.TButton", command=self.quit).pack(anchor="w")

    @staticmethod
    def _open_dir(path: Path) -> None:
        if os.name == "nt" and path.exists():
            subprocess.Popen(["explorer", str(path)])

    def _toggle_startup(self) -> None:
        ok = set_startup_enabled(self.startup_enabled.get())
        if ok:
            self.status.set("Startup setting updated")
        else:
            self.startup_enabled.set(get_startup_enabled())
            self.status.set("Could not update Windows startup entry")

    def _refresh_cache_stats(self) -> None:
        files, total = self.app.render_cache_stats()
        self.cache_stats_var.set(f"{files} file(s) · {total / (1024 * 1024):.1f} MB")

    def _clear_cache_now(self) -> None:
        removed, freed = self.app.clear_render_cache()
        self._refresh_cache_stats()
        self.status.set(f"Cleared {removed} cached file(s) ({freed / (1024 * 1024):.1f} MB freed)")

    def _apply_settings(self) -> bool:
        try:
            interval = max(30, int(self.interval.get()))
            min_width = max(0, int(self.min_width.get()))
            font_size = max(14, min(160, int(self.quote_font_size.get())))
            opacity = max(0, min(100, int(self.quote_bg_opacity.get())))
            width = max(10, min(95, int(self.quote_width.get())))
            hpos = max(0, min(100, int(self.quote_hpos.get())))
            vpos = max(0, min(100, int(self.quote_vpos.get())))
            quote_rotation_interval = max(10, int(self.quote_rotation_interval.get()))
            if not self._valid_color(self.quote_color.get()):
                raise ValueError("Color must be #RRGGBB")
            providers = self._sync_quote_providers()
            self.app.interval = interval
            self.app.min_width = min_width
            self.app.landscape = self.landscape.get()
            self.app.pattern = self.pattern.get().strip()
            self.app.fit_mode = self.fit_mode.get()
            self.app.quote_enabled = self.quote_enabled.get()
            self.app.quote_text = self.quote_text_box.get("1.0", "end").strip()
            self.app.quote_author = self.quote_author.get().strip()
            self.app.quote_providers = providers
            self.app.quote_source = providers[0]
            self.app.quote_rotation_interval = quote_rotation_interval
            self.app.quote_tags = self.quote_tags.get().strip()
            self.app.quote_font_size = font_size
            self.app.quote_color = self.quote_color.get().strip()
            self.app.quote_bg_opacity = opacity
            self.app.quote_width = width
            self.app.quote_hpos = hpos
            self.app.quote_vpos = vpos
            self.app.quote_style = self.quote_style.get()
            self.app.save_settings()
            self.app.wake_event.set()
            self.app.quote_wake_event.set()
            self.app.scan()
            self._update_header_badges()
            self._refresh_library()
            self._render_quote_preview()
            self.status.set("Settings saved")
            return True
        except ValueError as exc:
            messagebox.showerror("Invalid settings", f"Check the highlighted values. {exc}")
            return False

    @staticmethod
    def _valid_color(value: str) -> bool:
        s = value.strip()
        if len(s) != 7 or not s.startswith("#"):
            return False
        try:
            int(s[1:], 16)
            return True
        except ValueError:
            return False

    def _live_quote_preview(self) -> None:
        if self._quote_preview_job:
            self.root.after_cancel(self._quote_preview_job)
        self._quote_preview_job = self.root.after(60, self._render_quote_preview)

    def _get_preview_source(self) -> Path | None:
        if self.app.current and self.app.current.exists():
            return self.app.current
        rows = self.app.catalog.list_images(self.app.ALL_SOURCES, self.app.min_width, self.app.landscape, self.app.pattern)
        return Path(rows[0]["path"]) if rows else None

    def _render_quote_preview(self) -> None:
        if not hasattr(self, "quote_preview"):
            return
        source = self._get_preview_source()
        quote_txt = self.quote_text_box.get("1.0", "end").strip()
        if source is None or not quote_txt:
            self.quote_preview.configure(image="", text="Choose a wallpaper and enter quote text to preview.")
            return
        try:
            src_key = str(source)
            if self._quote_base_cache is None or self._quote_base_cache[0] != src_key:
                with Image.open(source) as orig:
                    orig_w = orig.width
                    thumb = orig.convert("RGB")
                    thumb.thumbnail((460, 420), Image.Resampling.BILINEAR)
                    self._quote_base_cache = (src_key, thumb, orig_w)
            _, base_thumb, orig_w = self._quote_base_cache
            rendered = render_quote_image(
                base_thumb,
                quote_txt,
                self.quote_author.get().strip(),
                font_size=int(self.quote_font_size.get()),
                text_color=self.quote_color.get(),
                background_opacity=int(self.quote_bg_opacity.get()),
                width_percent=int(self.quote_width.get()),
                hpos=int(self.quote_hpos.get()),
                vpos=int(self.quote_vpos.get()),
                style=self.quote_style.get(),
                scale_width=orig_w,
            )
            self.quote_preview_photo = ImageTk.PhotoImage(rendered)
            self.quote_preview.configure(image=self.quote_preview_photo, text="")
        except Exception:
            self.quote_preview.configure(image="", text="Preview unavailable — check image and color settings.")

    def _fetch_quote(self) -> None:
        if self._apply_settings():
            self.quote_warning_var.set("")
            self.app.fetch_quote()

    def _apply_quote_now(self) -> None:
        if self._apply_settings():
            self.app.apply_current_async()

    def _refresh_folders(self) -> None:
        self.folders.delete(0, tk.END)
        for folder in self.app.folders:
            self.folders.insert(tk.END, str(folder))

    def _library_rows(self):
        src = self.source_filter.get()
        sources = self.app.ALL_SOURCES if src == "all" else [src]
        if self.favorites_only.get():
            rows = self.app.catalog.favorites()
            if src != "all":
                rows = [r for r in rows if r["source"] == src]
            pat = self.pattern.get().strip().lower()
            if pat:
                rows = [r for r in rows if pat in r["path"].lower()]
            return rows
        return self.app.catalog.list_images(sources, self.app.min_width, self.app.landscape, self.pattern.get().strip())

    def _refresh_library(self) -> None:
        if not hasattr(self, "lib_grid"):
            return
        stats = self.app.catalog.stats()
        self.library_stats_var.set(f"{stats['total']} wallpapers · {stats['favorites']} favorites")

        for child in self.lib_grid.winfo_children():
            child.destroy()
        self._library_cards.clear()
        self._library_thumb_labels.clear()

        rows = self._library_rows()[:90]
        if not rows:
            tk.Label(self.lib_grid, text="No matching wallpapers.\nAdd a folder on the left or fetch from Online Sources.", bg=self.BG, fg=self.MUTED, font=("Segoe UI", 11), justify="center", pady=60).pack(expand=True)
            return

        for c in range(3):
            self.lib_grid.columnconfigure(c, weight=1, uniform="libcol")

        to_load: list[Path] = []
        for idx, row in enumerate(rows):
            r_idx, c_idx = divmod(idx, 3)
            p = Path(row["path"])
            p_str = str(p)
            is_selected = self._selected_library_path and str(self._selected_library_path) == p_str
            border_color = self.ACCENT if is_selected else self.BORDER

            card = tk.Frame(self.lib_grid, bg=self.PANEL, highlightbackground=border_color, highlightthickness=2 if is_selected else 1, padx=8, pady=8, cursor="hand2")
            card.grid(row=r_idx, column=c_idx, sticky="nsew", padx=5, pady=5)
            self._library_cards[p_str] = card

            thumb_lbl = tk.Label(card, text="Loading…", bg="#07090d", fg=self.MUTED, height=7)
            thumb_lbl.pack(fill="x")
            self._library_thumb_labels[p_str] = thumb_lbl

            if p_str in self._thumb_cache:
                thumb_lbl.configure(image=self._thumb_cache[p_str], text="", height=0)
            else:
                to_load.append(p)

            star = "★ " if row["favorite"] else ""
            title = row["title"] or p.name
            if len(title) > 28:
                title = title[:25] + "…"
            title_lbl = tk.Label(card, text=f"{star}{title}", bg=self.PANEL, fg=self.TEXT, font=("Segoe UI", 9, "bold"), anchor="w")
            title_lbl.pack(fill="x", pady=(6, 1))
            meta_lbl = tk.Label(card, text=f"{row['source'].upper()} · {row['width']}×{row['height']}", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8), anchor="w")
            meta_lbl.pack(fill="x")

            for w in (card, thumb_lbl, title_lbl, meta_lbl):
                w.bind("<Button-1>", lambda _e, path=p: self._select_library_item(path))
                w.bind("<Double-Button-1>", lambda _e, path=p: self.app.apply_async(path))

        if to_load:
            self._enqueue_thumbnails(to_load)

    def _enqueue_thumbnails(self, paths: list[Path]) -> None:
        batch = []
        with self._thumb_executor_lock:
            for p in paths:
                key = str(p)
                if key not in self._thumb_cache and key not in self._thumb_pending:
                    self._thumb_pending.add(key)
                    batch.append(p)
        if not batch:
            return

        def worker():
            for p in batch:
                try:
                    if not p.is_file():
                        continue
                    with Image.open(p) as img:
                        thumb = ImageOps.fit(img.convert("RGB"), (240, 135), Image.Resampling.BILINEAR)
                    self._thumb_queue.put((str(p), thumb))
                except Exception:
                    pass
                finally:
                    with self._thumb_executor_lock:
                        self._thumb_pending.discard(str(p))

        threading.Thread(target=worker, name="thumb-loader", daemon=True).start()

    def _select_library_item(self, path: Path) -> None:
        prev = str(self._selected_library_path) if self._selected_library_path else ""
        if prev in self._library_cards:
            self._library_cards[prev].configure(highlightbackground=self.BORDER, highlightthickness=1)
        self._selected_library_path = path
        key = str(path)
        if key in self._library_cards:
            self._library_cards[key].configure(highlightbackground=self.ACCENT, highlightthickness=2)
        self.sel_info_var.set(f"Selected: {path.name}")

    def _apply_selected_library(self) -> None:
        if self._selected_library_path and self._selected_library_path.exists():
            self.app.apply_async(self._selected_library_path)

    def _favorite_selected_library(self) -> None:
        if self._selected_library_path and self._selected_library_path.exists():
            self.app.favorite(self._selected_library_path)

    def _reveal_selected_library(self) -> None:
        if self._selected_library_path and self._selected_library_path.exists():
            self._reveal_path(self._selected_library_path)

    def _delete_selected_library(self) -> None:
        if self._selected_library_path:
            self.app.delete_wallpaper(self._selected_library_path)
            self._selected_library_path = None
            self.sel_info_var.set("Removed")

    def _refresh_history(self) -> None:
        if not hasattr(self, "recent_frame"):
            return
        for child in self.recent_frame.winfo_children():
            child.destroy()
        self._recent_thumbs.clear()
        self._recent_labels.clear()
        rows = self.app.catalog.history(6)
        seen: set[str] = set()
        to_load: list[Path] = []
        col = 0
        for row in rows:
            p = Path(row[0])
            key = str(p)
            if key in seen or not p.is_file():
                continue
            seen.add(key)
            btn = tk.Label(self.recent_frame, text="…", width=14, height=4, bg=self.BG, fg=self.MUTED, highlightbackground=self.BORDER, highlightthickness=1, cursor="hand2")
            btn.grid(row=col // 3, column=col % 3, padx=4, pady=4)
            btn.bind("<Button-1>", lambda _e, path=p: self.app.apply_async(path))
            self._recent_labels[key] = btn
            if key in self._thumb_cache:
                btn.configure(image=self._thumb_cache[key], text="", width=110, height=62)
            else:
                to_load.append(p)
            col += 1
        if to_load:
            self._enqueue_thumbnails(to_load)
        if col == 0:
            tk.Label(self.recent_frame, text="No wallpaper history yet.", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")

    def _add_feed_thumb(self, path: Path) -> None:
        if not hasattr(self, "feed_strip") or not path.is_file():
            return
        try:
            if self.feed_placeholder.winfo_ismapped():
                self.feed_placeholder.pack_forget()
            with Image.open(path) as img:
                thumb = ImageOps.fit(img.convert("RGB"), (128, 74), Image.Resampling.BILINEAR)
            photo = ImageTk.PhotoImage(thumb)
            self._feed_thumbs.append(photo)
            lbl = tk.Label(self.feed_strip, image=photo, bg=self.BG, highlightbackground=self.ACCENT, highlightthickness=1, cursor="hand2")
            lbl.pack(side="left", padx=4)
            lbl.bind("<Button-1>", lambda _e, p=path: self.app.apply_async(p))
            if len(self._feed_thumbs) > 7:
                children = self.feed_strip.winfo_children()
                if children:
                    children[0].destroy()
                self._feed_thumbs.pop(0)
        except Exception:
            pass

    def _add_folder(self) -> None:
        selected = filedialog.askdirectory(title="Choose a wallpaper folder")
        if selected:
            self.app.add_folder(Path(selected))
            self._refresh_folders()
            self._refresh_library()

    def _remove_folder(self) -> None:
        choice = self.folders.curselection()
        if choice:
            self.app.remove_folder(self.app.folders[choice[0]])
            self._refresh_folders()
            self._refresh_library()

    def _update_now(self, path: str) -> None:
        p = Path(path)
        if not p.exists():
            return
        row = self.app.catalog.image(str(p))
        source = row["source"] if row else "local"
        title = (row["title"] if row else "") or p.name
        origin = (row["origin_url"] if row else "") or "Local file"
        is_fav = bool(row["favorite"]) if row else False
        self.now_title.configure(text=title)
        self.now_meta.configure(text=f"{source.upper()}  ·  {p.name}\n{origin}")
        self.now_fav_btn.configure(text="★ Favorited" if is_fav else "☆ Favorite")
        self._select_library_item(p)
        self._refresh_history()
        self._refresh_cache_stats()

        self._hero_gen += 1
        gen = self._hero_gen
        q_enabled = self.app.quote_enabled and bool(self.app.quote_text.strip())
        q_params = (
            self.app.quote_text,
            self.app.quote_author,
            self.app.quote_font_size,
            self.app.quote_color,
            self.app.quote_bg_opacity,
            self.app.quote_width,
            self.app.quote_hpos,
            self.app.quote_vpos,
            self.app.quote_style,
        )

        def load_hero():
            try:
                size_mb = p.stat().st_size / (1024 * 1024)
                with Image.open(p) as orig:
                    orig_w, orig_h = orig.width, orig.height
                    preview = orig.convert("RGB")
                    preview.thumbnail((820, 560), Image.Resampling.BILINEAR)
                    if q_enabled:
                        preview = render_quote_image(
                            preview,
                            q_params[0],
                            q_params[1],
                            font_size=q_params[2],
                            text_color=q_params[3],
                            background_opacity=q_params[4],
                            width_percent=q_params[5],
                            hpos=q_params[6],
                            vpos=q_params[7],
                            style=q_params[8],
                            scale_width=orig_w,
                        )
                self._hero_queue.put((gen, p, preview, orig_w, orig_h, size_mb))
            except Exception:
                pass

        threading.Thread(target=load_hero, name="hero-preview", daemon=True).start()

    def _log_source(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.source_log.insert(0, f"[{stamp}]  {text}")
        if self.source_log.size() > 60:
            self.source_log.delete(60, tk.END)

    def _drain_events(self) -> None:
        try:
            while True:
                kind, value = self.app.events.get_nowait()
                if kind == "current":
                    self._update_now(str(value))
                    self._render_quote_preview()
                elif kind == "quote":
                    info = value if isinstance(value, dict) else {}
                    self.quote_text_box.delete("1.0", "end")
                    self.quote_text_box.insert("1.0", self.app.quote_text)
                    self.quote_author.delete(0, "end")
                    self.quote_author.insert(0, self.app.quote_author)
                    self.quote_badge_var.set(f"Source: {info.get('source', self.app.quote_last_source or 'Ready')}")
                    self.quote_warning_var.set(info.get("warning", ""))
                    self._render_quote_preview()
                elif kind == "quote_busy":
                    busy = bool(value)
                    self.fetch_quote_btn.configure(state="disabled" if busy else "normal", text="Fetching…" if busy else "New Quote Now")
                elif kind == "source_start":
                    info = value if isinstance(value, dict) else {}
                    w = self._source_widgets.get(info.get("source", ""))
                    if w:
                        w["fetch"].configure(state="disabled", text="Fetching…")
                        w["cancel"].configure(state="normal")
                        w["progress"].configure(value=0)
                        w["status"].configure(text="Connecting…", fg=self.ACCENT)
                    self._log_source(f"Started {info.get('label', 'source')}…")
                elif kind == "source_progress":
                    info = value if isinstance(value, dict) else {}
                    done = int(info.get("done", 0))
                    total = max(1, int(info.get("total", 1)))
                    pct = int(done * 100 / total)
                    w = self._source_widgets.get(info.get("source", ""))
                    if w:
                        w["progress"].configure(value=pct)
                        w["status"].configure(text=f"{done} / {total} · +{info.get('added', 0)}", fg=self.ACCENT)
                    self.status.set(f"{info.get('label', 'Source')}: {done}/{total} ({info.get('added', 0)} new, {info.get('skipped', 0)} existing)")
                    if info.get("path"):
                        self._add_feed_thumb(Path(str(info["path"])))
                elif kind == "source_complete":
                    info = value if isinstance(value, dict) else {}
                    w = self._source_widgets.get(info.get("source", ""))
                    added = info.get("added", 0)
                    skipped = info.get("skipped", 0)
                    cancelled = info.get("cancelled", False)
                    summary = f"{'Cancelled' if cancelled else 'Done'} · +{added} added · {skipped} skipped"
                    if w:
                        w["fetch"].configure(state="normal", text="Fetch Wallpapers")
                        w["cancel"].configure(state="disabled")
                        w["progress"].configure(value=100 if not cancelled else 0)
                        w["status"].configure(text=summary, fg=self.WARN if cancelled else self.GREEN)
                    self._refresh_library()
                    self._refresh_history()
                    self.status.set(f"{info.get('label', 'Source')}: {summary}")
                    self._log_source(f"{info.get('label', 'Source')} — {summary}")
                    self.status_dot.configure(fg=self.GREEN)
                elif kind == "source_error":
                    info = value if isinstance(value, dict) else {}
                    w = self._source_widgets.get(info.get("source", ""))
                    if w:
                        w["fetch"].configure(state="normal", text="Fetch Wallpapers")
                        w["cancel"].configure(state="disabled")
                        w["progress"].configure(value=0)
                        w["status"].configure(text="Failed", fg=self.ERR)
                    self._log_source(f"Error ({info.get('label', 'source')}): {info.get('error', '')}")
                elif kind in ("favorite_changed", "library_changed", "scan_complete"):
                    self._refresh_library()
                    if kind != "scan_complete" and self.app.current:
                        self._update_now(str(self.app.current))
                elif kind == "error":
                    self.status.set(str(value))
                    self.status_dot.configure(fg=self.ERR)
                    self._log_source(f"Error: {value}")
                elif kind == "state":
                    self.paused.set(bool(value))
                    self._update_header_badges()
                else:
                    self.status.set(str(value))
                    self.status_dot.configure(fg=self.GREEN)
        except queue.Empty:
            pass

        # Drain hero preview updates
        try:
            while True:
                gen, p, preview, orig_w, orig_h, size_mb = self._hero_queue.get_nowait()
                if gen == self._hero_gen:
                    self.preview_photo = ImageTk.PhotoImage(preview)
                    self.preview_label.configure(image=self.preview_photo, text="")
                    row = self.app.catalog.image(str(p))
                    source = row["source"] if row else "local"
                    origin = (row["origin_url"] if row else "") or "Local file"
                    self.now_meta.configure(text=f"{source.upper()}  ·  {orig_w}×{orig_h}  ·  {size_mb:.1f} MB\n{p.name}\n{origin}")
        except queue.Empty:
            pass

        # Drain ready library & recent thumbnails onto cards
        try:
            loaded = 0
            while loaded < 24:
                key, pil_thumb = self._thumb_queue.get_nowait()
                photo = ImageTk.PhotoImage(pil_thumb)
                self._thumb_cache[key] = photo
                if len(self._thumb_cache) > 160:
                    self._thumb_cache.popitem(last=False)
                lbl = self._library_thumb_labels.get(key)
                if lbl and lbl.winfo_exists():
                    lbl.configure(image=photo, text="", height=0)
                rlbl = self._recent_labels.get(key)
                if rlbl and rlbl.winfo_exists():
                    rlbl.configure(image=photo, text="", width=110, height=62)
                loaded += 1
        except queue.Empty:
            pass

        self.root.after(60, self._drain_events)

    def _handle_command(self, command: str | None) -> None:
        if command == "show":
            self.show()
        elif command == "next":
            self.app.next_async()
        elif command == "previous":
            self.app.previous_async()
        elif command == "pause":
            self.app.set_paused(True)
            self.paused.set(True)
            self._update_header_badges()
        elif command == "resume":
            self.app.set_paused(False)
            self.paused.set(False)
            self._update_header_badges()
        elif command == "quit":
            self.quit()

    def hide(self) -> None:
        self.root.withdraw()
        self.status.set("Minimized to system tray · Ctrl+Alt+Right/Left works anywhere")

    def show(self) -> None:
        if self._mini_win and self._mini_win.winfo_exists():
            self._mini_win.withdraw()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def quit(self) -> None:
        self.tray.stop()
        self.ipc.close()
        if self._mini_win and self._mini_win.winfo_exists():
            self._mini_win.destroy()
        self.root.destroy()

    def run(self) -> None:
        self.app.start()
        if self.app.current:
            self._update_now(str(self.app.current))
        self._render_quote_preview()
        self.root.mainloop()
