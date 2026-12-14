"""Automated GUI smoke tests (in-repo, not ad-hoc temp scripts).

Runs only when a Tk display is available.  Constructs the full eight-view app,
switches every view, exercises the new controls, then tears everything down.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

try:
    import tkinter as tk

    from wickompress.gui import theme
    from wickompress.gui.app import WicKompressApp

    def _display_available() -> bool:
        try:
            root = tk.Tk()
            root.withdraw()
            root.update()
            root.destroy()
            theme.clear_font_cache()
            return True
        except Exception:
            return False

    TK_AVAILABLE = _display_available()
except Exception:  # pragma: no cover - headless environment
    tk = None  # type: ignore[assignment]
    TK_AVAILABLE = False


@unittest.skipUnless(TK_AVAILABLE, "Tk display unavailable")
class GuiSmokeTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        theme.clear_font_cache()
        self.app = WicKompressApp(self.root)

    def tearDown(self):
        try:
            self.app._alive = False
            if self.app.compress_stop:
                self.app.compress_stop.set()
            if self.app.watch_stop:
                self.app.watch_stop.set()
            self.app.desktop.stop()
        except Exception:  # pragma: no cover - defensive teardown
            pass
        try:
            theme.set_theme("dark", self.root)  # refresh styles while the root is alive
        except Exception:  # pragma: no cover - defensive teardown
            pass
        try:
            self.app.destroy()
        finally:
            self.root.destroy()

    def test_all_views_render(self):
        for key in (
            "compress", "platforms", "benchmark", "compare",
            "stats", "watch", "history", "presets",
        ):
            self.app._show_view(key)
            self.root.update()

    def test_new_compress_controls_exist(self):
        self.assertIsNotNone(self.app.cancel_btn)
        self.assertIn("dry", self.app.chips)
        self.assertIn("1", self.app.jobs_var.get() or "2")
        self.assertIn("discord", self.app.dest_kind_var.get())

    def test_dry_run_setting_and_cancel(self):
        self.app.chips["dry"].set(True)
        settings = self.app._settings()
        self.assertTrue(settings["dry_run"])
        self.assertEqual(settings["jobs"], 1)
        self.app.compress_stop = __import__("threading").Event()
        self.app._cancel_compress()
        self.assertTrue(self.app.compress_stop.is_set())

    def test_add_file_updates_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.txt"
            path.write_text("hello", encoding="utf-8")
            self.app._add_path(path, silent=True)
            self.root.update()
            self.assertEqual(len(self.app.paths), 1)
            self.assertEqual(self.app.paths[0].name, "sample.txt")

    def test_theme_toggle_rebuilds_app(self):
        self.app._show_view("benchmark")
        self.app._toggle_theme()
        self.root.update()
        self.assertIsNotNone(self.app.cancel_btn)
        self.assertEqual(theme.THEME_NAME, "light")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
