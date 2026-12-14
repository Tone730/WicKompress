"""Tests for the six improvement bundles.

Covers diagnostics, plugin discovery, shell completion, Office/single-stream
codecs, extra text formats, dry-run, parallel/cancellable/resumable batches,
secret masking, preset share codes and multi-platform destinations.
"""

from __future__ import annotations

import bz2
import contextlib
import gzip
import io
import lzma
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from wickompress.cli import build_parser, main
from wickompress.core import diagnostics, plugins, sharecode
from wickompress.core.completion import SHELLS, generate
from wickompress.core.config import SECRET_KEYS, masked_config
from wickompress.core.detector import detect
from wickompress.core.models import Preset
from wickompress.core.pipeline import compress_batch, compress_one
from wickompress.core.strategies import strategies_for
from wickompress.core.strategies.office import OfficeStrategy, SingleStreamStrategy
from wickompress.core.strategies.text import TextStrategy
from wickompress.core.webhook import (
    destination_kind, is_webhook_url, mask_destination, mask_webhook,
)

DISCORD_URL = "https://discord.com/api/webhooks/123456789/SuperSecretTokenABC"
SLACK_URL = "https://hooks.slack.com/services/T000/B000/AnotherSecretToken"
TG_TOKEN = "123456789:AAF-this-is-a-very-secret-telegram-token"


def text_file(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


class DiagnosticsTests(unittest.TestCase):
    def tearDown(self):
        diagnostics.reset()

    def test_jsonl_event_is_structured(self):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                path = Path(tmp) / "diag.jsonl"
                diagnostics.configure(verbose=True, diagnostics=path)
                diagnostics.event("unit_event", strategy="Demo", bytes=42)
                events = diagnostics.read_diagnostics(path=path)
                match = [e for e in events if e.get("event") == "unit_event"]
                self.assertTrue(match)
                self.assertEqual(match[-1]["strategy"], "Demo")
                self.assertEqual(match[-1]["bytes"], 42)
                self.assertIn("ts", match[-1])
            finally:
                # Close the JSONL handler before Windows tries to delete the file.
                diagnostics.reset()


class PluginTests(unittest.TestCase):
    def test_local_plugin_is_discovered(self):
        source = (
            "from wickompress.core.strategies.base import Strategy\n"
            "class DummyPluginStrategy(Strategy):\n"
            "    name = 'Dummy plugin'\n"
            "    categories = ()\n"
            "    def run(self, ctx, **kwargs):\n"
            "        return []\n"
            "STRATEGIES = [DummyPluginStrategy()]\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "demo_plugin.py").write_text(source, encoding="utf-8")
            with mock.patch.dict(os.environ, {"WICKOMPRESS_PLUGINS": tmp}):
                plugins.clear_cache()
                found = plugins.discover()
                names = [s.name for s in found]
                report = plugins.plugin_report()
            self.assertIn("Dummy plugin", names)
            self.assertTrue(any(item.status == "loaded" for item in report))
        plugins.clear_cache()

    def test_broken_plugin_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "bad.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"WICKOMPRESS_PLUGINS": tmp}):
                plugins.clear_cache()
                found = plugins.discover()
                report = plugins.plugin_report()
            self.assertEqual(found, [])
            self.assertTrue(any(item.status == "error" for item in report))
        plugins.clear_cache()


class CompletionTests(unittest.TestCase):
    def test_all_shells_generate_scripts(self):
        parser = build_parser()
        for shell in SHELLS + ("pwsh",):
            script = generate(shell, parser)
            self.assertIn("wickompress", script)
            self.assertGreater(len(script), 50)

    def test_cli_completion_command(self):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = main(["completion", "bash"])
        self.assertEqual(code, 0)
        self.assertIn("_wickompress", stream.getvalue())


class OfficeAndCodecTests(unittest.TestCase):
    def test_docx_is_detected_as_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "report.docx"
            with zipfile.ZipFile(doc, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("[Content_Types].xml", "<Types/>" * 20)
            ctx = detect(doc)
            self.assertEqual(ctx.category, "document")
            names = {s.name for s in strategies_for(ctx)}
            self.assertIn("Office repacker", names)

    def test_office_repack_is_lossless(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "book.xlsx"
            payload = "<sheet><row>value</row></sheet>" * 100
            with zipfile.ZipFile(doc, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("xl/worksheets/sheet1.xml", payload)
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            candidates = OfficeStrategy().run(detect(doc), target=0, mode="auto", workdir=workdir)
            self.assertTrue(candidates)
            self.assertTrue(all(c.lossless for c in candidates))
            with zipfile.ZipFile(candidates[0].path) as zf:
                self.assertEqual(zf.read("xl/worksheets/sheet1.xml").decode(), payload)

    def test_gzip_reencode_is_lossless(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = (b"compress me please, this is a longer repeated block " * 2000)
            source = Path(tmp) / "blob.gz"
            source.write_bytes(gzip.compress(payload, compresslevel=1))
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            candidates = SingleStreamStrategy().run(detect(source), target=0, mode="auto", workdir=workdir)
            self.assertTrue(candidates)
            gz = next(c for c in candidates if c.codec == "gzip9")
            self.assertEqual(gzip.decompress(gz.path.read_bytes()), payload)
            xz = next(c for c in candidates if c.codec == "xz")
            self.assertEqual(lzma.decompress(xz.path.read_bytes()), payload)

    def test_bzip2_reencode_is_lossless(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = (b"bzip data with a much longer repeating pattern for level nine " * 2000)
            source = Path(tmp) / "blob.bz2"
            source.write_bytes(bz2.compress(payload, compresslevel=1))
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            candidates = SingleStreamStrategy().run(detect(source), target=0, mode="auto", workdir=workdir)
            bz = next(c for c in candidates if c.codec == "bzip9")
            self.assertEqual(bz2.decompress(bz.path.read_bytes()), payload)


class TextFormatTests(unittest.TestCase):
    def test_svg_is_minifiable_despite_image_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            svg = Path(tmp) / "icon.svg"
            svg.write_text("<svg>\n   <rect x='1' />\n</svg>\n", encoding="utf-8")
            ctx = detect(svg)
            self.assertEqual(ctx.category, "image")
            names = {s.name for s in strategies_for(ctx)}
            self.assertIn("Text minifier", names)
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            candidates = TextStrategy().run(ctx, target=0, mode="auto", workdir=workdir)
            self.assertTrue(candidates)
            self.assertIn("SVG", candidates[0].method)

    def test_html_markdown_csv_minifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "work"
            workdir.mkdir()
            cases = {
                "page.html": ("<html>\n  <body>  hi  </body>\n</html>\n", "HTML minify"),
                "notes.md": ("# Title   \n\n\n\ntext   \n", "Markdown minify"),
                "data.csv": (" a , b \n 1 , 2 \n", "CSV minify"),
                "conf.yaml": ("# comment\nkey: value   \n\n\n", "YAML minify"),
            }
            for filename, (content, method) in cases.items():
                source = Path(tmp) / filename
                text_file(source, content)
                candidates = TextStrategy().run(detect(source), target=0, mode="auto", workdir=workdir)
                self.assertTrue(candidates, filename)
                self.assertEqual(candidates[0].method, method)


class BatchBehaviourTests(unittest.TestCase):
    def _sources(self, tmp: Path, count: int = 3) -> list[Path]:
        files = []
        for i in range(count):
            files.append(text_file(tmp / f"f{i}.txt", f"repeat me " * 500 + f" {i}"))
        return files

    def test_parallel_jobs_match_sequential(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = self._sources(root)
            seq = compress_batch(files, target=400, out_dir=root / "s", jobs=1)
            par = compress_batch(files, target=400, out_dir=root / "p", jobs=3)
            self.assertEqual(len(seq), len(par))
            self.assertEqual([r.ok for r in seq], [r.ok for r in par])
            self.assertTrue(all(r.ok for r in par))
            self.assertEqual([r.input.name for r in seq], [r.input.name for r in par])

    def test_stop_event_cancels_remaining(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = self._sources(root)
            stop = threading.Event()
            stop.set()
            results = compress_batch(files, target=400, out_dir=root / "o", stop_event=stop)
            self.assertTrue(all(r.cancelled for r in results))
            self.assertTrue(all(not r.ok for r in results))

    def test_skip_existing_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = text_file(root / "done.txt", "repeat " * 500)
            out = root / "out"
            out.mkdir()
            (out / "done.wkc").write_bytes(b"previous run")
            results = compress_batch([source], target=400, out_dir=out, skip_existing=True)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].method, "Skipped (exists)")

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = text_file(root / "plan.txt", "repeat " * 500)
            out = root / "out"
            result = compress_one(source, target=400, out_dir=out, dry_run=True)
            self.assertTrue(result.ok, result.message)
            self.assertTrue(result.dry_run)
            self.assertIsNone(result.output)
            self.assertIn("[plan]", result.message)
            self.assertFalse(out.exists())


class SecretTests(unittest.TestCase):
    def test_masking_helpers(self):
        self.assertNotIn("SuperSecretTokenABC", mask_destination(DISCORD_URL))
        self.assertNotIn("AnotherSecretToken", mask_destination(SLACK_URL))
        self.assertNotIn("this-is-a-very-secret", mask_destination(TG_TOKEN))
        masked = masked_config({"webhook_url": DISCORD_URL, "theme": "dark"})
        self.assertEqual(masked["theme"], "dark")
        self.assertNotIn("SuperSecretTokenABC", masked["webhook_url"])
        self.assertIn("webhook_url", SECRET_KEYS)

    def test_config_get_masks_by_default(self):
        with mock.patch("wickompress.cli.load_config",
                        return_value={"webhook_url": DISCORD_URL}), \
             mock.patch("wickompress.cli.mask_value",
                        side_effect=lambda k, v: mask_destination(v)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["config", "get", "webhook_url"])
            self.assertEqual(code, 0)
            self.assertNotIn("SuperSecretTokenABC", out.getvalue())
            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                code = main(["config", "get", "webhook_url", "--reveal"])
            self.assertEqual(code, 0)
            self.assertIn("SuperSecretTokenABC", out2.getvalue())

    def test_destination_detection(self):
        self.assertEqual(destination_kind(DISCORD_URL), "discord")
        self.assertEqual(destination_kind(SLACK_URL), "slack")
        self.assertEqual(destination_kind(TG_TOKEN), "telegram")
        self.assertTrue(is_webhook_url(DISCORD_URL))
        self.assertFalse(is_webhook_url(SLACK_URL))
        self.assertIn("***", mask_webhook(DISCORD_URL))


class PresetShareTests(unittest.TestCase):
    def test_preset_round_trip(self):
        preset = Preset(name="shared", target=1500, mode="lossless",
                        description="demo", split=True)
        code = sharecode.encode_preset(preset)
        self.assertTrue(code.startswith(sharecode.PRESET_PREFIX))
        restored = sharecode.preset_from_code(code)
        self.assertEqual(restored.name, "shared")
        self.assertEqual(restored.target, 1500)
        self.assertEqual(restored.mode, "lossless")
        self.assertTrue(restored.split)

    def test_cli_preset_share_and_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_file = Path(tmp) / "config.json"
            env = {"WICKOMPRESS_CONFIG": str(config_file)}
            with mock.patch.dict(os.environ, env):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main(["presets", "save", "mine", "-t", "12MB", "-m", "lossless"])
                self.assertEqual(code, 0)
                out2 = io.StringIO()
                with contextlib.redirect_stdout(out2):
                    code = main(["presets", "share", "mine"])
                self.assertEqual(code, 0)
                shared = out2.getvalue().strip()
                self.assertTrue(shared.startswith("WKC-P1:"))
                out3 = io.StringIO()
                with contextlib.redirect_stdout(out3):
                    code = main(["presets", "import", shared, "--name", "copy"])
                self.assertEqual(code, 0, out3.getvalue())
                self.assertIn("copy", config_file.read_text(encoding="utf-8"))


class CLIBehaviourTests(unittest.TestCase):
    def test_cli_new_commands(self):
        for args in (["plugins"], ["diagnostics"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(args)
            self.assertEqual(code, 0, args)
            self.assertTrue(out.getvalue())

    def test_cli_dry_run_creates_no_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = text_file(Path(tmp) / "x.txt", "hello " * 400)
            out = Path(tmp) / "out"
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = main(["compress", str(source), "-t", "400B", "-o", str(out),
                             "--dry-run", "--no-history", "--quiet"])
            self.assertEqual(code, 0, err.getvalue())
            self.assertFalse(out.exists())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
