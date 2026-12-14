"""Optional desktop integration: system tray and notifications.

Everything degrades gracefully.  If ``pystray`` is missing, notifications fall
back to a short system beep and "minimize to tray" simply minimizes the window.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from PIL import Image, ImageDraw

try:  # optional
    import pystray  # type: ignore

    TRAY_AVAILABLE = True
except Exception:  # pragma: no cover - platform dependent
    pystray = None  # type: ignore[assignment]
    TRAY_AVAILABLE = False


def tray_image(size: int = 64) -> Image.Image:
    """Generate the tray icon in memory (no asset files to ship)."""
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = int(size * 0.08)
    draw.rounded_rectangle(
        (margin, margin, size - margin, size - margin),
        radius=int(size * 0.22),
        fill=(255, 138, 91, 255),
    )
    cx = size / 2
    for direction in (-1, 1):
        x = cx + direction * size * 0.18
        draw.polygon(
            [
                (x + direction * size * 0.10, size * 0.30),
                (x + direction * size * 0.10, size * 0.70),
                (cx, size * 0.50),
            ],
            fill=(16, 20, 28, 255),
        )
    return image


class DesktopIntegration:
    """Owns the tray icon and forwards notifications to the desktop."""

    def __init__(self, title: str = "WicKompress") -> None:
        self.title = title
        self._icon: Any | None = None
        self._window: Any | None = None
        self._on_quit: Callable[[], None] | None = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return TRAY_AVAILABLE

    @property
    def running(self) -> bool:
        return self._icon is not None

    def start(self, window: Any, on_quit: Callable[[], None] | None = None) -> bool:
        """Start a detached tray icon wired to the given Tk window."""
        if not TRAY_AVAILABLE or self._icon is not None:
            return False
        self._window = window
        self._on_quit = on_quit

        def show(icon: Any = None, item: Any = None) -> None:
            if self._window is not None:
                try:
                    self._window.after(0, self._restore)
                except Exception:
                    pass

        def quit_app(icon: Any = None, item: Any = None) -> None:
            if self._window is not None:
                try:
                    self._window.after(0, self._quit)
                except Exception:
                    pass

        menu = pystray.Menu(
            pystray.MenuItem("Show WicKompress", show, default=True),
            pystray.MenuItem("Quit", quit_app),
        )
        icon = pystray.Icon("wickompress", tray_image(), self.title, menu)
        try:
            icon.run_detached()
        except Exception:
            return False
        self._icon = icon
        return True

    def _restore(self) -> None:
        if self._window is None:
            return
        try:
            self._window.deiconify()
            self._window.lift()
            self._window.attributes("-topmost", True)
            self._window.after(120, lambda: self._window.attributes("-topmost", False))
        except Exception:
            pass

    def _quit(self) -> None:
        callback, self._on_quit = self._on_quit, None
        self.stop()
        if callback:
            callback()
        elif self._window is not None:
            self._window.destroy()

    def hide(self, window: Any | None = None) -> None:
        target = window or self._window
        if target is None:
            return
        try:
            target.withdraw()
        except Exception:
            pass
        if not self.running and target is not None:
            self.start(target)

    def show(self) -> None:
        self._restore()

    def notify(self, title: str, message: str) -> None:
        """Show a desktop notification (or beep when unavailable)."""
        with self._lock:
            icon = self._icon
        if icon is not None:
            try:
                icon.notify(message, title)
                return
            except Exception:
                pass
        try:  # last-resort fallback
            import winsound  # type: ignore

            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass

    def stop(self) -> None:
        icon, self._icon = self._icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
            # Some pystray backends return from stop() before their detached
            # event-loop thread has exited. Join briefly when the backend
            # exposes that thread so app/test teardown cannot leave it behind.
            thread = getattr(icon, "_thread", None)
            if thread is not None and thread is not threading.current_thread():
                try:
                    thread.join(timeout=2.0)
                except Exception:
                    pass


__all__ = ["DesktopIntegration", "TRAY_AVAILABLE", "tray_image"]
