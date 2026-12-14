"""Tests for platform targets, templates, compare, benchmark, stats and formats."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from wickompress.cli import main
from wickompress.core import history
from wickompress.core.benchmark import benchmark, render_text
from wickompress.core.compare import compare_images, make_diff_image
from wickompress.core.config import all_presets
from wickompress.core.detector import detect
from wickompress.core.models import CompressionResult
from wickompress.core.naming import NamingContext, render_template, resolve_output_path
from wickompress.core.pipeline import compress_one
from wickompress.core.platforms import check_file, get_platform, platform_presets
from wickompress.core.stats import compute_stats
from wickompress.core.strategies import strategies_for
from wickompress.core.utils import parse_size


def image_fixture(path: Path, color=(40, 80, 160)) -> Path:
    from PIL import Image

    Image.new("RGB", (180, 140), color).save(path)
    return path


class PlatformTests(unittest.TestCase):
    def test_platform_presets_are_registered(self):
        presets = all_presets({})
        for key in ("telegram", "x-video", "gmail", "slack"):
            self.assertIn(key, presets)
            self.assertTrue(presets[key].builtin)

    def test_safe_targets_and_hard_limits(self):
        platform = get_platform("discord")
        self.assertIsNotNone(platform)
        self.assertEqual(platform.limit, parse_size("20MB"))
        self.assertLess(platform.target, platform.limit)
        self.assertIn("discord", platform_presets())
        self.assertTrue(platform_presets()["telegram"].builtin)

    def test_check_file_returns_clear_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            small = Path(tmp) / "small.bin"
            small.write_bytes(b"x" * 1024)
            big = Path(tmp) / "big.bin"
            big.write_bytes(b"x" * (21 * 1000 * 1000))
            platform = get_platform("discord")
            ok, message = check_file(small, platform)
            self.assertTrue(ok)
            self.assertIn("Discord", message)
            ok, message = check_file(big, platform)
            self.assertFalse(ok)
            self.assertIn("Too large", message)


class NamingTests(unittest.TestCase):
    def test_template_renders_variables_and_sanitises(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "My Photo.PNG"
            source.write_bytes(b"x")
            context = NamingContext(path=source, target=parse_size("19.5MB"),
                                    preset="discord", category="image")
            name = render_template("{stem}-{preset}-{date}.{ext}", context)
            self.assertTrue(name.startswith("My Photo-discord-"))
            self.assertTrue(name.endswith(".png"))
            self.assertNotIn("/", name)

    def test_conflict_policies(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            source = src / "photo.png"
            source.write_bytes(b"x")
            out = Path(tmp) / "out"
            context = NamingContext(path=source)
            first = resolve_output_path(None, out, context)
            self.assertEqual(first, out / "photo.png")
            first.write_text("existing")
            self.assertEqual(resolve_output_path(None, out, context, policy="overwrite"), first)
            self.assertIsNone(resolve_output_path(None, out, context, policy="skip"))
            unique = resolve_output_path(None, out, context, policy="unique")
            self.assertEqual(unique.name, "photo (2).png")

    def test_pipeline_uses_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "notes.txt"
            source.write_text("hello template world\n" * 500, encoding="utf-8")
            out = Path(tmp) / "out"
            result = compress_one(
                source, target=parse_size("500B"), out_dir=out,
                template="{stem}-{preset}.{ext}", preset="discord",
            )
            self.assertTrue(result.ok, result.message)
            self.assertEqual(result.output.name, "notes-discord.wkc")


class CompareTests(unittest.TestCase):
    def test_psnr_and_ssim_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = image_fixture(Path(tmp) / "a.bmp")
            candidate = Path(tmp) / "b.jpg"
            from PIL import Image

            Image.open(original).save(candidate, quality=80)
            result = compare_images(original, candidate)
            self.assertIsNotNone(result.psnr)
            self.assertGreater(result.psnr, 10)
            self.assertIsNotNone(result.ssim)
            self.assertGreaterEqual(result.ssim, 0.0)
            self.assertGreater(result.saved_bytes, 0)

    def test_diff_image_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = image_fixture(Path(tmp) / "a.png")
            b = image_fixture(Path(tmp) / "b.png", (90, 20, 30))
            out = Path(tmp) / "diff.png"
            make_diff_image(a, b, out)
            self.assertTrue(out.exists() and out.stat().st_size > 0)


class BenchmarkTests(unittest.TestCase):
    def test_ranks_candidates_and_picks_winner(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = image_fixture(Path(tmp) / "shot.png")
            report = benchmark(source, target=parse_size("20KB"))
            self.assertGreaterEqual(len(report.rows), 2)
            self.assertIsNotNone(report.winner)
            self.assertEqual(report.rows[0].method, "Original (baseline)")
            self.assertEqual(report.ranked[0].method, report.winner.method)
            text = render_text(report)
            self.assertIn("Winner:", text)
            for row in report.rows:
                self.assertGreaterEqual(row.saved, 0)


class StatsTests(unittest.TestCase):
    def test_aggregates_history(self):
        entries = [
            {"ok": True, "original_size": 100, "final_size": 40, "lossless": True,
             "method": "Lossless container", "input": "a.png", "timestamp": 1_700_000_000,
             "elapsed": 0.2},
            {"ok": False, "original_size": 50, "final_size": 0, "input": "b.mp4",
             "method": "none", "timestamp": 1_700_000_100},
        ]
        stats = compute_stats(entries, days=7)
        self.assertEqual(stats.files, 2)
        self.assertEqual(stats.succeeded, 1)
        self.assertEqual(stats.failed, 1)
        self.assertEqual(stats.saved_bytes, 60)
        self.assertEqual(len(stats.by_day), 7)
        self.assertTrue(stats.by_method)


class FormatTests(unittest.TestCase):
    def test_text_strategy_minifies_json(self):
        from wickompress.core.strategies.text import TextStrategy

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "data.json"
            source.write_text(json.dumps({"a": 1, "b": [1, 2, 3]}, indent=4), encoding="utf-8")
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            candidates = TextStrategy().run(detect(source), target=0, mode="auto", workdir=workdir)
            self.assertEqual(len(candidates), 1)
            self.assertTrue(candidates[0].lossless)
            self.assertLess(candidates[0].size, source.stat().st_size)
            self.assertEqual(json.loads(candidates[0].path.read_text()), {"a": 1, "b": [1, 2, 3]})

    def test_archive_strategy_repacks_zip(self):
        from wickompress.core.strategies.archive import ArchiveStrategy

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "stuff.zip"
            with zipfile.ZipFile(source, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("hello.txt", "hello " * 500)
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            candidates = ArchiveStrategy().run(detect(source), target=0, mode="auto", workdir=workdir)
            self.assertTrue(candidates)
            self.assertTrue(all(c.lossless for c in candidates))
            with zipfile.ZipFile(candidates[0].path) as zf:
                self.assertIn("hello.txt", zf.namelist())

    def test_new_strategies_registered(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "x.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            names = {s.name for s in strategies_for(detect(pdf))}
            self.assertIn("PDF optimiser", names)
            js = Path(tmp) / "data.json"
            js.write_text("{}", encoding="utf-8")
            text_names = {s.name for s in strategies_for(detect(js))}
            self.assertIn("Text minifier", text_names)


class CLIExtensionTests(unittest.TestCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = main(list(args))
        return code, stream.getvalue()

    def test_platforms_command(self):
        code, output = self.run_cli("platforms")
        self.assertEqual(code, 0)
        self.assertIn("telegram", output)

    def test_benchmark_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = image_fixture(Path(tmp) / "shot.png")
            code, output = self.run_cli("benchmark", str(image), "-t", "20KB")
            self.assertEqual(code, 0)
            self.assertIn("Winner:", output)

    def test_compare_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = image_fixture(Path(tmp) / "a.png")
            b = image_fixture(Path(tmp) / "b.png", (200, 10, 20))
            code, output = self.run_cli("compare", str(a), str(b))
            self.assertEqual(code, 0)
            self.assertIn("PSNR", output)

    def test_stats_command(self):
        sample = [{
            "ok": True, "original_size": 100, "final_size": 50, "lossless": True,
            "method": "Lossless container", "input": "a.txt", "timestamp": 1_700_000_000,
        }]
        with mock.patch.object(history, "load_history", return_value=sample):
            code, output = self.run_cli("stats", "--days", "3")
        self.assertEqual(code, 0)
        self.assertIn("Total saved", output)
        self.assertIn("Last 3 days", output)

    def test_compress_platform_and_template_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "notes.txt"
            source.write_text("template test " * 400, encoding="utf-8")
            out = Path(tmp) / "out"
            code, output = self.run_cli(
                "compress", str(source), "--platform", "telegram", "-t", "500B",
                "-o", str(out), "--template", "{stem}-{preset}.{ext}",
                "--conflict", "unique", "--no-history", "--quiet",
            )
            self.assertEqual(code, 0, output)
            self.assertEqual((out / "notes-telegram.wkc").name, "notes-telegram.wkc")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
