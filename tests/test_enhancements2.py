"""Tests for the post-130 enhancement bundles."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from wickompress.core import history as run_history
from wickompress.core.archive import build_archive, preview_archive, update_archive
from wickompress.core.explain import recommend, why_not_smaller
from wickompress.core.models import Candidate, CompressionResult
from wickompress.core.plugins import plugin_dir, scaffold_plugin
from wickompress.core.verify import (
    render_result,
    verify_archive,
    verify_auto,
    verify_file,
    verify_wkc,
    write_checksum_manifest,
)


class ExplainEnhancementTests(unittest.TestCase):
    def test_why_not_smaller_for_lossless_fit(self):
        result = CompressionResult(
            input=Path("x.txt"), original_size=100, target=90, mode="auto",
            ok=True, final_size=80, method="Lossless container (lzma)", lossless=True,
        )
        result.candidates = [
            Candidate(Path("c.wkc"), 80, True, "Lossless container (lzma)", codec="lzma"),
        ]
        reasons = why_not_smaller(result, 90)
        self.assertTrue(any("Smallest produced output" in r for r in reasons))

    def test_recommend_mentions_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.txt"
            path.write_text("hello", encoding="utf-8")
            text = recommend(path, target=1024)
            self.assertIn("Recommendations for sample.txt", text)
            self.assertIn("Analysis details:", text)


class VerifyTests(unittest.TestCase):
    def test_verify_file_and_checksum_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "a.txt"
            a.write_text("alpha", encoding="utf-8")
            ok = verify_file(a)
            self.assertTrue(ok.ok)
            bad = verify_file(a, expected_sha256="0" * 64)
            self.assertFalse(bad.ok)

            manifest = root / "checksums.json"
            write_checksum_manifest([a], manifest)
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["format"], "wkc-checksums")
            self.assertEqual(data["entries"][0]["file"], "a.txt")

    def test_verify_wkc_archive_and_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "data.bin"
            src.write_bytes(b"lossless" * 200)

            # .wkc round-trip via streaming pack to exercise verify_wkc path
            from wickompress.core.streaming import stream_pack_file

            wkc, _, _ = stream_pack_file(src, out_path=root / "data.bin.wkc")
            res_wkc = verify_wkc(wkc)
            self.assertTrue(res_wkc.ok, render_result(res_wkc))
            self.assertTrue(verify_auto(wkc).ok)

            arc = build_archive([src], out=root / "bundle.wkcarchive.zip", optimize=False)
            res_arc = verify_archive(arc.path)
            self.assertTrue(res_arc.ok, render_result(res_arc))
            self.assertTrue(verify_auto(arc.path).ok)

    def test_verify_detects_tampered_archive_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "x.txt"
            src.write_text("content", encoding="utf-8")
            arc = build_archive([src], out=root / "t.wkcarchive.zip", optimize=False)
            # Tamper with a payload entry, not the manifest
            import zipfile

            tmp_path = root / "broken.zip"
            with zipfile.ZipFile(arc.path) as zin, zipfile.ZipFile(tmp_path, "w") as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename.startswith("payload/"):
                        data = data[:-1] + bytes([data[-1] ^ 1]) if data else b"\x00"
                    zout.writestr(item, data)
            result = verify_archive(tmp_path)
            self.assertFalse(result.ok)


class ArchiveEnhancementTests(unittest.TestCase):
    def test_preview_and_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "a.txt"
            b = root / "b.txt"
            c = root / "c.txt"
            a.write_text("aaa", encoding="utf-8")
            b.write_text("bbb", encoding="utf-8")
            c.write_text("ccc", encoding="utf-8")
            first = build_archive([a, b], out=root / "one.wkcarchive.zip", optimize=False)
            preview = preview_archive(first.path, base=root / "restore")
            self.assertEqual(len(preview), 2)
            self.assertTrue(all("destination" in item for item in preview))

            updated = update_archive(first.path, [c], out=root / "two.wkcarchive.zip", optimize=False)
            self.assertEqual(updated.files, 3)
            names = sorted(e["name"] for e in updated.entries)
            self.assertIn("c.txt", names)
            # original archive untouched
            self.assertTrue(first.path.exists())


class PluginEnhancementTests(unittest.TestCase):
    def test_scaffold_creates_loadable_template_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = scaffold_plugin("demo_tool", directory=Path(tmp))
            self.assertTrue(path.exists())
            text = path.read_text(encoding="utf-8")
            self.assertIn("DESCRIPTION", text)
            self.assertIn("VERSION", text)
            self.assertIn("STRATEGIES", text)
            self.assertIn("class DemoToolStrategy", text)
            with self.assertRaises(FileExistsError):
                scaffold_plugin("demo_tool", directory=Path(tmp))


class HistoryEnhancementTests(unittest.TestCase):
    def test_filters_and_failed_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "history.jsonl"
            old_home = None
            import os

            old_home = os.environ.get("USERPROFILE")
            os.environ["USERPROFILE"] = tmp
            try:
                ok = CompressionResult(input=Path(tmp) / "ok.txt", original_size=1,
                                       target=0, mode="auto", ok=True, final_size=1)
                ok.method = "Original"
                fail = CompressionResult(input=Path(tmp) / "fail.txt", original_size=1,
                                         target=10, mode="auto", ok=False, final_size=1)
                fail.method = "none"
                # Ensure the failed input "exists" so failed_inputs can return it.
                (Path(tmp) / "fail.txt").write_text("x", encoding="utf-8")
                run_history.append_run([ok], target=0, mode="auto", preset="discord")
                run_history.append_run([fail], target=10, mode="auto", preset="email")
                self.assertEqual(len(run_history.load_history(50, status="ok")), 1)
                self.assertEqual(len(run_history.load_history(50, status="failed")), 1)
                self.assertEqual(len(run_history.load_history(50, preset="email")), 1)
                failed = run_history.failed_inputs(limit=50)
                self.assertEqual(len(failed), 1)
                self.assertEqual(failed[0].name, "fail.txt")
            finally:
                if old_home is None:
                    os.environ.pop("USERPROFILE", None)
                else:
                    os.environ["USERPROFILE"] = old_home


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
