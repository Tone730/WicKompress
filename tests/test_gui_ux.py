"""Regression tests for the GUI usability additions (preview, reorder, retry)."""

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
class GuiUxTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        theme.clear_font_cache()
        self.app = WicKompressApp(self.root)

    def tearDown(self):
        try:
            self.app._alive = False
            self.app.desktop.stop()
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            theme.set_theme("dark", self.root)  # refresh styles while the root is alive
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            self.app.destroy()
        finally:
            self.root.destroy()

    def test_preview_pane_exists_and_shows_image_facts(self):
        self.assertTrue(hasattr(self.app, "preview_canvas"))
        self.assertTrue(hasattr(self.app, "preview_meta"))
        with tempfile.TemporaryDirectory() as tmp:
            from PIL import Image

            image = Path(tmp) / "pic.png"
            Image.new("RGB", (12, 8), (10, 20, 30)).save(image)
            self.app._add_path(image, silent=True)
            self.root.update()
            self.app._show_preview(image)
            text = self.app.preview_meta.cget("text")
            self.assertIn("pic.png", text)
            self.assertIn("12x8", text)

    def test_keyboard_queue_reorder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "first.txt", root / "second.txt"
            first.write_text("one", encoding="utf-8")
            second.write_text("two", encoding="utf-8")
            self.app._add_path(first, silent=True)
            self.app._add_path(second, silent=True)
            self.root.update()
            self.assertEqual([p.name for p in self.app.paths], ["first.txt", "second.txt"])
            item = self.app.file_tree.get_children()[1]
            self.app.file_tree.selection_set(item)
            self.app._move_selected(-1)
            self.assertEqual([p.name for p in self.app.paths], ["second.txt", "first.txt"])

    def test_result_actions_available(self):
        for name in ("_retry_selected", "_open_result_folder", "_explain_selected",
                     "_save_html_report", "_run_doctor", "_inspect_selected",
                     "_pack_folder", "_make_contact_sheet", "_show_text_window"):
            self.assertTrue(callable(getattr(self.app, name, None)), name)

    def test_no_wizard_when_window_withdrawn(self):
        self.root.update()
        self.app._on_root_map()
        self.assertFalse(hasattr(self.app, "_wizard"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
