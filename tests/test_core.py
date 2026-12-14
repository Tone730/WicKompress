"""Unit and round-trip tests for WicKompress (stdlib unittest, no extra deps)."""

from __future__ import annotations

import os
import random
import tempfile
import unittest
from pathlib import Path

from wickompress.core import container, splitter
from wickompress.core.config import all_presets, load_config, save_config, save_preset
from wickompress.core.detector import detect
from wickompress.core.models import Candidate
from wickompress.core.pipeline import compress_one, select_best
from wickompress.core.utils import human_size, parse_size, sha256_file
from wickompress.core.webhook import _build_multipart, mask_webhook


class UtilsTests(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(parse_size("20MB"), 20_000_000)
        self.assertEqual(parse_size("20MiB"), 20 * 1024**2)
        self.assertEqual(parse_size("1.5 KB"), 1500)
        self.assertEqual(parse_size(512), 512)

    def test_human_size(self):
        self.assertEqual(human_size(0), "0 B")
        self.assertIn("MiB", human_size(5 * 1024**2))


class ContainerTests(unittest.TestCase):
    def test_lossless_roundtrip_all_codecs(self):
        data = bytes(random.getrandbits(8) for _ in range(20_000))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.bin"
            path.write_bytes(data)
            for codec in container.CODECS:
                with self.subTest(codec=codec):
                    packed, chosen = container.pack_file(path, out_path=Path(tmp) / f"{codec}.wkc", codec=codec)
                    self.assertEqual(chosen, codec)
                    restored = container.unpack_file(packed, out_path=Path(tmp) / f"restored-{codec}.bin")
                    self.assertEqual(restored.read_bytes(), data)

    def test_auto_never_grows(self):
        data = os.urandom(4096)
        blob, codec = container.pack_bytes(data, "random.bin")
        self.assertLessEqual(len(blob), len(data) + 4096)  # header overhead only
        restored, header = container.unpack_bytes(blob)
        self.assertEqual(restored, data)
        self.assertEqual(header["original_size"], len(data))

    def test_corrupt_container_is_detected(self):
        blob, _ = container.pack_bytes(b"hello world" * 100, "hello.txt")
        damaged = bytearray(blob)
        damaged[-1] ^= 0xFF
        with self.assertRaises(ValueError):
            container.unpack_bytes(bytes(damaged))


class DetectorTests(unittest.TestCase):
    def test_png_magic(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mystery.dat"
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            ctx = detect(path)
            self.assertEqual(ctx.category, "image")
            self.assertEqual(ctx.detected_by, "magic")

    def test_text_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.unknown"
            path.write_text("hello world\nsecond line", encoding="utf-8")
            self.assertEqual(detect(path).category, "text")


class SplitterTests(unittest.TestCase):
    def test_split_join_roundtrip(self):
        data = os.urandom(250_000)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "big.bin"
            source.write_bytes(data)
            result = splitter.split_file(source, chunk_size="64KB", out_dir=Path(tmp) / "parts")
            self.assertGreaterEqual(len(result.parts), 4)
            self.assertTrue(all(p.stat().st_size <= 64_000 for p in result.parts))
            joined = splitter.join_parts(result.manifest, out_path=Path(tmp) / "joined.bin")
            self.assertEqual(sha256_file(joined), sha256_file(source))

    def test_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "empty.txt"
            source.write_bytes(b"")
            result = splitter.split_file(source, chunk_size="1KB")
            self.assertEqual(len(result.parts), 1)
            joined = splitter.join_parts(result.manifest, out_path=Path(tmp) / "joined.txt")
            self.assertEqual(joined.stat().st_size, 0)


class ConfigTests(unittest.TestCase):
    def test_custom_preset_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            previous = os.environ.get("WICKOMPRESS_CONFIG")
            os.environ["WICKOMPRESS_CONFIG"] = str(path)
            try:
                save_preset("tiny", target="100KB", mode="lossless", config=load_config())
                loaded = load_config()
                self.assertIn("tiny", all_presets(loaded))
                self.assertEqual(all_presets(loaded)["tiny"].target, 100_000)
            finally:
                if previous is None:
                    os.environ.pop("WICKOMPRESS_CONFIG", None)
                else:
                    os.environ["WICKOMPRESS_CONFIG"] = previous


class PipelineTests(unittest.TestCase):
    def test_text_compression_unpacks_exactly(self):
        data = ("Discord-ready compression!\n" * 5000).encode("utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "notes.txt"
            source.write_bytes(data)
            result = compress_one(source, target=len(data) // 4, mode="auto")
            self.assertTrue(result.ok, result.message)
            self.assertTrue(result.lossless, result.message)
            self.assertIsNotNone(result.output)
            restored = container.unpack_file(result.output, out_path=Path(tmp) / "restored.txt")
            self.assertEqual(restored.read_bytes(), data)

    def test_already_small_file_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "tiny.txt"
            source.write_text("hi", encoding="utf-8")
            result = compress_one(source, target=parse_size("1MB"))
            self.assertTrue(result.ok)
            self.assertEqual(result.output, source)
            self.assertEqual(result.method, "Already within target")

    def test_lossless_mode_never_returns_lossy(self):
        data = os.urandom(200_000)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "random.bin"
            source.write_bytes(data)
            result = compress_one(source, target=1000, mode="lossless")
            self.assertFalse(result.ok)
            self.assertIn("lossless", result.message.lower())

    def test_select_best_prefers_lossless(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            lossy = Candidate(p / "a.webp", 1000, False, "lossy", quality=90)
            lossless = Candidate(p / "b.png", 5000, True, "lossless")
            self.assertEqual(select_best([lossy, lossless], 10_000, "auto"), lossless)
            self.assertEqual(select_best([lossy, lossless], 2000, "auto"), lossy)
            self.assertIsNone(select_best([lossy, lossless], 2000, "lossless"))


class WebhookTests(unittest.TestCase):
    def test_multipart_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file.txt"
            path.write_bytes(b"abc")
            body, boundary = _build_multipart([path], content="hi", username="bot")
            self.assertIn(b"payload_json", body)
            self.assertIn(b'name="files[0]"', body)
            self.assertIn(b"abc", body)
            self.assertTrue(boundary.startswith("----WicKompress"))

    def test_mask(self):
        masked = mask_webhook("https://discord.com/api/webhooks/123/secret-token")
        self.assertNotIn("secret-token", masked)
        self.assertIn("***", masked)


if __name__ == "__main__":
    unittest.main(verbosity=2)
