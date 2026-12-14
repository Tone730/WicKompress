"""Tests for the doctor, explain and HTML-report bundle."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wickompress.core import doctor
from wickompress.core.explain import explain, explain_analysis, explain_report
from wickompress.core.models import Candidate, CompressionResult
from wickompress.core.report import write_json
from wickompress.core.report_html import render_html, write_html


def make_result(**overrides: object) -> CompressionResult:
    values: dict[str, object] = {
        "input": Path("photo.png"),
        "original_size": 1_000_000,
        "target": 100_000,
        "mode": "auto",
        "ok": True,
        "output": Path("photo-small.png"),
        "final_size": 80_000,
        "method": "WebP q=75",
    }
    values.update(overrides)
    return CompressionResult(**values)  # type: ignore[arg-type]


class DoctorTests(unittest.TestCase):
    def test_check_covers_expected_areas(self):
        checks = doctor.check()
        by_name = {item.name: item for item in checks}
        expected = {
            "Python version", "Standard-library codecs", "ffmpeg", "Pillow",
            "pypdf", "pystray", "tkinterdnd2", "AVIF / HEIC support",
            "Config directory", "Plugins directory", "Free disk space",
            "Webhook environment",
        }
        self.assertTrue(expected.issubset(by_name), expected - set(by_name))
        self.assertEqual(by_name["Python version"].status, "ok")
        self.assertEqual(by_name["Standard-library codecs"].status, "ok")
        self.assertEqual(by_name["Config directory"].status, "ok")
        self.assertEqual(by_name["Plugins directory"].status, "ok")
        for item in checks:
            self.assertIn(item.status, {"ok", "warn", "fail", "skip"})

    def test_render_overall_and_failures(self):
        checks = [
            doctor.Check("Python version", "ok", "3.15.2"),
            doctor.Check("ffmpeg", "warn", "not found", "install ffmpeg"),
            doctor.Check("Config directory", "fail", "access denied", "fix permissions"),
        ]
        text = doctor.render(checks)
        self.assertIn("Python version", text)
        self.assertIn("Config directory", text)
        self.assertIn("FAIL", text)
        self.assertIn("fix permissions", text)
        self.assertTrue(doctor.has_failures(checks))
        self.assertTrue(doctor.overall(checks).startswith("FAIL"))
        self.assertFalse(doctor.has_failures(checks[:2]))
        self.assertIn("warnings", doctor.overall(checks[:2]))

    def test_webhook_values_are_never_reported(self):
        secret = "https://example.invalid/hooks/Sup3rSecretToken"
        with mock.patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": secret}):
            text = doctor.render(doctor.check())
        self.assertNotIn(secret, text)
        self.assertIn("DISCORD_WEBHOOK_URL", text)
        self.assertIn("values hidden", text)


class ExplainTests(unittest.TestCase):
    def test_explain_success(self):
        result = make_result(method="gzip recompress", lossless=True)
        text = explain(result)
        self.assertIn("photo.png", text)
        self.assertIn("Winning method: gzip recompress", text)
        self.assertIn("lossless", text)
        self.assertIn("Other candidates tried", text)

    def test_explain_failure_gives_actionable_tips(self):
        result = make_result(
            ok=False, output=None, final_size=0,
            message="No candidate reached the target size.",
        )
        text = explain(result)
        self.assertIn("Compression failed", text)
        self.assertIn("Raise the target", text)
        self.assertIn("`lossless`", text)
        self.assertIn("`--split`", text)
        self.assertIn("preset", text)

    def test_explain_dry_run(self):
        result = make_result(dry_run=True, output=None)
        text = explain(result)
        self.assertIn("dry run", text)
        self.assertIn("nothing was written", text)
        self.assertIn("without --dry-run", text)

    def test_explain_with_fabricated_candidates(self):
        result = make_result(
            lossless=False, method="WebP q=75", final_size=90_000,
            candidates=[
                Candidate(Path("c1.webp"), 90_000, False, "WebP q=75",
                          note="Tuned quality", psnr=38.5),
                Candidate(Path("c2.png"), 150_000, True, "PNG optimise",
                          note="Original palette"),
            ],
        )
        text = explain(result)
        self.assertIn("Why a lossy candidate was needed", text)
        self.assertIn("PNG optimise", text)
        self.assertIn("WebP q=75", text)
        self.assertIn("38.5 dB PSNR", text)
        self.assertIn("LOSSLESS", text.upper())

    def test_explain_already_within_target_and_cancelled(self):
        fits = make_result(input=Path("small.txt"), original_size=100, target=1000,
                           method="Already within target", final_size=100)
        self.assertIn("kept untouched", explain(fits))
        cancelled = make_result(ok=False, cancelled=True, output=None,
                                message="Cancelled by user.")
        self.assertIn("cancelled", explain(cancelled))

    def test_explain_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "notes.txt"
            source.write_text("hello " * 200, encoding="utf-8")
            text = explain_analysis(source)
        self.assertIn("notes.txt", text)
        self.assertIn("Strategies that would run", text)
        self.assertIn("What detection used", text)
        self.assertIn("Backends available", text)

    def test_explain_report_round_trip(self):
        results = [
            make_result(input=Path("one.png"), method="PNG optimise"),
            make_result(input=Path("two.png"), ok=False, output=None,
                        final_size=0, message="Too large"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_json(results, Path(tmp) / "report.json")
            text = explain_report(path)
        self.assertIn("Explanation of report", text)
        self.assertIn("one.png", text)
        self.assertIn("two.png", text)
        self.assertIn("Winning method: PNG optimise", text)
        self.assertIn("Compression failed", text)


class HtmlReportTests(unittest.TestCase):
    def test_escapes_every_dynamic_value(self):
        nasty = 'evil<script>alert("x")</script>.png'
        result = make_result(
            input=Path(nasty),
            message='<b>bold</b> & "quoted"',
            method="<img src=x>",
            candidates=[Candidate(Path("c<script>.png"), 90_000, False,
                                  "<b>codec</b>", note="<i>note</i>")],
        )
        text = render_html([result])
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", text)
        self.assertIn("&lt;img src=x&gt;", text)
        self.assertIn("&lt;i&gt;note&lt;/i&gt;", text)
        self.assertNotIn("<script>", text)
        self.assertNotIn("<img src=x>", text)
        self.assertNotIn("<b>bold</b>", text)

    def test_document_structure_and_palette(self):
        text = render_html([make_result()], title="<Report> & friends", target=100_000)
        self.assertTrue(text.startswith("<!DOCTYPE html>"))
        self.assertIn("<style>", text)  # embedded CSS only
        self.assertIn("#0e1420", text)
        self.assertIn("#182031", text)
        self.assertIn("#ff8a5b", text)
        self.assertIn("#5fd6a0", text)
        self.assertIn("#8b98ad", text)
        self.assertIn("<details>", text)
        self.assertIn("class=\"bar\"", text)
        self.assertIn("&lt;Report&gt; &amp; friends", text)
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)
        self.assertNotIn("<script", text)

    def test_write_html(self):
        result = make_result(input=Path("written.png"))
        with tempfile.TemporaryDirectory() as tmp:
            path = write_html([result], Path(tmp) / "reports" / "out.html")
            self.assertTrue(path.is_file())
            text = path.read_text(encoding="utf-8")
        self.assertIn("written.png", text)
        self.assertIn("WicKompress HTML report", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
