"""Design system for WicKompress.

An instrument-panel look with two palettes (dark and light), drawn entirely
with Tk primitives so the app has no image-asset dependency.  All colours come
from the mutable module-level :data:`P` palette; changing the theme updates the
same object, so existing widgets redraw with the new colours.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any, Callable

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk


@dataclass
class Palette:
    BG: str
    PANEL: str
    ELEV: str
    LINE: str
    TEXT: str
    MUTED: str
    FAINT: str
    SIGNAL: str
    SIGNAL_D: str
    MINT: str
    AMBER: str
    DANGER: str
    SELECT: str
    ON_ACCENT: str
    SUBTLE: str
    HOVER: str
    PRESSED: str
    HEADING_ACTIVE: str
    GHOST_HOVER: str


THEMES: dict[str, Palette] = {
    "dark": Palette(
        BG="#0E1420", PANEL="#151D2C", ELEV="#1C2638", LINE="#2A344A",
        TEXT="#E7EDF8", MUTED="#8B99B2", FAINT="#5D6B85",
        SIGNAL="#FF8A5B", SIGNAL_D="#D96B41", MINT="#4FE0B0",
        AMBER="#FFC46B", DANGER="#FF6B81", SELECT="#243149",
        ON_ACCENT="#10141C", SUBTLE="#17202F", HOVER="#212C3E",
        PRESSED="#243044", HEADING_ACTIVE="#222D40", GHOST_HOVER="#202B3D",
    ),
    "light": Palette(
        BG="#F3F6FB", PANEL="#FFFFFF", ELEV="#EDF1F8", LINE="#D6DEEC",
        TEXT="#142033", MUTED="#5E6C85", FAINT="#8592A8",
        SIGNAL="#E26132", SIGNAL_D="#C34D22", MINT="#0D9B75",
        AMBER="#A86F00", DANGER="#CE3B57", SELECT="#DCE7F8",
        ON_ACCENT="#FFFFFF", SUBTLE="#E9EEF7", HOVER="#E2E9F4",
        PRESSED="#D5DFEF", HEADING_ACTIVE="#E7EDF7", GHOST_HOVER="#E5EBF4",
    ),
}

P = Palette(**asdict(THEMES["dark"]))
THEME_NAME = "dark"
_ROOT: tk.Misc | None = None
_FONT_CACHE: dict[str, tkfont.Font] = {}


def set_theme(name: str, root: tk.Misc | None = None) -> str:
    """Switch the active palette in place and refresh ttk styles."""
    global THEME_NAME, _ROOT
    if name not in THEMES:
        raise ValueError(f"Unknown theme {name!r}")
    THEME_NAME = name
    _ROOT = root or _ROOT
    source = asdict(THEMES[name])
    for field in fields(Palette):
        setattr(P, field.name, source[field.name])
    if _ROOT is not None:
        setup_styles(_ROOT)
    return name


def toggle_theme(root: tk.Misc | None = None) -> str:
    return set_theme("light" if THEME_NAME == "dark" else "dark", root)


def _family(root: tk.Misc, *names: str) -> str:
    families = {f.lower() for f in tkfont.families(root)}
    for name in names:
        if name.lower() in families:
            return name
    return "Segoe UI"


def clear_font_cache() -> None:
    """Drop cached fonts (needed when a Tk root is destroyed and recreated)."""
    _FONT_CACHE.clear()


def fonts(root: tk.Misc) -> dict[str, tkfont.Font]:
    if "body" in _FONT_CACHE:
        return _FONT_CACHE
    ui = _family(root, "Segoe UI Variable Text", "Segoe UI", "Tahoma")
    mono = _family(root, "Cascadia Mono", "Consolas", "Lucida Console")
    _FONT_CACHE.update(
        body=tkfont.Font(root=root, family=ui, size=10),
        small=tkfont.Font(root=root, family=ui, size=9),
        tiny=tkfont.Font(root=root, family=ui, size=8),
        bold=tkfont.Font(root=root, family=ui, size=10, weight="bold"),
        title=tkfont.Font(root=root, family=ui, size=17, weight="bold"),
        heading=tkfont.Font(root=root, family=ui, size=11, weight="bold"),
        mono=tkfont.Font(root=root, family=mono, size=10),
        mono_sm=tkfont.Font(root=root, family=mono, size=9),
        mono_big=tkfont.Font(root=root, family=mono, size=15, weight="bold"),
        button=tkfont.Font(root=root, family=ui, size=10, weight="bold"),
        symbol=tkfont.Font(root=root, family="Segoe UI Symbol", size=12),
    )
    return _FONT_CACHE


def setup_styles(root: tk.Misc) -> None:
    """Configure the ttk widgets we still use (trees, entries, progress)."""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    f = fonts(root)
    style.configure(
        ".", background=P.BG, foreground=P.TEXT, bordercolor=P.LINE,
        lightcolor=P.LINE, darkcolor=P.LINE, focuscolor=P.BG,
        font=f["body"], selectbackground=P.SIGNAL, selectforeground=P.ON_ACCENT,
    )
    style.configure("App.TFrame", background=P.BG)
    style.configure("Card.TFrame", background=P.PANEL, borderwidth=1, relief="flat")
    style.configure(
        "TEntry", fieldbackground=P.ELEV, foreground=P.TEXT, insertcolor=P.TEXT,
        padding=(10, 7), borderwidth=1, relief="flat", font=f["body"],
    )
    style.map("TEntry", bordercolor=[("focus", P.SIGNAL)], fieldbackground=[("disabled", P.PANEL)])
    style.configure(
        "TCombobox", fieldbackground=P.ELEV, foreground=P.TEXT, background=P.ELEV,
        arrowcolor=P.MUTED, padding=(10, 7), borderwidth=1, relief="flat", font=f["body"],
    )
    style.map("TCombobox", bordercolor=[("focus", P.SIGNAL)], fieldbackground=[("disabled", P.PANEL)])
    style.configure(
        "Treeview", background=P.PANEL, fieldbackground=P.PANEL, foreground=P.TEXT,
        rowheight=32, borderwidth=0, font=f["body"],
    )
    style.map("Treeview", background=[("selected", P.SELECT)], foreground=[("selected", P.TEXT)])
    style.configure(
        "Treeview.Heading", background=P.ELEV, foreground=P.MUTED,
        font=f["small"], borderwidth=0, padding=(12, 9),
    )
    style.map("Treeview.Heading", background=[("active", P.HEADING_ACTIVE)], foreground=[("active", P.TEXT)])
    style.configure(
        "Vertical.TScrollbar", background=P.ELEV, troughcolor=P.BG, bordercolor=P.BG,
        arrowcolor=P.MUTED, darkcolor=P.ELEV, lightcolor=P.ELEV, width=10,
    )
    style.configure(
        "Horizontal.TScrollbar", background=P.ELEV, troughcolor=P.BG, bordercolor=P.BG,
        arrowcolor=P.MUTED, width=10,
    )
    style.configure(
        "Horizontal.TProgressbar", troughcolor=P.ELEV, background=P.SIGNAL,
        bordercolor=P.ELEV, thickness=6, borderwidth=0,
    )
    style.configure(
        "Vertical.TProgressbar", troughcolor=P.ELEV, background=P.SIGNAL,
        bordercolor=P.ELEV, thickness=6, borderwidth=0,
    )


# --- drawing helpers -------------------------------------------------------
def rounded_rect(
    canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
    radius: float = 10, *, tags: Any = None, **kw: Any,
) -> None:
    """Draw a rounded rectangle using only canvas primitives."""
    r = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    common = dict(tags=tags, **kw)
    canvas.create_arc(x1, y1, x1 + 2 * r, y1 + 2 * r, start=90, extent=90, style="pieslice", **common)
    canvas.create_arc(x2 - 2 * r, y1, x2, y1 + 2 * r, start=0, extent=90, style="pieslice", **common)
    canvas.create_arc(x1, y2 - 2 * r, x1 + 2 * r, y2, start=180, extent=90, style="pieslice", **common)
    canvas.create_arc(x2 - 2 * r, y2 - 2 * r, x2, y2, start=270, extent=90, style="pieslice", **common)
    canvas.create_rectangle(x1 + r, y1, x2 - r, y2, **common)
    canvas.create_rectangle(x1, y1 + r, x2, y2 - r, **common)


class Button(tk.Canvas):
    """A flat pill button with hover/press states and keyboard support."""

    def __init__(
        self, master: tk.Misc, text: str, command: Callable[[], None] | None = None,
        *, kind: str = "secondary", width: int | None = None, height: int = 34,
        radius: int = 9, pad: int = 18, font_key: str = "button",
        bg: str | None = None, **kw: Any,
    ) -> None:
        super().__init__(master, bg=bg or P.BG, bd=0, highlightthickness=0,
                         height=height, cursor="hand2", takefocus=True, **kw)
        self._text = text
        self._command = command
        self._kind = kind
        self._radius = radius
        self._pad = pad
        self._font = fonts(master)[font_key]
        self._hover = self._pressed = False
        self._enabled = True
        self.configure(width=width or (self._font.measure(text) + 2 * pad))
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Return>", lambda e: self.invoke())
        self.bind("<space>", lambda e: self.invoke())
        self.bind("<FocusIn>", lambda e: self._draw())
        self.bind("<FocusOut>", lambda e: self._draw())
        self._draw()

    def _enter(self, *_: Any) -> None:
        self._hover = True
        self._draw()

    def _leave(self, *_: Any) -> None:
        self._hover = self._pressed = False
        self._draw()

    def _press(self, *_: Any) -> None:
        if self._enabled:
            self._pressed = True
            self._draw()

    def _release(self, *_: Any) -> None:
        if self._pressed and self._enabled:
            self.invoke()
        self._pressed = False
        self._draw()

    def invoke(self) -> None:
        if self._enabled and self._command:
            self._command()

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if cnf and isinstance(cnf, dict):
            kw = {**cnf, **kw}
        if "text" in kw:
            self._text = kw.pop("text")
            self.configure(width=self._font.measure(self._text) + 2 * self._pad)
        if "command" in kw:
            self._command = kw.pop("command")
        if "state" in kw:
            state = kw.pop("state")
            self._enabled = state != "disabled"
            kw["cursor"] = "hand2" if self._enabled else "arrow"
        if "kind" in kw:
            self._kind = kw.pop("kind")
        return super().configure(**kw)

    def _palette(self) -> tuple[str, str, str | None]:
        if not self._enabled:
            return P.ELEV, P.FAINT, None
        if self._kind == "primary":
            return (P.SIGNAL_D if self._pressed else P.SIGNAL, P.ON_ACCENT,
                    P.SIGNAL if self.focus_get() == self else None)
        if self._kind == "ghost":
            fill = P.GHOST_HOVER if self._hover or self._pressed else "transparent"
            return fill, P.TEXT, P.SIGNAL if self._hover else None
        fill = P.PRESSED if self._pressed else (P.HOVER if self._hover else P.ELEV)
        return fill, P.TEXT, P.SIGNAL if self._hover or self.focus_get() == self else None

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4 or h < 4:
            return
        fill, fg, outline = self._palette()
        self.delete("all")
        if fill != "transparent":
            rounded_rect(self, 1, 1, w - 2, h - 2, self._radius,
                         tags="bg", fill=fill, outline=outline or fill, width=1)
        self.create_text(w / 2, h / 2 + 1, text=self._text, font=self._font, fill=fg, tags="label")


class Chip(tk.Canvas):
    """A compact toggle that reads like a modern filter/toggle chip."""

    def __init__(
        self, master: tk.Misc, text: str, *, value: bool = False,
        command: Callable[[bool], None] | None = None, bg: str | None = None, **kw: Any,
    ) -> None:
        font = fonts(master)["small"]
        super().__init__(master, bg=bg or P.BG, bd=0, highlightthickness=0,
                         height=28, width=font.measure(text) + 30, cursor="hand2", **kw)
        self._text, self._value, self._command = text, bool(value), command
        self._font, self._hover = font, False
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._hover_change(True))
        self.bind("<Leave>", lambda e: self._hover_change(False))
        self.bind("<Button-1>", lambda e: self.toggle())
        self._draw()

    def _hover_change(self, value: bool) -> None:
        self._hover = value
        self._draw()

    def get(self) -> bool:
        return self._value

    def set(self, value: bool) -> None:
        self._value = bool(value)
        self._draw()

    def toggle(self) -> None:
        self._value = not self._value
        self._draw()
        if self._command:
            self._command(self._value)

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4:
            return
        fill = P.SIGNAL if self._value else (P.ELEV if self._hover else P.PANEL)
        fg = P.ON_ACCENT if self._value else (P.TEXT if self._hover else P.MUTED)
        outline = P.SIGNAL if self._value else P.LINE
        self.delete("all")
        rounded_rect(self, 1, 1, w - 2, h - 2, 8, fill=fill, outline=outline, width=1)
        self.create_oval(10, h / 2 - 3, 16, h / 2 + 3,
                         fill=P.ON_ACCENT if self._value else P.FAINT)
        self.create_text(w / 2 + 5, h / 2, text=self._text, font=self._font, fill=fg)


class Card(tk.Frame):
    """A titled panel with a hairline border and consistent inner padding."""

    def __init__(
        self, master: tk.Misc, title: str | None = None,
        subtitle: str | None = None, *, pad: int = 16, **kw: Any,
    ) -> None:
        super().__init__(master, bg=P.PANEL, highlightbackground=P.LINE,
                         highlightthickness=1, bd=0, **kw)
        self.body = tk.Frame(self, bg=P.PANEL, highlightthickness=0)
        if title:
            header = tk.Frame(self, bg=P.PANEL)
            header.pack(fill="x", padx=pad, pady=(pad, 0))
            tk.Label(header, text=title, bg=P.PANEL, fg=P.TEXT,
                     font=fonts(master)["heading"]).pack(side="left")
            if subtitle:
                tk.Label(header, text=subtitle, bg=P.PANEL, fg=P.FAINT,
                         font=fonts(master)["small"]).pack(side="left", padx=(10, 0))
            self.header = header
        self.body.pack(fill="both", expand=True, padx=pad,
                       pady=(pad if not title else 12, pad))


class EmptyState(tk.Canvas):
    """A friendly placeholder shown when a table has no rows."""

    def __init__(
        self, master: tk.Misc, *, icon: str = "compress", title: str,
        subtitle: str = "", width: int = 420, height: int = 130, **kw: Any,
    ) -> None:
        super().__init__(master, width=width, height=height, bg=P.PANEL,
                         bd=0, highlightthickness=0, **kw)
        self._icon_name, self._title, self._subtitle = icon, title, subtitle
        self._icon = glyph(self, icon, size=34, color=P.FAINT, bg=P.ELEV)
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8 or h < 8:
            return
        self.delete("all")
        rounded_rect(self, 2, 2, w - 3, h - 3, 12, fill=P.ELEV, outline=P.LINE, width=1)
        self.create_window(w / 2, 18, window=self._icon, anchor="n")
        self.create_text(w / 2, h / 2 + 18, text=self._title, font=fonts(self)["heading"],
                         fill=P.MUTED)
        if self._subtitle:
            self.create_text(w / 2, h / 2 + 40, text=self._subtitle,
                             font=fonts(self)["small"], fill=P.FAINT)


class Progress(tk.Canvas):
    """A smoothly animated progress bar with a live percentage readout."""

    def __init__(self, master: tk.Misc, *, width: int = 170, height: int = 22,
                 bg: str | None = None, **kw: Any) -> None:
        super().__init__(master, width=width, height=height, bg=bg or P.BG,
                         bd=0, highlightthickness=0, **kw)
        self._maximum = 100.0
        self._value = 0.0
        self._shown = 0.0
        self._timer: str | None = None
        self.bind("<Configure>", lambda e: self._draw())
        self._animate()

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if cnf and isinstance(cnf, dict):
            kw = {**cnf, **kw}
        maximum = kw.pop("maximum", None)
        value = kw.pop("value", None)
        if maximum is not None:
            self._maximum = max(1.0, float(maximum))
        if value is not None:
            self._value = max(0.0, min(float(value), self._maximum))
            if not self._timer:
                self._animate()
        return super().configure(**kw)

    def __getitem__(self, key: str) -> Any:  # type: ignore[override]
        if key == "value":
            return self._value
        if key == "maximum":
            return self._maximum
        return super().__getitem__(key)

    def _animate(self) -> None:
        target = self._value / self._maximum if self._maximum else 0.0
        delta = target - self._shown
        if abs(delta) > 0.002:
            self._shown += delta * 0.28
            self._timer = self.after(24, self._animate)
        else:
            self._shown = target
            self._timer = None
        self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8:
            return
        self.delete("all")
        bar_h = 6
        y1, y2 = h / 2 - bar_h / 2, h / 2 + bar_h / 2
        rounded_rect(self, 1, y1, w - 46, y2, bar_h / 2, fill=P.ELEV, outline=P.ELEV)
        filled = max(0.0, min(1.0, self._shown)) * (w - 47)
        if filled > 1:
            rounded_rect(self, 1, y1, 1 + filled, y2, bar_h / 2, fill=P.SIGNAL, outline=P.SIGNAL)
        pct = int(round(self._shown * 100))
        self.create_text(w - 6, h / 2, text=f"{pct}%", anchor="e",
                         font=fonts(self)["small"], fill=P.MUTED)


class StatCard(tk.Canvas):
    """A KPI tile used by the statistics view."""

    def __init__(self, master: tk.Misc, label: str, value: str = "0",
                 *, accent: str | None = None, width: int = 168, height: int = 86,
                 bg: str | None = None, **kw: Any) -> None:
        super().__init__(master, width=width, height=height, bg=bg or P.BG,
                         bd=0, highlightthickness=0, **kw)
        self._label, self._value = label, value
        self._accent = accent or P.SIGNAL
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    def set(self, value: str) -> None:
        self._value = str(value)
        self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8:
            return
        self.delete("all")
        rounded_rect(self, 1, 1, w - 2, h - 2, 10, fill=P.PANEL, outline=P.LINE, width=1)
        self.create_rectangle(1, 10, 4, h - 10, fill=self._accent, outline="")
        self.create_text(16, 20, text=self._label.upper(), anchor="w",
                         font=fonts(self)["tiny"], fill=P.MUTED)
        self.create_text(16, h - 20, text=self._value, anchor="w",
                         font=fonts(self)["mono_big"], fill=P.TEXT)


class BarChart(tk.Canvas):
    """Horizontal bars for a list of ``(label, value)`` pairs."""

    def __init__(self, master: tk.Misc, data: list[tuple[str, int]] | None = None,
                 *, bg: str | None = None, color: str | None = None,
                 formatter: Callable[[int], str] | None = None,
                 width: int = 420, height: int = 220, **kw: Any) -> None:
        super().__init__(master, width=width, height=height, bg=bg or P.PANEL,
                         bd=0, highlightthickness=0, **kw)
        self._data = data or []
        self._color = color or P.SIGNAL
        self._formatter = formatter or str
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    def set(self, data: list[tuple[str, int]]) -> None:
        self._data = data
        self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 40 or h < 20:
            return
        self.delete("all")
        if not self._data:
            self.create_text(w / 2, h / 2, text="No data yet", font=fonts(self)["small"], fill=P.FAINT)
            return
        maximum = max(value for _, value in self._data) or 1
        row_h = min(34, max(22, (h - 10) / len(self._data)))
        font = fonts(self)
        for index, (label, value) in enumerate(self._data):
            y = 8 + index * row_h
            self.create_text(4, y + 8, text=str(label)[:26], anchor="w",
                             font=font["small"], fill=P.MUTED)
            bar_y = y + 18
            bar_x, bar_w = 4, max(10, w - 100)
            rounded_rect(self, bar_x, bar_y, bar_x + bar_w, bar_y + 8, 4,
                         fill=P.ELEV, outline=P.ELEV)
            filled = max(2, int(value / maximum * bar_w))
            rounded_rect(self, bar_x, bar_y, bar_x + filled, bar_y + 8, 4,
                         fill=self._color, outline=self._color)
            self.create_text(w - 4, bar_y + 4, text=self._formatter(value), anchor="e",
                             font=font["mono_sm"], fill=P.TEXT)


class DayChart(tk.Canvas):
    """A compact vertical bar chart for daily activity."""

    def __init__(self, master: tk.Misc, points: list[tuple[str, int]] | None = None,
                 *, bg: str | None = None, width: int = 420, height: int = 150, **kw: Any) -> None:
        super().__init__(master, width=width, height=height, bg=bg or P.PANEL,
                         bd=0, highlightthickness=0, **kw)
        self._points = points or []
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    def set(self, points: list[tuple[str, int]]) -> None:
        self._points = points
        self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 40 or h < 20:
            return
        self.delete("all")
        if not self._points:
            self.create_text(w / 2, h / 2, text="No activity yet", font=fonts(self)["small"], fill=P.FAINT)
            return
        maximum = max(value for _, value in self._points) or 1
        slot = w / len(self._points)
        bar_w = max(4, min(22, slot * 0.6))
        baseline = h - 24
        font = fonts(self)
        for index, (label, value) in enumerate(self._points):
            x = index * slot + slot / 2
            height = int(value / maximum * (baseline - 14))
            if height > 0:
                rounded_rect(self, x - bar_w / 2, baseline - height,
                             x + bar_w / 2, baseline, 3,
                             fill=P.MINT if value else P.ELEV,
                             outline=P.MINT if value else P.ELEV)
            self.create_text(x, baseline + 14, text=label, font=font["tiny"], fill=P.FAINT)
            if value:
                self.create_text(x, baseline - height - 8, text=str(value),
                                 font=font["tiny"], fill=P.MUTED)


def labeled(master: tk.Misc, label: str, widget: tk.Misc) -> tk.Frame:
    """A small vertical label + widget group used in settings rows."""
    background = master["bg"] if "bg" in master.keys() else P.BG
    frame = tk.Frame(master, bg=background)
    tk.Label(frame, text=label, bg=background, fg=P.MUTED,
             font=fonts(master)["small"]).pack(anchor="w", pady=(0, 5))
    widget.pack(in_=frame, fill="x")
    return frame


def glyph(master: tk.Misc, name: str, *, color: str | None = None, size: int = 18,
          bg: str | None = None) -> tk.Canvas:
    """Draw one of the small navigation/feature icons."""
    color = color or P.MUTED
    background = bg or P.BG
    c = tk.Canvas(master, width=size, height=size, bg=background, bd=0, highlightthickness=0)
    s = size
    if name == "compress":
        for i, frac in enumerate((0.85, 0.62, 0.4)):
            y = s * (0.28 + i * 0.22)
            c.create_line(s * 0.18, y, s * frac, y, fill=color, width=2)
        c.create_polygon(s * 0.74, s * 0.18, s * 0.9, s * 0.5, s * 0.58, s * 0.5, fill=color)
    elif name == "watch":
        c.create_oval(s * 0.18, s * 0.18, s * 0.82, s * 0.82, outline=color, width=2)
        c.create_line(s * 0.5, s * 0.5, s * 0.5, s * 0.28, fill=color, width=2)
        c.create_line(s * 0.5, s * 0.5, s * 0.68, s * 0.58, fill=color, width=2)
    elif name == "history":
        for i in range(3):
            y = s * (0.3 + i * 0.2)
            c.create_line(s * 0.22, y, s * 0.78, y, fill=color, width=2)
            c.create_oval(s * 0.16, y - 3, s * 0.22, y + 3, fill=color)
    elif name == "presets":
        for i, x in enumerate((0.38, 0.62)):
            y = s * (0.32 + i * 0.3)
            c.create_line(s * 0.18, y, s * 0.82, y, fill=color, width=2)
            c.create_oval(s * x - 5, y - 5, s * x + 5, y + 5, fill=background, outline=color, width=2)
    elif name == "compare":
        c.create_rectangle(s * 0.14, s * 0.2, s * 0.86, s * 0.8, outline=color, width=2)
        c.create_line(s * 0.5, s * 0.2, s * 0.5, s * 0.8, fill=color, width=2)
        c.create_polygon(s * 0.34, s * 0.42, s * 0.34, s * 0.58, s * 0.46, s * 0.5, fill=color)
        c.create_polygon(s * 0.66, s * 0.42, s * 0.66, s * 0.58, s * 0.54, s * 0.5, fill=color)
    elif name == "benchmark":
        for i, height in enumerate((0.28, 0.5, 0.72)):
            x = s * (0.22 + i * 0.26)
            c.create_rectangle(x, s * (0.82 - height), x + s * 0.14, s * 0.82,
                               outline=color, width=2)
        c.create_line(s * 0.14, s * 0.84, s * 0.9, s * 0.84, fill=color, width=2)
    elif name == "stats":
        c.create_line(s * 0.16, s * 0.8, s * 0.16, s * 0.24, fill=color, width=2)
        c.create_line(s * 0.16, s * 0.8, s * 0.88, s * 0.8, fill=color, width=2)
        for i, x in enumerate((0.3, 0.5, 0.7)):
            c.create_line(s * x, s * 0.8, s * x, s * (0.5 - i * 0.08), fill=color, width=3)
    elif name == "platforms":
        c.create_oval(s * 0.16, s * 0.3, s * 0.84, s * 0.82, outline=color, width=2)
        c.create_line(s * 0.16, s * 0.52, s * 0.84, s * 0.52, fill=color, width=2)
        c.create_line(s * 0.5, s * 0.3, s * 0.5, s * 0.82, fill=color, width=2)
    elif name == "logo":
        rounded_rect(c, 1, 1, s - 2, s - 2, 5, fill=P.SIGNAL, outline=P.SIGNAL)
        c.create_polygon(s * 0.30, s * 0.34, s * 0.30, s * 0.66, s * 0.50, s * 0.5, fill=P.ON_ACCENT)
        c.create_polygon(s * 0.70, s * 0.34, s * 0.70, s * 0.66, s * 0.50, s * 0.5, fill=P.ON_ACCENT)
    return c


__all__ = [
    "Palette", "THEMES", "P", "THEME_NAME", "set_theme", "toggle_theme",
    "fonts", "setup_styles", "rounded_rect", "Button", "Chip", "Card",
    "EmptyState", "Progress", "StatCard", "BarChart", "DayChart",
    "labeled", "glyph",
]
