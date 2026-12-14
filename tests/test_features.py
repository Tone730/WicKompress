"""Tests for the expanded tool: history, share codes, watch, install, quality."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from wickompress.core import history, installer, sharecode
from wickompress.core.models import CompressionResult
from wickompress.core.utils import parse_size
from wickompress.core.watcher import watch as watch_folder


class HistoryTests(unittest.TestCase):
    def test_append_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            result = CompressionResult(
                input=Path("a.txt"), original_size=100, target=50, mode="auto",
                ok=True, output=Path("a.wkc"), final_size=40, method="Lossless container",
            )
            with mock.patch.object(history, "history_path", return_value=path):
                history.append_run([result], target=50, mode="auto", preset="discord")
                entries = history.load_history()
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["method"], "Lossless container")
                self.assertEqual(entries[0]["preset"], "discord")
                history.clear_history()
                self.assertFalse(path.exists())


class ShareCodeTests(unittest.TestCase):
    def test_encode_decode_roundtrip(self):
        payload = b"WicKompress share code test\n" * 500
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "notes.txt"
            source.write_bytes(payload)
            code = sharecode.encode_file(source)
            self.assertTrue(code.startswith(sharecode.PREFIX))
            restored = sharecode.save_code(code, out_path=Path(tmp) / "restored.txt")
            self.assertEqual(restored.read_bytes(), payload)

    def test_wrapped_code_fits_discord_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "large.bin"
            source.write_bytes(bytes(range(256)) * 200)
            code = sharecode.encode_file(source)
            wrapped = sharecode.wrap_for_chat(code)
            for block in wrapped.split("```"):
                block = block.strip()
                if block:
                    self.assertLessEqual(len(block), sharecode.DISCORD_MESSAGE_LIMIT + 12)
            self.assertEqual(sharecode.decode_code(code)[1]["original_size"], source.stat().st_size)


class WatchTests(unittest.TestCase):
    def test_watch_processes_stable_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "inbox"
            inbox.mkdir()
            out = Path(tmp) / "out"
            (inbox / "note.txt").write_text("watch me\n" * 2000, encoding="utf-8")
            stop = threading.Event()

            def on_event(event: str, message: str) -> None:
                if event == "compressed":
                    stop.set()

            processed = watch_folder(
                [inbox],
                target=parse_size("10KB"),
                out_dir=out,
                interval=0.25,
                stop_event=stop,
                on_event=on_event,
            )
            self.assertGreaterEqual(processed, 1)
            self.assertTrue(list(out.glob("*.wkc")))


class InstallerTests(unittest.TestCase):
    def test_dry_run_makes_no_changes(self):
        before = installer.is_installed()
        report = installer.install(dry_run=True)
        self.assertTrue(report["actions"])
        self.assertEqual(installer.is_installed(), before)


class QualityMetricTests(unittest.TestCase):
    def test_psnr_recorded_for_lossy_image(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        from wickompress.core.strategies.image import ImageStrategy

        import random

        with tempfile.TemporaryDirectory() as tmp:
            random.seed(7)
            image = Image.frombytes(
                "RGB", (120, 90),
                bytes(random.getrandbits(8) for _ in range(120 * 90 * 3)),
            )
            source = Path(tmp) / "noise.png"
            image.save(source)
            candidates = ImageStrategy().run(
                __import__("wickompress.core.detector", fromlist=["detect"]).detect(source),
                target=100,
                mode="auto",
                workdir=Path(tmp),
            )
            lossy = [c for c in candidates if not c.lossless and c.psnr is not None]
            self.assertTrue(lossy)


if __name__ == "__main__":
    unittest.main(verbosity=2)
