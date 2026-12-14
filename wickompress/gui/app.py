"""The WicKompress desktop UI.

A single-window instrument panel with sidebar navigation.  It shares the exact
same core as the CLI.  Views: Compress, Platforms, Benchmark, Compare, Stats,
Watch, History and Presets.  Optional extras: drag-and-drop (tkinterdnd2) and
system tray / notifications (pystray).
"""

from __future__ import annotations

import importlib.util
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

from .. import __version__
from ..core import history as run_history
from ..core import sharecode
from ..core.backends import capabilities
from ..core.benchmark import benchmark, render_text as render_bench
from ..core.compare import compare_images, make_diff_image
from ..core.config import (
    all_presets,
    config_path,
    delete_preset,
    load_config,
    save_config,
    save_preset,
)
from ..core.detector import detect
from ..core.models import MODES, CompressionResult
from ..core.naming import CONFLICT_POLICIES, VARIABLES
from ..core.pipeline import compress_batch
from ..core.platforms import check_file, get_platform
from ..core.report import render_details, summary
from ..core.stats import compute_stats
from ..core.utils import human_size, parse_size
from ..core.watcher import watch as watch_folder
from ..core.webhook import (
    DESTINATION_KINDS, destination_kind, is_webhook_url,
    mask_destination, send_to_destination,
)
from .desktop import DesktopIntegration, TRAY_AVAILABLE
from .theme import (
    P, BarChart, Button, Card, Chip, DayChart, EmptyState, Progress, StatCard,
    fonts, glyph, rounded_rect, setup_styles, toggle_theme,
)

try:  # optional drag-and-drop
    from tkinterdnd2 import DND_FILES, TkinterDnD  # type: ignore

    DND_AVAILABLE = True
except Exception:  # pragma: no cover - platform dependent
    DND_AVAILABLE = False

try:  # optional image preview
    from PIL import Image, ImageOps, ImageTk  # type: ignore

    PREVIEW_AVAILABLE = True
except Exception:  # pragma: no cover - optional dependency
    Image = ImageOps = ImageTk = None  # type: ignore[assignment]
    PREVIEW_AVAILABLE = False


def _beep() -> None:
    try:
        import winsound  # type: ignore

        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass


class NavButton(tk.Canvas):
    """Sidebar navigation item with an active rail indicator."""

    NAV_ICONS = {
        "compress": "compress", "platforms": "platforms", "benchmark": "benchmark",
        "compare": "compare", "stats": "stats", "watch": "watch",
        "history": "history", "presets": "presets",
    }

    def __init__(self, master: tk.Misc, key: str, label: str,
                 command: Callable[[], None], width: int = 196) -> None:
        super().__init__(master, width=width, height=42, bg=P.BG, bd=0,
                         highlightthickness=0, cursor="hand2")
        self._key, self._label, self._command = key, label, command
        self._active, self._hover = False, False
        self._icon: tk.Canvas | None = None
        self.configure(takefocus=True, highlightthickness=0)
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._hover_change(True))
        self.bind("<Leave>", lambda e: self._hover_change(False))
        self.bind("<Button-1>", lambda e: self._command())
        self.bind("<Return>", lambda e: self._command())
        self.bind("<space>", lambda e: self._command())
        self.bind("<FocusIn>", lambda e: self._draw())
        self.bind("<FocusOut>", lambda e: self._draw())
        self._draw()

    def _hover_change(self, value: bool) -> None:
        self._hover = value
        self._draw()

    def set_active(self, value: bool) -> None:
        self._active = value
        self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4:
            return
        self.delete("all")
        fill = P.PANEL if self._active else (P.HOVER if self._hover else "transparent")
        if fill != "transparent":
            rounded_rect(self, 2, 2, w - 4, h - 2, 9, fill=fill, outline=fill)
        if self._active:
            self.create_rectangle(0, 8, 4, h - 8, fill=P.SIGNAL, outline="")
        if self._icon is not None:
            self._icon.destroy()
        self._icon = glyph(
            self, self.NAV_ICONS.get(self._key, "compress"), size=19,
            color=P.SIGNAL if self._active else P.MUTED,
            bg=fill if fill != "transparent" else P.BG,
        )
        self.create_window(14, h / 2, window=self._icon, anchor="w")
        self.create_text(44, h / 2, text=self._label, anchor="w",
                         font=fonts(self)["body" if self._active else "small"],
                         fill=P.TEXT if self._active else P.MUTED)


class WicKompressApp(ttk.Frame):
    NAV = (
        ("compress", "Compress"),
        ("platforms", "Platforms"),
        ("benchmark", "Benchmark lab"),
        ("compare", "Quality compare"),
        ("stats", "Statistics"),
        ("watch", "Watch folder"),
        ("history", "History"),
        ("presets", "Presets"),
    )

    def __init__(self, master: tk.Tk, snapshot: dict[str, Any] | None = None) -> None:
        super().__init__(master, style="App.TFrame")
        self.master = master
        self.pack(fill="both", expand=True)
        setup_styles(master)

        snapshot = snapshot or {}
        self.config = snapshot.get("config") or load_config()
        self.desktop: DesktopIntegration = snapshot.get("desktop") or DesktopIntegration()
        self.paths: list[Path] = list(snapshot.get("paths", []))
        self.results: list[CompressionResult] = list(snapshot.get("results", []))
        self.queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False
        self.bench_busy = False
        self._alive = True
        self.watch_stop: threading.Event | None = None
        self.watch_thread: threading.Thread | None = None
        self.compress_stop: threading.Event | None = None
        self.compress_pause: threading.Event | None = None
        self._filter = snapshot.get("filter", "All")
        self._history_filter = snapshot.get("history_filter", "All")
        self._current_view = snapshot.get("view", "compress")
        self._status_color = P.MINT
        self._compare_data: dict[str, Any] = {}
        self._values = snapshot.get("values", {})
        # UX state: queue drag-reordering, image preview and per-file retry.
        self._drag_item: str | None = None
        self._preview_image: Any = None  # keep a reference so Tk will not GC it
        self._retry_target: int | None = None
        self._help_tooltip: str | None = None

        self._build_shell()
        for build in (
            self._build_compress_view, self._build_platforms_view,
            self._build_benchmark_view, self._build_compare_view,
            self._build_stats_view, self._build_watch_view,
            self._build_history_view, self._build_presets_view,
        ):
            build()
        self._restore_values()
        self._bind_shortcuts()
        self._setup_dnd()
        self._show_view(self._current_view)
        self._refresh_status()
        self._log(f"WicKompress {__version__} ready.")
        if not capabilities()["ffmpeg"]:
            self._log("ffmpeg is unavailable - video and audio compression is disabled.")
        if TRAY_AVAILABLE:
            self.desktop.start(master, on_quit=self._quit_app)
        # A first-run setup wizard is friendly but must never block automation:
        # only offer it when the main window is actually viewable.
        # Offer the wizard when the window is first mapped rather than via a
        # timer: no pending "after" script can outlive the window in tests.
        self._wizard_checked = False
        self.master.bind("<Map>", self._on_root_map, add="+")

    def _on_root_map(self, event: Any = None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.master:
            return
        if self._wizard_checked:
            return
        self._wizard_checked = True
        self._maybe_show_wizard()

    # ------------------------------------------------------------------ shell
    def _build_shell(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._build_header()
        self._build_rail()
        self._build_statusbar()

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=P.BG, height=68)
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.pack_propagate(False)
        tk.Frame(header, bg=P.LINE, height=1).pack(side="bottom", fill="x")

        brand = tk.Frame(header, bg=P.BG)
        brand.pack(side="left", padx=(22, 0))
        glyph(brand, "logo", size=34).pack(side="left", padx=(0, 12))
        text = tk.Frame(brand, bg=P.BG)
        text.pack(side="left")
        tk.Label(text, text="WicKompress", bg=P.BG, fg=P.TEXT,
                 font=fonts(self)["title"]).pack(anchor="w")
        tk.Label(text, text="Lossless-first compression, anywhere",
                 bg=P.BG, fg=P.MUTED, font=fonts(self)["small"]).pack(anchor="w")

        right = tk.Frame(header, bg=P.BG)
        right.pack(side="right", padx=22)
        self.header_status = tk.Frame(right, bg=P.PANEL, highlightbackground=P.LINE,
                                      highlightthickness=1)
        self.header_status.pack(side="left")
        self.status_dot = tk.Canvas(self.header_status, width=10, height=10,
                                    bg=P.PANEL, bd=0, highlightthickness=0)
        self.status_dot.pack(side="left", padx=(12, 6), pady=8)
        self.status_label = tk.Label(self.header_status, text="Ready", bg=P.PANEL,
                                     fg=P.TEXT, font=fonts(self)["small"])
        self.status_label.pack(side="right", padx=(0, 12))
        self._draw_status_dot()
        Button(right, "\u263d" if self.config.get("theme", "dark") == "dark" else "\u2600",
               command=self._toggle_theme, kind="ghost", width=36, bg=P.BG,
               font_key="symbol").pack(side="left", padx=(10, 0))
        if TRAY_AVAILABLE:
            Button(right, "Hide", command=self._hide_to_tray, kind="ghost",
                   height=32, bg=P.BG).pack(side="left", padx=(4, 0))
        Button(right, "Check", command=self._run_doctor, kind="ghost",
               height=32, bg=P.BG).pack(side="left", padx=(4, 0))
        Button(right, "?", command=self._about, kind="ghost", width=34,
               bg=P.BG).pack(side="left", padx=(6, 0))

    def _build_rail(self) -> None:
        rail = tk.Frame(self, bg=P.BG, width=222)
        rail.grid(row=1, column=0, sticky="ns")
        rail.grid_propagate(False)
        tk.Frame(rail, bg=P.LINE, width=1).pack(side="right", fill="y")

        tk.Label(rail, text="WORKSPACE", bg=P.BG, fg=P.FAINT,
                 font=fonts(self)["tiny"]).pack(anchor="w", padx=22, pady=(18, 8))
        self.nav_items: dict[str, NavButton] = {}
        for key, label in self.NAV:
            if key in ("benchmark", "stats"):
                tk.Label(rail, text="TOOLS" if key == "benchmark" else "INSIGHTS",
                         bg=P.BG, fg=P.FAINT,
                         font=fonts(self)["tiny"]).pack(anchor="w", padx=22, pady=(14, 6))
            item = NavButton(rail, key, label, lambda k=key: self._show_view(k), width=198)
            item.pack(padx=12, pady=1)
            self.nav_items[key] = item

        foot = tk.Frame(rail, bg=P.BG)
        foot.pack(side="bottom", fill="x", padx=18, pady=16)
        tk.Frame(foot, bg=P.LINE, height=1).pack(fill="x", pady=(0, 10))
        tk.Label(foot, text=f"version {__version__}", bg=P.BG, fg=P.FAINT,
                 font=fonts(self)["tiny"]).pack(anchor="w")
        tk.Label(foot, text="local & private - no cloud", bg=P.BG, fg=P.FAINT,
                 font=fonts(self)["tiny"]).pack(anchor="w", pady=(3, 0))

        self.content = tk.Frame(self, bg=P.BG)
        self.content.grid(row=1, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.views: dict[str, tk.Frame] = {}

    def _build_statusbar(self) -> None:
        bar = tk.Frame(self, bg=P.BG, height=30)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew")
        bar.pack_propagate(False)
        tk.Frame(bar, bg=P.LINE, height=1).pack(side="top", fill="x")
        caps = capabilities()
        extras = [("pdf", importlib.util.find_spec("pypdf") is not None)]
        for label, ok in (
            ("ffmpeg", bool(caps["ffmpeg"])), ("images", caps["image_ready"]),
            ("drag & drop", DND_AVAILABLE), ("tray", TRAY_AVAILABLE), *extras,
        ):
            dot = tk.Canvas(bar, width=8, height=8, bg=P.BG, bd=0, highlightthickness=0)
            dot.pack(side="left", padx=(14, 4))
            dot.create_oval(1, 1, 7, 7, fill=P.MINT if ok else P.AMBER, outline="")
            tk.Label(bar, text=label, bg=P.BG, fg=P.MUTED,
                     font=fonts(self)["tiny"]).pack(side="left", padx=(0, 10))
        tk.Label(bar, text=config_path(), bg=P.BG, fg=P.FAINT,
                 font=fonts(self)["tiny"]).pack(side="right", padx=18)

    def _new_view(self, key: str) -> tk.Frame:
        view = tk.Frame(self.content, bg=P.BG)
        view.grid(row=0, column=0, sticky="nsew")
        view.columnconfigure(0, weight=1)
        self.views[key] = view
        return view

    @staticmethod
    def _stack(upper: tk.Misc, lower: tk.Misc) -> None:
        """Stack one widget above another (Canvas-safe in Tk 9)."""
        try:
            upper.tk.call("raise", upper._w, lower._w)
        except tk.TclError:
            pass

    def _show_view(self, key: str) -> None:
        view = self.views.get(key)
        if view:
            view.lift()
        self._current_view = key
        for name, item in self.nav_items.items():
            item.set_active(name == key)
        if key == "history":
            self._refresh_history()
        elif key == "stats":
            self._refresh_stats()
        elif key == "platforms":
            self._refresh_platforms()

    # ----------------------------------------------------------- compress view
    def _build_compress_view(self) -> None:
        view = self._new_view("compress")
        for row, weight in enumerate((0, 0, 0, 1, 0, 1)):
            view.rowconfigure(row, weight=weight)

        self._build_settings_card(view)
        self._build_options_card(view)
        self._build_output_card(view)
        self._build_files_card(view)
        self._build_action_bar(view)
        self._build_results_card(view)

    def _field(self, parent: tk.Misc, label: str, widget: tk.Misc) -> tk.Frame:
        frame = tk.Frame(parent, bg=P.PANEL)
        tk.Label(frame, text=label, bg=P.PANEL, fg=P.MUTED,
                 font=fonts(self)["small"]).pack(anchor="w", pady=(0, 5))
        widget.pack(in_=frame, fill="x")
        return frame

    def _build_settings_card(self, view: tk.Frame) -> None:
        card = Card(view, "Compression", "what to produce")
        card.grid(row=0, column=0, sticky="ew", pady=(18, 10), padx=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")

        self.platform_var = tk.StringVar(value=self.config.get("default_platform", "discord"))
        platform = ttk.Combobox(row, textvariable=self.platform_var, state="readonly",
                                values=[""] + sorted(self._platform_keys()), width=16)
        platform.bind("<<ComboboxSelected>>", self._on_platform)
        self._field(row, "Platform", platform).pack(side="left", padx=(0, 12))

        self.preset_var = tk.StringVar(value=self.config.get("default_preset", "discord"))
        preset = ttk.Combobox(row, textvariable=self.preset_var, state="readonly",
                              values=sorted(all_presets(self.config)), width=16)
        self._preset_combo = preset
        self._field(row, "Preset", preset).pack(side="left", padx=(0, 12))

        self.target_var = tk.StringVar()
        target = ttk.Entry(row, textvariable=self.target_var, width=12)
        self._field(row, "Target size", target).pack(side="left", padx=(0, 12))

        self.mode_var = tk.StringVar(value="auto")
        mode = ttk.Combobox(row, textvariable=self.mode_var, state="readonly",
                            values=list(MODES), width=11)
        self._field(row, "Mode", mode).pack(side="left")

        out_row = tk.Frame(card.body, bg=P.PANEL)
        out_row.pack(fill="x", pady=(14, 0))
        self.out_var = tk.StringVar(value=self.config.get("output_dir", ""))
        out = ttk.Entry(out_row, textvariable=self.out_var)
        out.pack(side="left", fill="x", expand=True)
        Button(out_row, "Browse", command=self._browse_out, height=32,
               width=78, bg=P.PANEL).pack(side="left", padx=(8, 0))
        preset.bind("<<ComboboxSelected>>", self._on_preset)
        self._on_preset()

    def _build_options_card(self, view: tk.Frame) -> None:
        card = Card(view)
        card.grid(row=1, column=0, sticky="ew", pady=(0, 10), padx=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")
        self.chips: dict[str, Chip] = {}
        for key, label in (
            ("recursive", "Include subfolders"),
            ("strip", "Strip metadata"),
            ("split", "Split if too large"),
            ("dry", "Dry run"),
            ("sound", "Sound on finish"),
            ("notify", "Notifications"),
        ):
            chip = Chip(row, label, value=(key in ("sound", "notify")), bg=P.PANEL)
            chip.pack(side="left", padx=(0, 8))
            self.chips[key] = chip
        self.chips["notify"].set(bool(self.config.get("notifications", True)))
        self.webhook_chip = Chip(row, "Send to Discord", bg=P.PANEL,
                                 command=self._toggle_webhook)
        self.webhook_chip.pack(side="left")

        self.webhook_row = tk.Frame(card.body, bg=P.PANEL)
        self.webhook_var = tk.StringVar()
        ttk.Label(self.webhook_row, text="Webhook", background=P.PANEL,
                  foreground=P.MUTED, font=fonts(self)["small"]).pack(side="left", padx=(0, 8))
        ttk.Entry(self.webhook_row, textvariable=self.webhook_var,
                  show="\u2022").pack(side="left", fill="x", expand=True)
        self._toggle_webhook()

        tuning = tk.Frame(card.body, bg=P.PANEL)
        tuning.pack(fill="x", pady=(10, 0))
        self.jobs_var = tk.StringVar(value=str(self.config.get("jobs", 1)))
        jobs = ttk.Combobox(tuning, textvariable=self.jobs_var, state="readonly",
                            values=["1", "2", "4", "8", "16"], width=5)
        self._field(tuning, "Parallel jobs", jobs).pack(side="left", padx=(0, 14))
        self.dest_kind_var = tk.StringVar(
            value=self.config.get("destination_kind", "discord"))
        kind = ttk.Combobox(tuning, textvariable=self.dest_kind_var, state="readonly",
                            values=list(DESTINATION_KINDS), width=10)
        self._field(tuning, "Send via", kind).pack(side="left", padx=(0, 14))
        self.chat_id_var = tk.StringVar()
        self._field(tuning, "Telegram chat ID",
                    ttk.Entry(tuning, textvariable=self.chat_id_var, width=16)).pack(side="left")

    def _build_output_card(self, view: tk.Frame) -> None:
        card = Card(view, "Output naming", "templates and conflict handling")
        card.grid(row=2, column=0, sticky="ew", pady=(0, 10), padx=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")
        self.template_var = tk.StringVar(value=self.config.get("output_template", ""))
        template = ttk.Entry(row, textvariable=self.template_var)
        self._field(row, "Filename template", template).pack(side="left", fill="x",
                                                              expand=True, padx=(0, 12))
        Button(row, "Variables", self._show_variables, height=32, bg=P.PANEL).pack(
            side="left", padx=(0, 8))
        self.conflict_var = tk.StringVar(
            value=self.config.get("conflict_policy", "unique"))
        conflict = ttk.Combobox(row, textvariable=self.conflict_var, state="readonly",
                                values=list(CONFLICT_POLICIES), width=11)
        self._field(row, "If file exists", conflict).pack(side="left")

    def _build_files_card(self, view: tk.Frame) -> None:
        card = Card(view, "Input files")
        card.grid(row=3, column=0, sticky="nsew", pady=(0, 10), padx=18)
        toolbar = tk.Frame(card.header, bg=P.PANEL)
        toolbar.pack(side="right")
        for label, command, kind in (
            ("Add files", self._add_files, "secondary"),
            ("Folder", self._add_folder, "secondary"),
            ("Pack", self._pack_folder, "secondary"),
            ("Inspect", self._inspect_selected, "secondary"),
            ("Sheet", self._make_contact_sheet, "secondary"),
            ("Remove", self._remove_selected, "secondary"),
            ("Clear", self._clear_files, "ghost"),
        ):
            Button(toolbar, label, command, kind=kind, height=30,
                   font_key="small", bg=P.PANEL).pack(side="left", padx=(6, 0))

        self.file_count = tk.Label(card.header, text="0 files", bg=P.PANEL,
                                   fg=P.FAINT, font=fonts(self)["small"])
        self.file_count.pack(side="right")

        holder = tk.Frame(card.body, bg=P.PANEL)
        holder.pack(fill="both", expand=True)
        holder.columnconfigure(0, weight=1)
        holder.columnconfigure(1, weight=0, minsize=196)
        holder.rowconfigure(0, weight=1)
        self.file_tree = ttk.Treeview(holder, columns=("file", "size", "type"),
                                      show="headings", selectmode="extended",
                                      takefocus=True)
        for col, text, width in (("file", "File", 440), ("size", "Size", 100),
                                 ("type", "Type", 100)):
            self.file_tree.heading(col, text=text)
            self.file_tree.column(col, width=width, anchor="w")
        self.file_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.file_tree.yview)
        scroll.grid(row=1, column=0, sticky="ns")
        self.file_tree.configure(yscrollcommand=scroll.set)
        self.files_empty = EmptyState(
            holder, icon="compress", title="No files yet",
            subtitle="Add files or drop them anywhere on this window.", width=440)
        self.files_empty.grid(row=0, column=0, sticky="nsew")

        # Compact image-inspection pane: clicking a file shows a thumbnail and
        # quick facts. It degrades gracefully to text when Pillow is absent.
        preview = tk.Frame(holder, bg=P.ELEV, width=196,
                           highlightbackground=P.LINE, highlightthickness=1)
        preview.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(10, 0))
        preview.grid_propagate(False)
        tk.Label(preview, text="PREVIEW", bg=P.ELEV, fg=P.FAINT,
                 font=fonts(self)["tiny"]).pack(anchor="w", padx=10, pady=(8, 0))
        self.preview_canvas = tk.Canvas(preview, width=176, height=132, bg=P.ELEV,
                                        highlightthickness=0)
        self.preview_canvas.pack(padx=9, pady=(6, 4))
        self.preview_canvas.create_text(88, 66, text="Select a file", fill=P.FAINT,
                                        font=fonts(self)["small"])
        self.preview_meta = tk.Label(preview, text="", bg=P.ELEV, fg=P.MUTED,
                                     font=fonts(self)["tiny"], justify="left",
                                     wraplength=176)
        self.preview_meta.pack(anchor="w", padx=10, pady=(0, 8))

        self.file_tree.bind("<<TreeviewSelect>>", self._on_file_select)
        self.file_tree.bind("<ButtonPress-1>", self._on_queue_press)
        self.file_tree.bind("<B1-Motion>", self._on_queue_motion)
        self.file_tree.bind("<ButtonRelease-1>", self._on_queue_release)
        self._refresh_file_empty()

    def _build_action_bar(self, view: tk.Frame) -> None:
        bar = tk.Frame(view, bg=P.BG)
        bar.grid(row=4, column=0, sticky="ew", pady=(0, 10), padx=18)
        self.analyze_btn = Button(bar, "Analyze", self._analyze, height=36, bg=P.BG)
        self.analyze_btn.pack(side="left")
        self.compress_btn = Button(bar, "  Compress  ", self._compress,
                                   kind="primary", height=36, bg=P.BG)
        self.compress_btn.pack(side="left", padx=(10, 0))
        self.pause_btn = Button(bar, "Pause", self._toggle_pause,
                                kind="secondary", height=36, bg=P.BG)
        self.pause_btn.configure(state="disabled")
        self.pause_btn.pack(side="left", padx=(8, 0))
        self.cancel_btn = Button(bar, "Cancel", self._cancel_compress,
                                 kind="secondary", height=36, bg=P.BG)
        self.cancel_btn.configure(state="disabled")
        self.cancel_btn.pack(side="left", padx=(8, 0))
        self.progress = Progress(bar, width=180, bg=P.BG)
        self.progress.pack(side="left", padx=(22, 0))
        self.bar_status = tk.Label(bar, text="Ready to compress", bg=P.BG,
                                   fg=P.MUTED, font=fonts(self)["small"])
        self.bar_status.pack(side="left", padx=(14, 0))
        self._tooltip(self.analyze_btn, "Inspect detected types without changing files")
        self._tooltip(self.compress_btn, "Compress queued files (Ctrl+Enter)")
        self._tooltip(self.pause_btn, "Pause or resume the current batch")
        self._tooltip(self.cancel_btn, "Stop the current run (Esc)")

    def _build_results_card(self, view: tk.Frame) -> None:
        card = Card(view, "Results")
        card.grid(row=5, column=0, sticky="nsew", padx=18, pady=(0, 18))
        filters = tk.Frame(card.header, bg=P.PANEL)
        filters.pack(side="right")
        Button(filters, "HTML", self._save_html_report, height=30,
               font_key="small", bg=P.PANEL).pack(side="left", padx=(0, 6))
        Button(filters, "Explain", self._explain_selected, height=30,
               font_key="small", bg=P.PANEL).pack(side="left", padx=(0, 6))
        Button(filters, "Compare", self._compare_selected, height=30,
               font_key="small", bg=P.PANEL).pack(side="left", padx=(0, 8))
        self.filter_chips: dict[str, Chip] = {}
        for name in ("All", "Lossless", "Lossy", "Failed"):
            chip = Chip(filters, name, value=(name == "All"), bg=P.PANEL,
                        command=lambda n=name: self._set_filter(n))
            chip.pack(side="left", padx=(6, 0))
            self.filter_chips[name] = chip

        holder = tk.Frame(card.body, bg=P.PANEL)
        holder.pack(fill="both", expand=True)
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.result_tree = ttk.Treeview(
            holder,
            columns=("file", "original", "final", "saved", "lossless", "method"),
            show="headings",
        )
        for col, text, width in (
            ("file", "File", 200), ("original", "Original", 90),
            ("final", "Final", 90), ("saved", "Saved", 70),
            ("lossless", "Lossless", 80), ("method", "Method", 190),
        ):
            self.result_tree.heading(col, text=text)
            self.result_tree.column(col, width=width, anchor="w")
        self.result_tree.tag_configure("lossless", foreground=P.MINT)
        self.result_tree.tag_configure("lossy", foreground=P.AMBER)
        self.result_tree.tag_configure("failed", foreground=P.DANGER)
        self.result_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.result_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.result_tree.configure(yscrollcommand=scroll.set, takefocus=True)
        self.result_tree.bind("<<TreeviewSelect>>", self._on_result_select)
        self.result_menu = tk.Menu(self, tearoff=0, bg=P.PANEL, fg=P.TEXT,
                                   activebackground=P.HOVER, bd=0)
        self.result_menu.add_command(label="Retry this file", command=self._retry_selected)
        self.result_menu.add_command(label="Open output folder", command=self._open_result_folder)
        self.result_tree.bind("<Button-3>", self._show_result_menu)
        self.result_tree.bind("<Menu>", self._show_result_menu)
        self.result_tree.bind("<Return>", self._show_result_menu)
        self.results_empty = EmptyState(
            holder, icon="compress", title="No results yet",
            subtitle="Run a compression to see before / after numbers here.", width=440)
        self.results_empty.grid(row=0, column=0, sticky="nsew")
        self._refresh_results_empty()

        self.log = tk.Text(card.body, height=5, bg=P.ELEV, fg=P.MUTED,
                           bd=0, highlightthickness=0, wrap="word",
                           font=fonts(self)["mono_sm"], padx=12, pady=8)
        self.log.pack(fill="x", pady=(10, 0))

    # ----------------------------------------------------------- platforms view
    def _build_platforms_view(self) -> None:
        view = self._new_view("platforms")
        view.rowconfigure(1, weight=1)
        card = Card(view, "Platform targets", "real upload limits with a safe margin")
        card.grid(row=0, column=0, sticky="ew", padx=18, pady=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")
        self.platform_info = tk.Label(card.body, text="Select a platform to see its details.",
                                      bg=P.PANEL, fg=P.MUTED,
                                      font=fonts(self)["small"], justify="left")
        self.platform_info.pack(anchor="w", pady=(12, 0))
        Button(row, "Check a file", self._check_platform_file, height=32,
               bg=P.PANEL).pack(side="left")
        Button(row, "Use as preset", self._use_platform_preset, kind="primary",
               height=32, bg=P.PANEL).pack(side="left", padx=8)

        holder = tk.Frame(view, bg=P.PANEL, highlightbackground=P.LINE,
                          highlightthickness=1)
        holder.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.platform_tree = ttk.Treeview(holder,
                                          columns=("label", "group", "limit", "target", "note"),
                                          show="headings")
        for col, text, width in (("label", "Platform", 200), ("group", "Group", 90),
                                 ("limit", "Hard limit", 110), ("target", "Safe target", 110),
                                 ("note", "Notes", 360)):
            self.platform_tree.heading(col, text=text)
            self.platform_tree.column(col, width=width, anchor="w")
        self.platform_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical",
                               command=self.platform_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.platform_tree.configure(yscrollcommand=scroll.set)
        self.platform_tree.bind("<<TreeviewSelect>>", self._on_platform_select)

    # ----------------------------------------------------------- benchmark view
    def _build_benchmark_view(self) -> None:
        view = self._new_view("benchmark")
        view.rowconfigure(1, weight=1)
        card = Card(view, "Benchmark lab", "every codec, ranked by size and quality")
        card.grid(row=0, column=0, sticky="ew", padx=18, pady=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")
        self.bench_file_var = tk.StringVar()
        bench_file = ttk.Entry(row, textvariable=self.bench_file_var)
        self._field(row, "File", bench_file).pack(side="left", fill="x",
                                                  expand=True, padx=(0, 10))
        Button(row, "Browse", lambda: self._pick(self.bench_file_var, file=True),
               height=32, bg=P.PANEL).pack(side="left", padx=(0, 10))
        self.bench_target_var = tk.StringVar(value="19.5MB")
        self._field(row, "Target", ttk.Entry(row, textvariable=self.bench_target_var,
                                             width=10)).pack(side="left", padx=(0, 10))
        self.bench_btn = Button(row, "Run benchmark", self._benchmark,
                                kind="primary", height=32, bg=P.PANEL)
        self.bench_btn.pack(side="left")

        holder = tk.Frame(view, bg=P.PANEL, highlightbackground=P.LINE,
                          highlightthickness=1)
        holder.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 10))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.bench_tree = ttk.Treeview(holder,
                                       columns=("method", "size", "ratio", "saved",
                                                "time", "lossless", "psnr", "fits"),
                                       show="headings")
        for col, text, width in (("method", "Candidate", 210), ("size", "Size", 95),
                                 ("ratio", "Of orig", 80), ("saved", "Saved", 90),
                                 ("time", "Time", 75), ("lossless", "Lossless", 80),
                                 ("psnr", "PSNR", 75), ("fits", "Fits", 65)):
            self.bench_tree.heading(col, text=text)
            self.bench_tree.column(col, width=width, anchor="w")
        self.bench_tree.tag_configure("lossless", foreground=P.MINT)
        self.bench_tree.tag_configure("lossy", foreground=P.AMBER)
        self.bench_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.bench_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.bench_tree.configure(yscrollcommand=scroll.set)
        self.bench_empty = EmptyState(holder, icon="benchmark", title="No benchmark yet",
                                      subtitle="Choose a file and run the lab to compare codecs.")
        self.bench_empty.grid(row=0, column=0, sticky="nsew")

        self.bench_summary = tk.Label(view, text="", bg=P.BG, fg=P.MUTED,
                                      font=fonts(self)["small"], justify="left",
                                      anchor="w")
        self.bench_summary.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 18))

    # ------------------------------------------------------------- compare view
    def _build_compare_view(self) -> None:
        view = self._new_view("compare")
        view.rowconfigure(2, weight=1)
        card = Card(view, "Quality compare", "drag the divider to inspect differences")
        card.grid(row=0, column=0, sticky="ew", padx=18, pady=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")
        self.compare_original_var, self.compare_candidate_var = tk.StringVar(), tk.StringVar()
        orig = ttk.Entry(row, textvariable=self.compare_original_var)
        cand = ttk.Entry(row, textvariable=self.compare_candidate_var)
        self._field(row, "Original", orig).pack(side="left", fill="x", expand=True,
                                                padx=(0, 10))
        self._field(row, "Compressed", cand).pack(side="left", fill="x", expand=True,
                                                  padx=(0, 10))
        Button(row, "Compare", self._run_compare, kind="primary", height=32,
               bg=P.PANEL).pack(side="left")

        tools = tk.Frame(view, bg=P.BG)
        tools.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 8))
        Button(tools, "\u2212", lambda: self._zoom_compare(-0.2), width=34,
               height=30, bg=P.BG).pack(side="left")
        self.zoom_label = tk.Label(tools, text="100%", bg=P.BG, fg=P.MUTED,
                                   font=fonts(self)["small"])
        self.zoom_label.pack(side="left", padx=8)
        Button(tools, "+", lambda: self._zoom_compare(0.2), width=34,
               height=30, bg=P.BG).pack(side="left")
        Button(tools, "Save difference image", self._save_diff, height=30,
               bg=P.BG).pack(side="left", padx=12)
        self.compare_metrics = tk.Label(tools, text="", bg=P.BG, fg=P.MUTED,
                                        font=fonts(self)["small"], anchor="w")
        self.compare_metrics.pack(side="left", fill="x", expand=True, padx=(12, 0))

        holder = tk.Frame(view, bg=P.PANEL, highlightbackground=P.LINE,
                          highlightthickness=1)
        holder.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 18))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.compare_canvas = tk.Canvas(holder, bg=P.ELEV, bd=0, highlightthickness=0)
        self.compare_canvas.grid(row=0, column=0, sticky="nsew")
        self.compare_canvas.bind("<ButtonPress-1>", self._divider_press)
        self.compare_canvas.bind("<B1-Motion>", self._divider_drag)
        self.compare_empty = EmptyState(holder, icon="compare", title="Nothing to compare",
                                        subtitle="Load an original and a compressed image.")
        self.compare_empty.grid(row=0, column=0, sticky="nsew")
        self.compare_canvas.bind("<Configure>", lambda e: self._render_compare())

    # --------------------------------------------------------------- stats view
    def _build_stats_view(self) -> None:
        view = self._new_view("stats")
        view.rowconfigure(2, weight=1)
        view.rowconfigure(3, weight=1)
        top = tk.Frame(view, bg=P.BG)
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=18)
        top.columnconfigure(0, weight=1)
        self.stat_cards: dict[str, StatCard] = {}
        for index, (key, label, color) in enumerate((
            ("files", "Files processed", P.SIGNAL),
            ("saved", "Total saved", P.MINT),
            ("lossless", "Lossless", P.MINT),
            ("success", "Success rate", P.SIGNAL),
            ("streak", "Day streak", P.AMBER),
        )):
            card = StatCard(top, label, accent=color)
            card.grid(row=0, column=index, padx=(0 if index == 0 else 10, 0), sticky="ew")
            self.stat_cards[key] = card

        bar = tk.Frame(view, bg=P.BG)
        bar.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))
        Button(bar, "Refresh", self._refresh_stats, height=32, bg=P.BG).pack(side="left")
        self.stats_note = tk.Label(bar, text="", bg=P.BG, fg=P.MUTED,
                                   font=fonts(self)["small"])
        self.stats_note.pack(side="left", padx=12)

        day_card = Card(view, "Activity", "last 14 days")
        day_card.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 10))
        self.day_chart = DayChart(day_card.body, bg=P.PANEL)
        self.day_chart.pack(fill="both", expand=True)

        split = tk.Frame(view, bg=P.BG)
        split.grid(row=3, column=0, sticky="nsew", padx=18, pady=(0, 18))
        split.columnconfigure(0, weight=1)
        split.columnconfigure(1, weight=1)
        split.rowconfigure(0, weight=1)
        method_card = Card(split, "Saved by method")
        method_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.method_chart = BarChart(method_card.body, bg=P.PANEL, color=P.MINT,
                                     formatter=human_size)
        self.method_chart.pack(fill="both", expand=True)
        category_card = Card(split, "Files by category")
        category_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.category_chart = BarChart(category_card.body, bg=P.PANEL)
        self.category_chart.pack(fill="both", expand=True)

    # ------------------------------------------------------------- watch view
    def _build_watch_view(self) -> None:
        view = self._new_view("watch")
        view.rowconfigure(1, weight=1)
        card = Card(view, "Watch folder", "new files are compressed automatically")
        card.grid(row=0, column=0, sticky="ew", padx=18, pady=18)
        row = tk.Frame(card.body, bg=P.PANEL)
        row.pack(fill="x")
        self.watch_path_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.watch_path_var).pack(side="left", fill="x",
                                                              expand=True)
        Button(row, "Browse", lambda: self._pick(self.watch_path_var, dir=True),
               height=32, width=78, bg=P.PANEL).pack(side="left", padx=8)
        self.watch_start_btn = Button(row, "Start watching", self._start_watch,
                                      kind="primary", height=32, bg=P.PANEL)
        self.watch_start_btn.pack(side="left", padx=(4, 0))
        self.watch_stop_btn = Button(row, "Stop", self._stop_watch, height=32,
                                     bg=P.PANEL)
        self.watch_stop_btn.configure(state="disabled")
        self.watch_stop_btn.pack(side="left", padx=8)
        self.watch_status = tk.Label(card.body, text="Idle", bg=P.PANEL,
                                     fg=P.MUTED, font=fonts(self)["small"])
        self.watch_status.pack(anchor="w", pady=(12, 0))

        feed_card = Card(view, "Activity")
        feed_card.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        self.watch_feed = tk.Text(feed_card.body, bg=P.ELEV, fg=P.MUTED, bd=0,
                                  highlightthickness=0, wrap="word",
                                  font=fonts(self)["mono_sm"], padx=12, pady=10)
        self.watch_feed.pack(fill="both", expand=True)

    # ----------------------------------------------------------- history view
    def _build_history_view(self) -> None:
        view = self._new_view("history")
        view.rowconfigure(1, weight=1)
        card = Card(view, "Run history", "every compression, logged locally")
        card.grid(row=0, column=0, sticky="ew", padx=18, pady=18)
        controls = tk.Frame(card.body, bg=P.PANEL)
        controls.pack(fill="x")
        self.history_status_var = tk.StringVar(value=self._history_filter)
        hist_filter = ttk.Combobox(
            controls, textvariable=self.history_status_var, state="readonly",
            values=["All", "OK", "Failed", "Cancelled"], width=10,
        )
        hist_filter.pack(side="left")
        hist_filter.bind("<<ComboboxSelected>>", lambda e: self._refresh_history())
        self.history_contains_var = tk.StringVar()
        ttk.Entry(controls, textvariable=self.history_contains_var, width=18).pack(side="left", padx=(8, 0))
        Button(controls, "Refresh", self._refresh_history, height=32,
               bg=P.PANEL).pack(side="left", padx=8)
        Button(controls, "Rerun failed", self._rerun_failed_history, kind="primary",
               height=32, bg=P.PANEL).pack(side="left", padx=8)
        Button(controls, "Clear history", self._clear_history, kind="ghost",
               height=32, bg=P.PANEL).pack(side="left", padx=8)

        holder = tk.Frame(view, bg=P.PANEL, highlightbackground=P.LINE,
                          highlightthickness=1)
        holder.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.history_tree = ttk.Treeview(
            holder, columns=("time", "file", "status", "final", "method"),
            show="headings")
        for col, text, width in (
            ("time", "When", 170), ("file", "File", 260),
            ("status", "Status", 80), ("final", "Final size", 110),
            ("method", "Method", 260),
        ):
            self.history_tree.heading(col, text=text)
            self.history_tree.column(col, width=width, anchor="w")
        self.history_tree.tag_configure("ok", foreground=P.MINT)
        self.history_tree.tag_configure("fail", foreground=P.DANGER)
        self.history_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical",
                               command=self.history_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.history_tree.configure(yscrollcommand=scroll.set)
        self.history_empty = EmptyState(holder, icon="history", title="No history yet",
                                        subtitle="Completed runs are recorded here.")
        self.history_empty.grid(row=0, column=0, sticky="nsew")

    # ----------------------------------------------------------- presets view
    def _build_presets_view(self) -> None:
        view = self._new_view("presets")
        view.rowconfigure(1, weight=1)
        card = Card(view, "Presets", "saved targets and policies")
        card.grid(row=0, column=0, sticky="nsew", padx=18, pady=18)
        body = card.body
        body.columnconfigure(1, weight=1)

        self.preset_list = tk.Listbox(body, bg=P.ELEV, fg=P.TEXT, bd=0,
                                      highlightthickness=1, highlightbackground=P.LINE,
                                      selectbackground=P.SELECT,
                                      font=fonts(self)["body"], width=24)
        self.preset_list.grid(row=0, column=0, sticky="ns")
        self.preset_list.bind("<<ListboxSelect>>", self._load_preset)
        self._refresh_presets()

        form = tk.Frame(body, bg=P.PANEL)
        form.grid(row=0, column=1, sticky="nsew", padx=(22, 0))
        self.edit_name = tk.StringVar()
        self.edit_target = tk.StringVar(value="19.5MB")
        self.edit_mode = tk.StringVar(value="auto")
        self.edit_desc = tk.StringVar()
        fields = (
            ("Name", ttk.Entry(form, textvariable=self.edit_name, width=32)),
            ("Target size", ttk.Entry(form, textvariable=self.edit_target, width=32)),
            ("Mode", ttk.Combobox(form, textvariable=self.edit_mode,
                                  values=list(MODES), state="readonly", width=30)),
            ("Description", ttk.Entry(form, textvariable=self.edit_desc, width=32)),
        )
        for i, (label, widget) in enumerate(fields):
            self._field(form, label, widget).grid(row=i, column=0, sticky="ew", pady=(0, 10))
        actions = tk.Frame(form, bg=P.PANEL)
        actions.grid(row=4, column=0, sticky="w", pady=(8, 0))
        Button(actions, "Save preset", self._save_preset, kind="primary",
               height=34, bg=P.PANEL).pack(side="left")
        Button(actions, "Delete", self._delete_preset, kind="ghost",
               height=34, bg=P.PANEL).pack(side="left", padx=8)
        Button(actions, "Share code", self._share_preset, kind="ghost",
               height=34, bg=P.PANEL).pack(side="left", padx=8)
        Button(actions, "Import code", self._import_preset, kind="ghost",
               height=34, bg=P.PANEL).pack(side="left", padx=8)

    # --------------------------------------------------------------- helpers
    def _platform_keys(self) -> list[str]:
        from ..core.platforms import all_platforms

        return sorted(all_platforms())

    def _pick(self, variable: tk.StringVar, *, file: bool = False,
              dir: bool = False) -> None:
        chosen = (filedialog.askopenfilename(title="Select a file")
                  if file else filedialog.askdirectory(title="Select a folder")) if (file or dir) else ""
        if chosen:
            variable.set(chosen)

    def _restore_values(self) -> None:
        for name, value in self._values.items():
            var = getattr(self, name, None)
            if isinstance(var, tk.StringVar):
                var.set(str(value))
        for key, value in (self._values.get("chips") or {}).items():
            chip = self.chips.get(key)
            if chip is not None:
                chip.set(bool(value))
        if "webhook_on" in self._values:
            self.webhook_chip.set(bool(self._values["webhook_on"]))
            self._toggle_webhook()
        if self.paths:
            for path in self.paths:
                self._add_path(path, silent=True)
        if self.results:
            self._render_results()
        self._refresh_file_empty()
        self._refresh_results_empty()

    def _snapshot(self) -> dict[str, Any]:
        names = (
            "preset_var", "target_var", "mode_var", "platform_var", "out_var",
            "template_var", "conflict_var", "webhook_var", "bench_file_var",
            "bench_target_var", "compare_original_var", "compare_candidate_var",
            "watch_path_var", "jobs_var", "dest_kind_var", "chat_id_var",
        )
        values = {}
        for name in names:
            var = getattr(self, name, None)
            if isinstance(var, tk.StringVar):
                values[name] = var.get()
        values["chips"] = {key: chip.get() for key, chip in self.chips.items()}
        values["webhook_on"] = self.webhook_chip.get()
        return {
            "config": self.config, "desktop": self.desktop, "paths": list(self.paths),
            "results": list(self.results), "filter": self._filter,
            "view": self._current_view, "values": values,
        }

    def _toggle_theme(self) -> None:
        self._alive = False
        self.desktop.stop()  # restart the tray with the rebuilt app's callbacks
        new_theme = toggle_theme(self.master)
        self.config["theme"] = new_theme
        try:
            save_config(self.config)
        except OSError:
            pass
        self._stop_watch(silent=True)
        snapshot = self._snapshot()
        self.destroy()
        replacement = WicKompressApp(self.master, snapshot=snapshot)
        self.master.wickompress_app = replacement  # keep a strong reference

    def _hide_to_tray(self) -> None:
        self.desktop.hide(self.master)

    def _quit_app(self) -> None:
        self._alive = False
        self._stop_watch(silent=True)
        self.desktop.stop()
        self.master.destroy()

    def _bind_shortcuts(self) -> None:
        self.master.bind("<Control-o>", lambda e: self._add_files())
        self.master.bind("<Control-Return>", lambda e: self._compress())
        self.master.bind("<Escape>", self._on_escape)
        self.file_tree.bind("<Delete>", lambda e: self._remove_selected())
        self.file_tree.bind("<Control-a>", self._select_all_files)
        self.file_tree.bind("<Control-Up>", lambda e: self._move_selected(-1))
        self.file_tree.bind("<Control-Down>", lambda e: self._move_selected(1))
        self.file_tree.bind("<Up>", lambda e: self._preview_focused())
        self.file_tree.bind("<Down>", lambda e: self._preview_focused())
        self.master.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_escape(self, *_: Any) -> None:
        """Escape cancels an in-flight compression, otherwise clears selection."""
        if self.busy:
            self._cancel_compress()
        elif self.file_tree.selection():
            self.file_tree.selection_remove(*self.file_tree.selection())

    def _select_all_files(self, *_: Any) -> None:
        self.file_tree.selection_set(self.file_tree.get_children())

    def _move_selected(self, offset: int) -> None:
        """Keyboard queue reordering; Ctrl+Up / Ctrl+Down."""
        selected = self.file_tree.selection()
        if not selected:
            return
        item = selected[0]
        index = self.file_tree.index(item)
        target = index + offset
        children = self.file_tree.get_children()
        if not 0 <= target < len(children):
            return
        self.file_tree.move(item, "", target)
        path = self.paths.pop(index)
        self.paths.insert(target, path)
        self.file_tree.see(item)
        self._status(f"Moved {path.name} to position {target + 1}", P.MUTED)

    def _preview_focused(self, *_: Any) -> None:
        """Show a preview of the focused row after arrow-key navigation."""
        focused = self.file_tree.focus()
        if focused:
            values = self.file_tree.item(focused, "values")
            if values:
                self._show_preview(Path(values[0]))

    def _on_queue_press(self, event: Any) -> None:
        self._drag_item = self.file_tree.identify_row(event.y)

    def _on_queue_motion(self, event: Any) -> None:
        if not self._drag_item:
            return
        target = self.file_tree.identify_row(event.y)
        if not target or target == self._drag_item:
            return
        source_index = self.file_tree.index(self._drag_item)
        target_index = self.file_tree.index(target)
        self.file_tree.move(self._drag_item, "", target_index)
        path = self.paths.pop(source_index)
        self.paths.insert(target_index, path)

    def _on_queue_release(self, *_: Any) -> None:
        if self._drag_item:
            item = self._drag_item
            self._drag_item = None
            values = self.file_tree.item(item, "values")
            if values:
                self._status(f"Queue order updated ({len(self.paths)} files)", P.MUTED)

    def _on_file_select(self, *_: Any) -> None:
        selected = self.file_tree.selection()
        if not selected:
            return
        values = self.file_tree.item(selected[0], "values")
        if values:
            self._show_preview(Path(values[0]))

    def _show_preview(self, path: Path) -> None:
        """Render a small thumbnail and quick facts for the selected path."""
        if not hasattr(self, "preview_canvas"):
            return
        canvas = self.preview_canvas
        canvas.delete("all")
        self._preview_image = None
        if not path.is_file():
            self.preview_meta.configure(text=f"Folder\n{path.name}")
            canvas.create_text(88, 66, text="folder", fill=P.MUTED,
                               font=fonts(self)["small"])
            return
        facts = [path.name, human_size(path.stat().st_size)]
        if PREVIEW_AVAILABLE and Image is not None:
            try:
                with Image.open(path) as image:
                    image.load()
                    facts.append(f"{image.format} {image.size[0]}x{image.size[1]}")
                    facts.append(image.mode)
                    thumb = ImageOps.contain(image.convert("RGBA"), (170, 124))
                    background = Image.new("RGBA", thumb.size, (14, 20, 32, 255))
                    background.alpha_composite(thumb)
                    self._preview_image = ImageTk.PhotoImage(background.convert("RGB"))
                canvas.create_image(88, 66, image=self._preview_image)
            except Exception:
                canvas.create_text(88, 66, text="no preview", fill=P.FAINT,
                                   font=fonts(self)["small"])
        else:
            canvas.create_text(88, 66, text="install Pillow for previews",
                               fill=P.FAINT, font=fonts(self)["small"])
        self.preview_meta.configure(text="\n".join(facts))

    def _show_result_menu(self, event: Any) -> None:
        """Open the per-result actions menu with mouse or the keyboard Menu key."""
        if not self.result_tree.selection():
            if isinstance(event, tk.Event) and hasattr(event, "x"):
                row = self.result_tree.identify_row(event.y)
                if row:
                    self.result_tree.selection_set(row)
                else:
                    return
            else:
                return
        try:
            self.result_menu.tk_popup(event.x_root, event.y_root)
        except (AttributeError, tk.TclError):
            # Keyboard invocation has no pointer position: use the widget origin.
            x = self.result_tree.winfo_rootx() + 40
            y = self.result_tree.winfo_rooty() + 40
            self.result_menu.tk_popup(x, y)
        finally:
            self.result_menu.grab_release()

    def _retry_selected(self) -> None:
        """Recompress just the selected input, keeping the rest of the queue."""
        selected = self.result_tree.selection()
        if not selected:
            return
        try:
            index = int(selected[0])
            result = self.results[index]
        except (ValueError, IndexError):
            return
        if self.busy:
            messagebox.showinfo("WicKompress", "Wait for the current run to finish.")
            return
        settings = self._settings()
        settings["stop"] = threading.Event()
        self.compress_stop = settings["stop"]
        self._retry_target = index
        self._set_busy(True)
        self._status(f"Retrying {result.input.name}...", P.SIGNAL)
        self._log(f"Retrying {result.input.name}")
        threading.Thread(target=self._worker,
                         args=(settings, [result.input]), daemon=True).start()
        self.after(120, self._poll)

    def _open_result_folder(self) -> None:
        selected = self.result_tree.selection()
        if not selected:
            return
        try:
            result = self.results[int(selected[0])]
        except (ValueError, IndexError):
            return
        output = result.output or result.input
        folder = output if output.is_dir() else output.parent
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            self._log(f"Open folder manually: {folder}")

    def _tooltip(self, widget: tk.Misc, message: str) -> None:
        """Show help text in the status bar on hover (accessible without a mouse)."""
        def enter(*_: Any) -> None:
            if not self.busy:
                self._help_tooltip = self.status_label.cget("text")
                self._status(message, P.MUTED)

        def leave(*_: Any) -> None:
            if self._help_tooltip is not None:
                self._status(self._help_tooltip, P.MUTED)
                self._help_tooltip = None

        widget.bind("<Enter>", enter, add="+")
        widget.bind("<Leave>", leave, add="+")

    def _selected_input(self) -> Path | None:
        selected = self.file_tree.selection()
        if not selected:
            return None
        values = self.file_tree.item(selected[0], "values")
        return Path(values[0]) if values else None

    def _show_text_window(self, title: str, text: str) -> None:
        """A simple scrollable reader for doctor / explain / inspect output."""
        window = tk.Toplevel(self.master)
        window.title(title)
        window.configure(bg=P.BG)
        window.geometry("780x520")
        bottom = tk.Frame(window, bg=P.BG)
        bottom.pack(side="bottom", fill="x", padx=12, pady=10)
        Button(bottom, "Close", lambda: window.destroy(),
               kind="primary", height=32, bg=P.BG).pack(side="right")
        textbox = tk.Text(window, bg=P.ELEV, fg=P.TEXT, bd=0, wrap="word",
                          font=fonts(self)["mono_sm"], padx=12, pady=12,
                          highlightthickness=0)
        scroll = ttk.Scrollbar(window, orient="vertical", command=textbox.yview)
        textbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        textbox.pack(side="left", fill="both", expand=True, padx=(12, 0), pady=12)
        textbox.insert("1.0", text)
        textbox.configure(state="disabled")
        window.bind("<Escape>", lambda e: window.destroy())

    def _run_doctor(self) -> None:
        from ..core.doctor import check, has_failures, render

        checks = check()
        self._show_text_window("Environment check", render(checks))
        okay = not has_failures(checks)
        self._status("Health check: " + ("all good" if okay else "issues found"),
                     P.MINT if okay else P.AMBER)

    def _inspect_selected(self) -> None:
        path = self._selected_input()
        if path is None:
            messagebox.showinfo("WicKompress", "Select a .zip or .wkc file first.")
            return
        from ..core.safety import assess_wkc, assess_zip

        suffix = path.suffix.lower()
        try:
            if suffix == ".zip":
                assessment = assess_zip(path)
            elif suffix == ".wkc":
                assessment = assess_wkc(path)
            else:
                messagebox.showinfo("WicKompress", "Inspect supports .zip and .wkc files.")
                return
        except (OSError, ValueError) as exc:
            messagebox.showerror("WicKompress", f"Could not inspect: {exc}")
            return
        lines = [
            f"File       : {assessment.path}",
            f"Kind       : {assessment.kind}",
            f"Entries    : {assessment.entries}",
            f"On disk    : {human_size(assessment.size)}",
            f"Unpacked   : {human_size(assessment.uncompressed)}",
            f"Max ratio  : {assessment.ratio:.1f}:1",
            f"Verdict    : {'SAFE' if assessment.safe else 'UNSAFE'}",
        ]
        if assessment.risks:
            lines.append("\nRisks:")
            lines.extend(f"  - {risk}" for risk in assessment.risks)
        self._show_text_window(f"Inspect {path.name}", "\n".join(lines))
        self._log(f"Inspected {path.name}: {'safe' if assessment.safe else 'UNSAFE'}")

    def _pack_folder(self) -> None:
        folder = filedialog.askdirectory(title="Folder to pack")
        if not folder:
            return
        source = Path(folder)
        out = filedialog.asksaveasfilename(
            title="Save archive", defaultextension=".wkcarchive.zip",
            initialfile=source.name + ".wkcarchive.zip",
            filetypes=[("WicKompress archive", "*.zip"), ("All files", "*.*")],
        )
        if not out:
            return
        try:
            from ..core.archive import build_archive, describe_archive

            result = build_archive([source], out=Path(out), recursive=True)
            self._log(describe_archive(result.path))
            self._status("Archive created", P.MINT)
        except (OSError, ValueError) as exc:
            messagebox.showerror("WicKompress", f"Could not build archive: {exc}")

    def _make_contact_sheet(self) -> None:
        selected = self.file_tree.selection()
        paths = ([Path(self.file_tree.item(i, "values")[0]) for i in selected]
                 if selected else list(self.paths))
        paths = [p for p in paths if p.is_file()]
        if not paths:
            messagebox.showinfo("WicKompress", "Add or select image files first.")
            return
        out = filedialog.asksaveasfilename(
            title="Save contact sheet", defaultextension=".png",
            initialfile="contact-sheet.png",
            filetypes=[("PNG image", "*.png"), ("All files", "*.*")],
        )
        if not out:
            return
        try:
            from ..core.media_info import contact_sheet

            written = contact_sheet(paths, Path(out))
            self._log(f"Contact sheet: {written}")
            self._status("Contact sheet created", P.MINT)
        except (OSError, ValueError) as exc:
            messagebox.showerror("WicKompress", f"Could not build contact sheet: {exc}")

    def _explain_selected(self) -> None:
        selected = self.result_tree.selection()
        if not selected:
            messagebox.showinfo("WicKompress", "Select a result first.")
            return
        try:
            result = self.results[int(selected[0])]
        except (ValueError, IndexError):
            return
        from ..core.explain import explain

        try:
            target = parse_size(self.target_var.get())
        except (ValueError, TypeError):
            target = None
        self._show_text_window(f"Why {result.input.name}", explain(result, target=target))

    def _save_html_report(self) -> None:
        if not self.results:
            messagebox.showinfo("WicKompress", "Run a compression first.")
            return
        out = filedialog.asksaveasfilename(
            title="Save HTML report", defaultextension=".html",
            initialfile="wickompress-report.html",
            filetypes=[("HTML report", "*.html"), ("All files", "*.*")],
        )
        if not out:
            return
        from ..core.report_html import write_html

        try:
            target = parse_size(self.target_var.get())
        except (ValueError, TypeError):
            target = None
        try:
            path = write_html(self.results, Path(out), target=target)
            self._log(f"HTML report: {path}")
            self._status("HTML report saved", P.MINT)
        except OSError as exc:
            messagebox.showerror("WicKompress", f"Could not write report: {exc}")

    def _on_close(self) -> None:
        if TRAY_AVAILABLE and self.config.get("minimize_to_tray", False):
            self._hide_to_tray()
        else:
            self._quit_app()

    def _setup_dnd(self) -> None:
        if not DND_AVAILABLE:
            return
        try:
            for widget in (self.file_tree, self.master):
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._on_drop)
        except tk.TclError:
            pass

    def _on_drop(self, event: Any) -> None:
        try:
            dropped = self.master.tk.splitlist(event.data)
        except tk.TclError:
            dropped = [event.data]
        for raw in dropped:
            self._add_path(Path(raw.strip("{}")))
        self._log(f"Added {len(dropped)} dropped item(s).")

    def _log(self, message: str) -> None:
        if not hasattr(self, "log"):
            return
        self.log.insert("end", message.rstrip() + "\n")
        self.log.see("end")

    def _show_variables(self) -> None:
        text = "\n".join(f"{{{key}}} - {desc}" for key, desc in VARIABLES.items())
        messagebox.showinfo("Output template variables", text)

    def _about(self) -> None:
        messagebox.showinfo(
            "WicKompress",
            f"WicKompress {__version__}\n\n"
            "Lossless-first compression for Discord, Telegram, X, email and more.\n"
            "Files never leave your machine unless you send them via webhook.",
        )

    def _maybe_show_wizard(self) -> None:
        """Offer a short first-run setup, but never block automated/headless use."""
        if not self._alive or self.config.get("setup_done"):
            return
        try:
            if not self.master.winfo_viewable():
                return
        except tk.TclError:
            return

        wizard = tk.Toplevel(self.master)
        wizard.title("Welcome to WicKompress")
        wizard.configure(bg=P.BG)
        wizard.resizable(False, False)
        try:
            wizard.transient(self.master)
            wizard.update_idletasks()
            x = self.master.winfo_x() + (self.master.winfo_width() - 460) // 2
            y = self.master.winfo_y() + (self.master.winfo_height() - 330) // 2
            wizard.geometry(f"460x330+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

        frame = tk.Frame(wizard, bg=P.BG)
        frame.pack(fill="both", expand=True, padx=24, pady=20)
        glyph(frame, "logo", size=30).pack(anchor="w")
        tk.Label(frame, text="Set up WicKompress", bg=P.BG, fg=P.TEXT,
                 font=fonts(self)["title"]).pack(anchor="w", pady=(10, 0))
        tk.Label(frame, text="Three quick choices - you can change all of these later.",
                 bg=P.BG, fg=P.MUTED, font=fonts(self)["small"]).pack(anchor="w")

        preset_var = tk.StringVar(value=self.config.get("default_preset", "discord"))
        theme_var = tk.StringVar(value=self.config.get("theme", "dark"))
        notify_var = tk.BooleanVar(value=bool(self.config.get("notifications", True)))

        row1 = tk.Frame(frame, bg=P.BG)
        row1.pack(fill="x", pady=(16, 0))
        tk.Label(row1, text="Default target", bg=P.BG, fg=P.MUTED,
                 font=fonts(self)["small"], width=18, anchor="w").pack(side="left")
        choices = sorted(all_presets(self.config))
        ttk.Combobox(row1, textvariable=preset_var, values=choices,
                     state="readonly", width=20).pack(side="left")

        row2 = tk.Frame(frame, bg=P.BG)
        row2.pack(fill="x", pady=(10, 0))
        tk.Label(row2, text="Appearance", bg=P.BG, fg=P.MUTED,
                 font=fonts(self)["small"], width=18, anchor="w").pack(side="left")
        ttk.Combobox(row2, textvariable=theme_var, values=["dark", "light"],
                     state="readonly", width=20).pack(side="left")

        tk.Checkbutton(frame, text="Desktop notifications when a run finishes",
                       variable=notify_var, bg=P.BG, fg=P.MUTED,
                       selectcolor=P.PANEL, activebackground=P.BG,
                       font=fonts(self)["small"]).pack(anchor="w", pady=(12, 0))
        tk.Label(frame,
                 text="Your files stay on this machine. Nothing is uploaded unless\n"
                      "you explicitly send a result to a webhook.",
                 bg=P.BG, fg=P.FAINT, font=fonts(self)["tiny"],
                 justify="left").pack(anchor="w", pady=(10, 0))

        def finish(*_: Any) -> None:
            self.config["default_preset"] = preset_var.get()
            self.config["theme"] = theme_var.get()
            self.config["notifications"] = bool(notify_var.get())
            self.config["setup_done"] = True
            try:
                save_config(self.config)
            except OSError:
                pass
            wizard.destroy()
            self._log("Setup complete. Add files to get started.")

        actions = tk.Frame(frame, bg=P.BG)
        actions.pack(fill="x", side="bottom", pady=(14, 0))
        Button(actions, "Get started", finish, kind="primary",
               height=34, bg=P.BG).pack(side="right")
        Button(actions, "Skip", lambda: (self.config.update(setup_done=True),
                                         wizard.destroy()),
               kind="ghost", height=34, bg=P.BG).pack(side="right", padx=(0, 8))
        wizard.bind("<Return>", finish)
        wizard.bind("<Escape>", lambda e: wizard.destroy())
        try:
            wizard.focus_set()
        except tk.TclError:
            pass
        self._wizard = wizard

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.compress_btn.configure(state="disabled" if busy else "normal")
        self.analyze_btn.configure(state="disabled" if busy else "normal")
        self.cancel_btn.configure(state="normal" if busy else "disabled")
        if hasattr(self, "pause_btn"):
            self.pause_btn.configure(state="normal" if busy else "disabled",
                                     text="Pause")
        if busy:
            self.progress.configure(value=0)

    def _cancel_compress(self) -> None:
        if self.compress_pause is not None:
            self.compress_pause.clear()
            if hasattr(self, "pause_btn"):
                self.pause_btn.configure(text="Pause")
        if self.compress_stop is not None:
            self.compress_stop.set()
        self._status("Cancelling...", P.AMBER)

    def _toggle_pause(self) -> None:
        if self.compress_pause is None or not self.busy:
            return
        if self.compress_pause.is_set():
            self.compress_pause.clear()
            self.pause_btn.configure(text="Pause")
            self._status("Resumed", P.SIGNAL)
        else:
            self.compress_pause.set()
            self.pause_btn.configure(text="Resume")
            self._status("Paused - queued files will wait", P.AMBER)

    def _draw_status_dot(self) -> None:
        self.status_dot.delete("all")
        self.status_dot.create_oval(1, 1, 9, 9, fill=self._status_color, outline="")

    def _status(self, text: str, color: str = P.MUTED) -> None:
        self.status_label.configure(text=text)
        self._status_color = color
        self._draw_status_dot()
        self.bar_status.configure(text=text)

    def _toggle_webhook(self, *_: Any) -> None:
        if self.webhook_chip.get():
            self.webhook_row.pack(fill="x", pady=(12, 0))
        else:
            self.webhook_row.pack_forget()

    def _on_preset(self, *_: Any) -> None:
        preset = all_presets(self.config).get(self.preset_var.get())
        if not preset:
            return
        self.target_var.set(str(preset.target))
        self.mode_var.set(preset.mode)
        if not hasattr(self, "chips"):
            return
        self.chips["strip"].set(preset.strip_metadata)
        self.chips["split"].set(preset.split)

    def _on_platform(self, *_: Any) -> None:
        key = self.platform_var.get()
        if not key:
            return
        platform = get_platform(key)
        if platform is None:
            return
        self.preset_var.set(key)
        self._on_preset()
        if hasattr(self, "platform_tree"):
            for item in self.platform_tree.get_children():
                if self.platform_tree.item(item, "values")[0] == platform.label:
                    self.platform_tree.selection_set(item)
                    self.platform_tree.see(item)
                    self._on_platform_select()

    # ------------------------------------------------------------ file input
    def _browse_out(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.out_var.get() or None)
        if chosen:
            self.out_var.set(chosen)

    def _add_files(self) -> None:
        for file in filedialog.askopenfilenames(title="Select files to compress"):
            self._add_path(Path(file))

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select a folder")
        if folder:
            self._add_path(Path(folder))

    def _add_path(self, path: Path, *, silent: bool = False) -> None:
        if path in self.paths:
            return
        self.paths.append(path)
        try:
            if path.is_dir():
                size, category = "-", "folder"
            else:
                ctx = detect(path)
                size, category = human_size(ctx.size), ctx.category
        except OSError:
            size, category = "?", "?"
        self.file_tree.insert("", "end", values=(str(path), size, category))
        self.file_count.configure(text=f"{len(self.paths)} file{'s' if len(self.paths) != 1 else ''}")
        self._refresh_file_empty()
        if not silent:
            self._log(f"Added {path.name}")

    def _remove_selected(self) -> None:
        for item in self.file_tree.selection():
            values = self.file_tree.item(item, "values")
            self.paths = [p for p in self.paths if str(p) != values[0]]
            self.file_tree.delete(item)
        self.file_count.configure(text=f"{len(self.paths)} file{'s' if len(self.paths) != 1 else ''}")
        self._refresh_file_empty()

    def _clear_files(self) -> None:
        self.paths.clear()
        for item in self.file_tree.get_children():
            self.file_tree.delete(item)
        self.file_count.configure(text="0 files")
        self._refresh_file_empty()

    def _refresh_file_empty(self) -> None:
        if not hasattr(self, "files_empty"):
            return
        if self.paths:
            self._stack(self.file_tree, self.files_empty)
        else:
            self._stack(self.files_empty, self.file_tree)

    def _refresh_results_empty(self) -> None:
        if not hasattr(self, "results_empty"):
            return
        if self.results:
            self._stack(self.result_tree, self.results_empty)
        else:
            self._stack(self.results_empty, self.result_tree)

    def _settings(self) -> dict[str, Any]:
        preset = all_presets(self.config).get(self.preset_var.get())
        try:
            target = parse_size(self.target_var.get())
        except ValueError:
            target = preset.target if preset else parse_size("19.5MB")
        webhook = self.webhook_var.get().strip() if self.webhook_chip.get() else None
        if webhook == "@config":
            webhook = self.config.get("webhook_url") or ""
        elif webhook and webhook.startswith("env:"):
            webhook = os.environ.get(webhook[4:], "")
        return {
            "target": target,
            "mode": self.mode_var.get(),
            "out_dir": self.out_var.get().strip() or None,
            "strip_metadata": self.chips["strip"].get(),
            "split": self.chips["split"].get(),
            "recursive": self.chips["recursive"].get(),
            "sound": self.chips["sound"].get(),
            "notify": self.chips["notify"].get(),
            "webhook": webhook,
            "template": self.template_var.get().strip() or None,
            "conflict": self.conflict_var.get(),
            "preset": self.preset_var.get(),
            "jobs": max(1, int(self.jobs_var.get() or 1)),
            "dry_run": self.chips["dry"].get(),
            "dest_kind": self.dest_kind_var.get(),
            "chat_id": self.chat_id_var.get().strip(),
            "skip_existing": bool(self.config.get("skip_existing", False)),
        }

    # -------------------------------------------------------------- actions
    def _analyze(self) -> None:
        if not self.paths:
            messagebox.showinfo("WicKompress", "Add at least one file first.")
            return
        self.log.delete("1.0", "end")
        for path in self.paths:
            if path.is_dir():
                self._log(f"{path}  [folder]")
                continue
            try:
                ctx = detect(path)
                self._log(f"{ctx.name} | {ctx.category}/{ctx.extension or '-'} | "
                          f"{human_size(ctx.size)} | detected by {ctx.detected_by}")
            except OSError as exc:
                self._log(f"{path}: {exc}")

    def _compress(self) -> None:
        if self.busy:
            return
        if not self.paths:
            messagebox.showinfo("WicKompress", "Add at least one file first.")
            return
        settings = self._settings()
        if (settings["webhook"] and settings["dest_kind"] == "discord"
                and not is_webhook_url(settings["webhook"])):
            messagebox.showerror("WicKompress", "That does not look like a Discord webhook URL.")
            return
        settings["stop"] = threading.Event()
        settings["pause"] = threading.Event()
        self.compress_stop = settings["stop"]
        self.compress_pause = settings["pause"]
        self._set_busy(True)
        self._status("Compressing...", P.SIGNAL)
        self.log.delete("1.0", "end")
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        self.results = []
        self._refresh_results_empty()
        threading.Thread(target=self._worker, args=(settings,), daemon=True).start()
        self.after(120, self._poll)

    def _worker(self, settings: dict[str, Any], paths: list[Path] | None = None) -> None:
        def progress(index: int, total: int, file: Path) -> None:
            self.queue.put(("progress", (index, total, file.name)))

        def progress_detail(info: dict[str, Any]) -> None:
            self.queue.put(("progress_detail", info))

        try:
            results = compress_batch(
                paths if paths is not None else self.paths,
                target=settings["target"],
                mode=settings["mode"],
                out_dir=settings["out_dir"],
                strip_metadata=settings["strip_metadata"],
                split=settings["split"],
                recursive=settings["recursive"],
                template=settings["template"],
                conflict=settings["conflict"],
                preset=settings["preset"],
                jobs=settings["jobs"],
                stop_event=settings["stop"],
                pause_event=settings.get("pause"),
                skip_existing=settings["skip_existing"],
                dry_run=settings["dry_run"],
                progress=progress,
                progress_detail=progress_detail,
            )
            if settings["webhook"] and not settings["dry_run"]:
                kind = settings["dest_kind"] or destination_kind(settings["webhook"])
                self.queue.put(("log", f"Sending to {mask_destination(settings['webhook'])} [{kind}] ..."))
                files: list[Path] = []
                for result in results:
                    if result.ok and result.output:
                        for path in [result.output, *result.extra_outputs]:
                            if path.is_file() and not path.name.endswith(".wkmanifest.json"):
                                files.append(path)
                if files:
                    if kind == "discord":
                        for start in range(0, len(files), 10):
                            send_to_destination(kind, settings["webhook"], files[start: start + 10],
                                                chat_id=settings["chat_id"])
                    else:
                        send_to_destination(kind, settings["webhook"], files,
                                            chat_id=settings["chat_id"])
                # Webhook URLs are secrets: never persist them.
            self.queue.put(("done", (results, settings)))
        except Exception as exc:
            self.queue.put(("error", f"{type(exc).__name__}: {exc}"))

    def _poll(self) -> None:
        if not self._alive:
            return
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "progress":
                    index, total, name = payload
                    self.progress.configure(maximum=total, value=index)
                    self._status(f"{index}/{total}  {name[:24]}", P.SIGNAL)
                    self._log(f"[{index}/{total}] {name}")
                elif kind == "progress_detail":
                    info = payload
                    eta = f"ETA {info['eta_seconds']}s" if info.get("eta_seconds") else "finishing"
                    self._status(
                        f"{info['index']}/{info['total']}  {info['name'][:18]}  {eta}",
                        P.SIGNAL,
                    )
                elif kind in ("log", "watch"):
                    self._log(str(payload))
                    if kind == "watch":
                        self._feed(str(payload))
                elif kind == "watch_status":
                    self.watch_status.configure(text=str(payload))
                elif kind == "error":
                    self._log(f"ERROR: {payload}")
                    self._status("Error", P.DANGER)
                    self._retry_target = None
                    self._set_busy(False)
                elif kind == "bench_done":
                    self._render_benchmark(payload)
                elif kind == "bench_error":
                    self.bench_busy = False
                    self.bench_btn.configure(state="normal")
                    self.bench_summary.configure(text=f"Benchmark failed: {payload}",
                                                 fg=P.DANGER)
                elif kind == "done":
                    results, settings = payload
                    if self._retry_target is not None and results:
                        index = self._retry_target
                        if index < len(self.results):
                            self.results[index] = results[0]
                            self._log(f"Retry finished: {results[0].method}")
                        else:
                            self.results.extend(results)
                        self._retry_target = None
                    else:
                        self.results = results
                        self._retry_target = None
                    self._render_results()
                    for result in results:
                        for warning in result.errors:
                            self._log(f"warning {result.input.name}: {warning}")
                    totals = summary(results)
                    cancelled = sum(1 for r in results if r.cancelled)
                    prefix = "Plan: " if settings["dry_run"] else ""
                    message = (
                        f"{prefix}{totals['succeeded']}/{totals['files']} done - "
                        f"saved {human_size(totals['saved_bytes'])}"
                    )
                    if cancelled:
                        message += f" | {cancelled} cancelled"
                    self._status(message,
                                 P.MINT if totals["succeeded"] == totals["files"] else P.AMBER)
                    self._set_busy(False)
                    if settings["sound"]:
                        _beep()
                    if settings["notify"] and self.config.get("notifications", True):
                        self.desktop.notify("WicKompress finished", message)
                    if not settings["dry_run"]:
                        try:
                            run_history.append_run(results, target=settings["target"],
                                                   mode=settings["mode"], preset=settings["preset"])
                        except OSError:
                            pass
                    self._refresh_stats()
        except queue.Empty:
            pass
        self.after(120, self._poll)

    def _set_filter(self, name: str) -> None:
        self._filter = name
        for key, chip in self.filter_chips.items():
            chip.set(key == name)
        self._render_results()

    def _render_results(self) -> None:
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        for i, result in enumerate(self.results):
            if self._filter == "Lossless" and not (result.ok and result.lossless):
                continue
            if self._filter == "Lossy" and not (result.ok and not result.lossless):
                continue
            if self._filter == "Failed" and result.ok:
                continue
            tag = "failed" if not result.ok else ("lossless" if result.lossless else "lossy")
            self.result_tree.insert(
                "", "end", iid=str(i), tags=(tag,),
                values=(
                    result.input.name,
                    human_size(result.original_size),
                    human_size(result.final_size) if result.ok else "-",
                    f"{round((1 - result.final_size / max(1, result.original_size)) * 100)}%"
                    if result.ok else "-",
                    "yes" if result.lossless else "no",
                    result.method,
                ),
            )
        self._refresh_results_empty()

    def _on_result_select(self, *_: Any) -> None:
        selected = self.result_tree.selection()
        if not selected:
            return
        try:
            result = self.results[int(selected[0])]
        except (ValueError, IndexError):
            return
        self.log.delete("1.0", "end")
        self._log(render_details(result))

    def _compare_selected(self) -> None:
        selected = self.result_tree.selection()
        if not selected:
            messagebox.showinfo("WicKompress", "Select a result first.")
            return
        try:
            result = self.results[int(selected[0])]
        except (ValueError, IndexError):
            return
        if result.output is None or not result.output.is_file():
            messagebox.showinfo("WicKompress", "That result has no output file to compare.")
            return
        self.compare_original_var.set(str(result.input))
        self.compare_candidate_var.set(str(result.output))
        self._show_view("compare")
        self._run_compare()

    # ------------------------------------------------------------- watch mode
    def _feed(self, message: str) -> None:
        self.watch_feed.insert("end", message.rstrip() + "\n")
        self.watch_feed.see("end")

    def _start_watch(self) -> None:
        folder = self.watch_path_var.get().strip()
        if not folder or not Path(folder).is_dir():
            messagebox.showerror("WicKompress", "Choose an existing folder to watch.")
            return
        if self.watch_stop and not self.watch_stop.is_set():
            return
        settings = self._settings()
        self.watch_stop = threading.Event()
        self.watch_start_btn.configure(state="disabled")
        self.watch_stop_btn.configure(state="normal")
        self.watch_status.configure(text="Watching for new files...", fg=P.MINT)

        def on_event(event: str, message: str) -> None:
            self.queue.put(("watch", f"[{event}] {message}"))

        self.watch_thread = threading.Thread(
            target=self._watch_worker,
            args=(Path(folder), settings, self.watch_stop, on_event),
            daemon=True,
        )
        self.watch_thread.start()
        self._feed(f"Watching {folder}")

    def _watch_worker(self, folder: Path, settings: dict[str, Any],
                      stop: threading.Event, on_event: Callable[[str, str], None]) -> None:
        try:
            processed = watch_folder(
                [folder], target=settings["target"], mode=settings["mode"],
                out_dir=settings["out_dir"], interval=3.0,
                recursive=settings["recursive"], strip_metadata=settings["strip_metadata"],
                split=settings["split"], stop_event=stop, on_event=on_event,
            )
            self.queue.put(("watch_status", f"Stopped - {processed} processed"))
        except Exception as exc:
            self.queue.put(("watch", f"[error] {exc}"))
            self.queue.put(("watch_status", "Error"))

    def _stop_watch(self, *, silent: bool = False) -> None:
        if self.watch_stop:
            self.watch_stop.set()
        if silent:
            return
        self.watch_start_btn.configure(state="normal")
        self.watch_stop_btn.configure(state="disabled")
        self.watch_status.configure(text="Stopping...", fg=P.MUTED)

    # ----------------------------------------------------------- history view
    def _refresh_history(self) -> None:
        if not hasattr(self, "history_tree"):
            return
        for item in self.history_tree.get_children():
            self.history_tree.delete(item)
        filter_name = "All"
        if hasattr(self, "history_status_var"):
            filter_name = self.history_status_var.get() or "All"
            self._history_filter = filter_name
        status = None
        if filter_name == "OK":
            status = "ok"
        elif filter_name == "Failed":
            status = "failed"
        elif filter_name == "Cancelled":
            status = "cancelled"
        contains = ""
        if hasattr(self, "history_contains_var"):
            contains = self.history_contains_var.get().strip()
        try:
            entries = run_history.load_history(
                300, status=status, contains=contains or None,
            )
        except OSError:
            entries = []
        for entry in entries:
            ok = bool(entry.get("ok"))
            cancelled = bool(entry.get("cancelled"))
            state = "CANCEL" if cancelled else ("OK" if ok else "FAIL")
            tag = "fail" if (not ok or cancelled) else "ok"
            self.history_tree.insert(
                "", "end", tags=(tag,),
                values=(
                    run_history.format_time(entry.get("timestamp", 0)),
                    Path(entry.get("input", "?")).name,
                    state,
                    human_size(entry.get("final_size", 0)) if ok else "-",
                    entry.get("method", ""),
                ),
            )
        if entries:
            self._stack(self.history_tree, self.history_empty)
        else:
            self._stack(self.history_empty, self.history_tree)

    def _rerun_failed_history(self) -> None:
        if self.busy:
            messagebox.showinfo("WicKompress", "Wait for the current run to finish.")
            return
        try:
            paths = run_history.failed_inputs(limit=200)
        except OSError:
            paths = []
        if not paths:
            messagebox.showinfo("WicKompress", "No failed inputs found in history.")
            return
        settings = self._settings()
        settings["stop"] = threading.Event()
        settings["pause"] = threading.Event()
        self.compress_stop = settings["stop"]
        self.compress_pause = settings["pause"]
        self._set_busy(True)
        self._status(f"Rerunning {len(paths)} failed file(s)...", P.SIGNAL)
        self._log(f"Rerunning {len(paths)} failed file(s) from history")
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        self.results = []
        self._refresh_results_empty()
        self._show_view("compress")
        threading.Thread(target=self._worker, args=(settings, paths), daemon=True).start()
        self.after(120, self._poll)

    def _clear_history(self) -> None:
        if messagebox.askyesno("WicKompress", "Delete the entire run history?"):
            run_history.clear_history()
            self._refresh_history()
            self._refresh_stats()

    # ----------------------------------------------------------- presets view
    def _refresh_presets(self) -> None:
        if not hasattr(self, "preset_list"):
            return
        self.preset_list.delete(0, "end")
        for name in sorted(all_presets(self.config)):
            self.preset_list.insert("end", name)

    def _load_preset(self, *_: Any) -> None:
        selection = self.preset_list.curselection()
        if not selection:
            return
        preset = all_presets(self.config).get(self.preset_list.get(selection[0]))
        if not preset:
            return
        self.edit_name.set(preset.name)
        self.edit_target.set(str(preset.target))
        self.edit_mode.set(preset.mode)
        self.edit_desc.set(preset.description)

    def _save_preset(self) -> None:
        name = self.edit_name.get().strip()
        if not name:
            messagebox.showerror("WicKompress", "Give the preset a name.")
            return
        try:
            save_preset(name, target=self.edit_target.get(), mode=self.edit_mode.get(),
                        description=self.edit_desc.get(), config=self.config)
        except ValueError as exc:
            messagebox.showerror("WicKompress", str(exc))
            return
        self.config = load_config()
        self._refresh_presets()
        self._preset_combo.configure(values=sorted(all_presets(self.config)))
        if hasattr(self, "platform_tree"):
            self._refresh_platforms()
        messagebox.showinfo("WicKompress", f"Saved '{name}'.")

    def _delete_preset(self) -> None:
        selection = self.preset_list.curselection()
        if not selection:
            return
        name = self.preset_list.get(selection[0])
        delete_preset(name, self.config)
        self.config = load_config()
        self._refresh_presets()
        if hasattr(self, "_preset_combo"):
            self._preset_combo.configure(values=sorted(all_presets(self.config)))

    def _share_preset(self) -> None:
        selection = self.preset_list.curselection()
        if not selection:
            messagebox.showinfo("WicKompress", "Select a preset first.")
            return
        preset = all_presets(self.config).get(self.preset_list.get(selection[0]))
        if not preset:
            return
        code = sharecode.encode_preset(preset)
        self.clipboard_clear()
        self.clipboard_append(code)
        messagebox.showinfo(
            "Preset share code",
            f"Copied the code for '{preset.name}' to your clipboard:\n\n{code}",
        )

    def _import_preset(self) -> None:
        code = simpledialog.askstring("Import preset", "Paste a WKC-P1:... code:")
        if not code:
            return
        try:
            imported = sharecode.preset_from_code(code)
        except ValueError as exc:
            messagebox.showerror("WicKompress", str(exc))
            return
        save_preset(
            imported.name,
            target=imported.target,
            mode=imported.mode,
            description=imported.description,
            strip_metadata=imported.strip_metadata,
            split=imported.split,
            config=self.config,
        )
        self.config = load_config()
        self._refresh_presets()
        if hasattr(self, "_preset_combo"):
            self._preset_combo.configure(values=sorted(all_presets(self.config)))
        messagebox.showinfo("WicKompress", f"Imported preset '{imported.name}'.")

    # ----------------------------------------------------------- platforms view
    def _refresh_platforms(self) -> None:
        if not hasattr(self, "platform_tree"):
            return
        from ..core.platforms import all_platforms

        for item in self.platform_tree.get_children():
            self.platform_tree.delete(item)
        for platform in sorted(all_platforms().values(), key=lambda p: (p.group, p.label)):
            self.platform_tree.insert(
                "", "end", iid=platform.key,
                values=(platform.label, platform.group, human_size(platform.limit),
                        human_size(platform.target), platform.note),
            )

    def _on_platform_select(self, *_: Any) -> None:
        selected = self.platform_tree.selection()
        if not selected:
            return
        platform = get_platform(selected[0])
        if not platform:
            return
        self.platform_info.configure(
            text=f"{platform.label} - hard limit {human_size(platform.limit)}, "
                 f"safe target {human_size(platform.target)}. {platform.note}"
        )

    def _check_platform_file(self) -> None:
        selected = self.platform_tree.selection()
        if not selected:
            messagebox.showinfo("WicKompress", "Select a platform first.")
            return
        file = filedialog.askopenfilename(title="File to check")
        if not file:
            return
        platform = get_platform(selected[0])
        if not platform:
            return
        ok, message = check_file(file, platform)
        self.platform_info.configure(text=("PASS - " if ok else "CHECK - ") + message)
        title = "Fits" if ok else "Needs attention"
        messagebox.showinfo(title, message)

    def _use_platform_preset(self) -> None:
        selected = self.platform_tree.selection()
        if not selected:
            messagebox.showinfo("WicKompress", "Select a platform first.")
            return
        key = selected[0]
        self.platform_var.set(key)
        self.preset_var.set(key)
        self._on_preset()
        self.config["default_platform"] = key
        try:
            save_config(self.config)
        except OSError:
            pass
        self._show_view("compress")
        self._log(f"Platform set to {key}.")

    # ----------------------------------------------------------- benchmark view
    def _benchmark(self) -> None:
        if self.bench_busy:
            return
        file = self.bench_file_var.get().strip()
        if not file or not Path(file).is_file():
            messagebox.showerror("WicKompress", "Choose an existing file to benchmark.")
            return
        try:
            target = parse_size(self.bench_target_var.get())
        except ValueError:
            messagebox.showerror("WicKompress", "Invalid target size.")
            return
        self.bench_busy = True
        self.bench_btn.configure(state="disabled")
        self.bench_summary.configure(text=f"Benchmarking {Path(file).name} ...", fg=P.MUTED)

        def worker() -> None:
            try:
                report = benchmark(Path(file), target=target, mode=self.mode_var.get())
                self.queue.put(("bench_done", report))
            except Exception as exc:
                self.queue.put(("bench_error", f"{type(exc).__name__}: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _render_benchmark(self, report: Any) -> None:
        self.bench_busy = False
        self.bench_btn.configure(state="normal")
        for item in self.bench_tree.get_children():
            self.bench_tree.delete(item)
        for index, row in enumerate(report.ranked, 1):
            self.bench_tree.insert(
                "", "end",
                tags=("lossless" if row.lossless else "lossy",),
                values=(
                    f"{index}. {row.method}", human_size(row.size), f"{row.ratio}%",
                    human_size(row.saved), f"{row.elapsed:.2f}s",
                    "yes" if row.lossless else "no",
                    "-" if row.psnr is None else f"{row.psnr} dB",
                    "yes" if row.fits else "no",
                ),
            )
        if report.rows:
            self._stack(self.bench_tree, self.bench_empty)
        else:
            self._stack(self.bench_empty, self.bench_tree)
        winner = report.winner
        text = render_bench(report).splitlines()
        self.bench_summary.configure(
            text=("Winner: " + next((line for line in reversed(text)
                                     if line.startswith("Winner:")), "none"))
                 + (f"   |   {len(report.errors)} error(s)" if report.errors else ""),
            fg=P.MINT if winner else P.AMBER,
        )

    # --------------------------------------------------------------- compare
    def _run_compare(self) -> None:
        original, candidate = (self.compare_original_var.get().strip(),
                               self.compare_candidate_var.get().strip())
        if not original or not candidate or not Path(original).is_file() or not Path(candidate).is_file():
            messagebox.showerror("WicKompress", "Choose two existing image files.")
            return
        try:
            from PIL import Image  # type: ignore

            with Image.open(original) as a, Image.open(candidate) as b:
                a.load()
                b.load()
                self._compare_data["original"] = a.convert("RGB")
                self._compare_data["candidate"] = b.convert("RGB")
            result = compare_images(original, candidate)
            self._compare_data["result"] = result
        except Exception as exc:
            messagebox.showerror("WicKompress", f"Could not compare images: {exc}")
            return
        self._compare_data["divider"] = 0.5
        self._compare_data["zoom"] = 1.0
        self._show_view("compare")
        self._stack(self.compare_canvas, self.compare_empty)
        self.compare_canvas.update_idletasks()
        self.zoom_label.configure(text="100%")
        # Keep the toolbar compact; the full report is available via the CLI
        # ``compare`` command and the candidate's result details.
        self.compare_metrics.configure(text=(
            f"Saved {human_size(result.saved_bytes)} ({result.saved_percent}%)"
            f"    PSNR {result.psnr if result.psnr is not None else 'n/a'} dB"
            f"    SSIM {result.ssim if result.ssim is not None else 'n/a'}"
        ))
        self._render_compare()

    def _zoom_compare(self, delta: float) -> None:
        current = float(self._compare_data.get("zoom", 1.0))
        zoom = max(0.3, min(3.0, round(current + delta, 1)))
        self._compare_data["zoom"] = zoom
        self.zoom_label.configure(text=f"{int(zoom * 100)}%")
        self._render_compare()

    def _divider_press(self, event: Any) -> None:
        if "original" not in self._compare_data:
            return
        width = max(1, self.compare_canvas.winfo_width())
        self._compare_data["divider"] = min(1.0, max(0.0, event.x / width))
        self._render_compare()

    def _divider_drag(self, event: Any) -> None:
        if "original" not in self._compare_data:
            return
        width = max(1, self.compare_canvas.winfo_width())
        self._compare_data["divider"] = min(1.0, max(0.0, event.x / width))
        self._render_compare()

    def _render_compare(self) -> None:
        data = self._compare_data
        if "original" not in data or "candidate" not in data:
            return
        try:
            from PIL import Image, ImageTk  # type: ignore

            canvas = self.compare_canvas
            # A hidden or not-yet-laid-out canvas reports tiny dimensions.  Draw
            # at a sensible fallback size; <Configure> will redraw it at the real
            # size as soon as the view is mapped.
            cw = max(300, canvas.winfo_width())
            ch = max(200, canvas.winfo_height())
            zoom = float(data.get("zoom", 1.0))
            divider = float(data.get("divider", 0.5))
            original, candidate = data["original"], data["candidate"]
            base_w = min(max(120, cw - 24), int(original.width * zoom))
            base_h = min(max(120, ch - 24), int(original.height * zoom))
            ratio = min(base_w / max(1, original.width), base_h / max(1, original.height))
            size = (max(1, int(original.width * ratio)), max(1, int(original.height * ratio)))
            left = original.resize(size, Image.Resampling.LANCZOS)
            right = candidate.resize(size, Image.Resampling.LANCZOS)
            split = int(size[0] * divider)
            composite = Image.new("RGB", size, (20, 26, 38))
            composite.paste(right.crop((0, 0, split, size[1])), (0, 0))
            composite.paste(left.crop((split, 0, size[0], size[1])), (split, 0))
            photo = ImageTk.PhotoImage(composite)
            data["photo"] = photo  # keep a reference
            canvas.delete("all")
            canvas.create_image(cw / 2, ch / 2, image=photo, anchor="center")
            x = cw / 2 - size[0] / 2 + split
            canvas.create_line(x, ch / 2 - size[1] / 2, x, ch / 2 + size[1] / 2,
                               fill=P.SIGNAL, width=2)
            canvas.create_polygon(
                x - 8, ch / 2 - 8, x + 8, ch / 2 - 8, x, ch / 2 + 6, fill=P.SIGNAL)
            canvas.create_text(cw / 2 - size[0] / 2 + 8, ch / 2 - size[1] / 2 + 12,
                               text="COMPRESSED", anchor="nw", font=fonts(self)["tiny"],
                               fill=P.ON_ACCENT)
            canvas.create_text(cw / 2 + size[0] / 2 - 8, ch / 2 - size[1] / 2 + 12,
                               text="ORIGINAL", anchor="ne", font=fonts(self)["tiny"],
                               fill=P.ON_ACCENT)
        except Exception:
            pass

    def _save_diff(self) -> None:
        result = self._compare_data.get("result")
        if result is None:
            messagebox.showinfo("WicKompress", "Run a comparison first.")
            return
        out = filedialog.asksaveasfilename(title="Save difference image",
                                           defaultextension=".png",
                                           filetypes=[("PNG image", "*.png")])
        if not out:
            return
        try:
            make_diff_image(result.original, result.candidate, Path(out))
            messagebox.showinfo("WicKompress", f"Difference image saved to {out}")
        except Exception as exc:
            messagebox.showerror("WicKompress", f"Could not save difference image: {exc}")

    # --------------------------------------------------------------- statistics
    def _refresh_stats(self) -> None:
        if not hasattr(self, "stat_cards"):
            return
        try:
            entries = run_history.load_history(100_000)
        except OSError:
            entries = []
        stats = compute_stats(entries)
        self.stat_cards["files"].set(str(stats.files))
        self.stat_cards["saved"].set(human_size(stats.saved_bytes, precision=0))
        self.stat_cards["lossless"].set(
            f"{round(stats.lossless / max(1, stats.succeeded) * 100)}%")
        self.stat_cards["success"].set(f"{stats.success_rate}%")
        self.stat_cards["streak"].set(f"{stats.streak} day{'s' if stats.streak != 1 else ''}")
        self.day_chart.set([(point.label, point.files) for point in stats.by_day])
        self.method_chart.set([(bucket.label, bucket.saved) for bucket in stats.by_method])
        self.category_chart.set([(bucket.label, bucket.files) for bucket in stats.by_category])
        self.stats_note.configure(text=(
            f"{stats.succeeded} succeeded, {stats.failed} failed | "
            f"{stats.saved_percent}% overall | avg {stats.avg_elapsed}s/file"
        ))

    # --------------------------------------------------------------- misc
    def _refresh_status(self) -> None:
        self.bar_status.configure(text="Ready to compress")


def launch() -> None:
    """Create the Tk root window and start the main loop."""
    root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()  # type: ignore[misc]
    try:
        root.call("tk", "scaling", 1.15)
    except tk.TclError:
        pass
    from .theme import set_theme

    try:
        set_theme(load_config().get("theme", "dark"), root)
    except (ValueError, tk.TclError):
        pass
    root.wickompress_app = WicKompressApp(root)  # type: ignore[attr-defined]
    root.mainloop()


if __name__ == "__main__":  # pragma: no cover
    launch()
