"""Tests for the opt-in speed helpers and streaming container support."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wickompress.core.models import CompressionResult, FileContext
from wickompress.core.performance import AnalysisCache, CodecHints
from wickompress.core.report import render_profile
from wickompress.core.streaming import stream_pack_file, stream_unpack_file


class AnalysisCacheTests(unittest.TestCase):
    def test_roundtrip_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "analysis.json"
            source = Path(tmp) / "sample.txt"
            source.write_text("lossless first", encoding="utf-8")

            cache = AnalysisCache(path=cache_path)
            self.assertIsNone(cache.get(source))
            ctx = FileContext(source, source.stat().st_size, "text", ".txt",
                              detected_by="extension")
            cache.put(ctx)
            self.assertTrue(cache_path.exists())

            fresh = AnalysisCache(path=cache_path)
            restored = fresh.get(source)
            self.assertIsNotNone(restored)
            assert restored is not None
            self.assertEqual(restored.category, "text")
            self.assertEqual(restored.size, source.stat().st_size)

            source.write_text("changed contents now", encoding="utf-8")
            self.assertIsNone(fresh.get(source))  # signature no longer matches

    def test_disabled_cache_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "x.bin"
            source.write_bytes(b"x")
            cache = AnalysisCache(path=Path(tmp) / "none.json", enabled=False)
            ctx = FileContext(source, 1, "binary", ".bin")
            cache.put(ctx)
            self.assertIsNone(cache.get(source))
            self.assertFalse((Path(tmp) / "none.json").exists())

    def test_corrupt_cache_file_disables_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "broken.json"
            cache_path.write_text("not json", encoding="utf-8")
            source = Path(tmp) / "x.bin"
            source.write_bytes(b"x")
            cache = AnalysisCache(path=cache_path)
            self.assertIsNone(cache.get(source))  # must not raise
            cache.clear()


class CodecHintTests(unittest.TestCase):
    def test_hint_requires_evidence_and_agreement(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "data.dat"
            source.write_bytes(b"abc")
            ctx = FileContext(source, 3, "binary", ".dat")
            hints = CodecHints(path=Path(tmp) / "hints.json")
            self.assertIsNone(hints.get(ctx))
            for _ in range(3):
                hints.record(ctx, "lzma")
            self.assertEqual(hints.get(ctx), "lzma")
            hints.record(ctx, "bz2")
            hints.record(ctx, "bz2")
            self.assertIsNone(hints.get(ctx))  # no longer a strong majority


class StreamingTests(unittest.TestCase):
    def test_pack_unpack_roundtrip_all_codecs(self):
        payload = (b"lossless-first compression\n" * 5000) + bytes(range(256))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.bin"
            source.write_bytes(payload)
            for codec in ("auto", "lzma", "bz2", "gzip", "deflate", "stored"):
                with self.subTest(codec=codec):
                    packed, _, header = stream_pack_file(
                        source, out_path=root / f"out-{codec}.wkc", codec=codec)
                    self.assertEqual(header["sha256"],
                                     __import__("hashlib").sha256(payload).hexdigest())
                    restored, info = stream_unpack_file(
                        packed, out_path=root / f"back-{codec}.bin", overwrite=True)
                    self.assertEqual(restored.read_bytes(), payload)
                    self.assertEqual(info["original_size"], len(payload))

    def test_early_exit_still_lossless(self):
        payload = b"repeat repeat repeat " * 8000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "s.txt"
            source.write_bytes(payload)
            packed, _, _ = stream_pack_file(
                source, out_path=root / "s.wkc", hint="lzma", early_exit_ratio=0.5)
            restored, _ = stream_unpack_file(
                packed, out_path=root / "restored.txt", overwrite=True)
            self.assertEqual(restored.read_bytes(), payload)

    def test_checksum_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "a.txt"
            source.write_text("integrity matters", encoding="utf-8")
            packed, _, _ = stream_pack_file(source, out_path=root / "a.wkc")
            raw = bytearray(packed.read_bytes())
            raw[-1] ^= 0xFF
            packed.write_bytes(raw)
            with self.assertRaises(ValueError):
                stream_unpack_file(packed, out_path=root / "restored", overwrite=True)


class ProfileTests(unittest.TestCase):
    def test_timings_render_and_serialize(self):
        result = CompressionResult(
            input=Path("x"), original_size=10, target=0, mode="auto",
            ok=True, final_size=5,
        )
        result.timings = {"detect": 0.01, "strategy:X": 0.25}
        data = json.loads(json.dumps(result.as_dict()))
        self.assertEqual(data["timings"]["detect"], 0.01)
        table = render_profile([result])
        self.assertIn("strategy:X", table)
        self.assertIn("AVG", table)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
