"""Tests for the optional-dependency media inspection helpers."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from wickompress.core import media_info
from wickompress.core.media_info import (
    LABEL_HEIGHT,
    MediaInfo,
    contact_sheet,
    image_report,
    probe,
    render,
    sidecar_subtitles,
)


class ImageReportTests(unittest.TestCase):
    def test_alpha_and_few_colors_recommendations(self):
        try:
            from PIL import Image  # type: ignore
        except Exception:
            self.skipTest("Pillow is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tiny.png"
            image = Image.new("RGBA", (24, 24))
            image.putdata(
                [(255, 0, 0, 255), (0, 255, 0, 128), (0, 0, 255, 0)] * 192
            )
            image.save(path)

            report = image_report(path)
            self.assertNotIn("error", report)
            self.assertTrue(report["alpha"])
            self.assertLessEqual(report["distinct_colors"], 16)
            self.assertEqual(report["size"], [24, 24])
            joined = " ".join(report["recommendations"]).lower()
            self.assertIn("webp", joined)
            self.assertIn("palette", joined)

    def test_exif_metadata_recommendation(self):
        try:
            from PIL import Image  # type: ignore
        except Exception:
            self.skipTest("Pillow is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "photo.jpg"
            exif = Image.Exif()
            exif[271] = "WicKompress"
            exif[272] = "TestCam"
            exif[305] = "unit test"
            exif[306] = "2026:01:01 00:00:00"
            exif[274] = 1
            exif[282] = 72
            Image.new("RGB", (32, 32), (120, 130, 140)).save(path, exif=exif)

            report = image_report(path)
            self.assertNotIn("error", report)
            self.assertGreaterEqual(report["exif_entries"], 5)
            joined = " ".join(report["recommendations"]).lower()
            self.assertIn("strip", joined)

    def test_unreadable_file_returns_error_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.png"
            path.write_bytes(b"this is not a png\n")
            report = image_report(path)
            self.assertIn("error", report)
            self.assertEqual(report["recommendations"], [])


class ContactSheetTests(unittest.TestCase):
    def _make_images(self, tmp: Path, count: int) -> list[Path]:
        from PIL import Image  # type: ignore

        paths = []
        for index in range(count):
            path = tmp / f"image{index}.png"
            Image.new("RGB", (40 + index, 30), (index * 40, 90, 160)).save(path)
            paths.append(path)
        return paths

    def test_grid_dimensions_and_file_created(self):
        try:
            from PIL import Image  # type: ignore
        except Exception:
            self.skipTest("Pillow is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            paths = self._make_images(folder, 3)
            broken = folder / "broken.png"
            broken.write_bytes(b"not an image\n")

            out = folder / "sheet.png"
            result = contact_sheet(paths + [broken], out, cols=2, thumb=48, labels=True)
            self.assertEqual(result, out)
            self.assertTrue(out.is_file())

            with Image.open(out) as sheet:
                self.assertEqual(sheet.format, "PNG")
                cell_w = 48 + 2 * media_info.CELL_PADDING
                cell_h = 48 + LABEL_HEIGHT + 2 * media_info.CELL_PADDING
                self.assertEqual(sheet.size, (2 * cell_w, 2 * cell_h))

    def test_no_readable_images_raises(self):
        try:
            import PIL  # noqa: F401  # type: ignore
        except Exception:
            self.skipTest("Pillow is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.png"
            broken.write_bytes(b"nope\n")
            with self.assertRaises(ValueError):
                contact_sheet([broken], Path(tmp) / "sheet.png")


class SidecarTests(unittest.TestCase):
    def test_finds_matching_subtitles_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            video = folder / "movie.mp4"
            video.write_bytes(b"")
            expected = []
            for name in ("movie.srt", "movie.vtt", "movie.ass"):
                path = folder / name
                path.write_text("subtitle\n", encoding="utf-8")
                expected.append(path)
            (folder / "movie.en.srt").write_text("nope\n", encoding="utf-8")
            (folder / "other.srt").write_text("nope\n", encoding="utf-8")

            self.assertEqual(sidecar_subtitles(video), sorted(expected))


class RenderAndProbeTests(unittest.TestCase):
    def test_render_includes_key_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            video = folder / "clip.mp4"
            video.write_bytes(b"x" * 2048)
            (folder / "clip.srt").write_text("subtitle\n", encoding="utf-8")
            info = MediaInfo(
                path=video,
                kind="video",
                duration=65.5,
                width=1280,
                height=720,
                fps=29.97,
                bitrate=1_500_000,
                streams=[{"type": "video", "codec": "h264", "width": 1280,
                          "height": 720, "fps": 29.97}],
                notes=["inferred from extension"],
            )
            text = render(info)
            self.assertIn("clip.mp4", text)
            self.assertIn("video", text)
            self.assertIn("1280x720", text)
            self.assertIn("clip.srt", text)
            self.assertIn("inferred from extension", text)

    def test_probe_non_media_without_ffmpeg_is_graceful(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.txt"
            path.write_text("just some text\n", encoding="utf-8")
            with mock.patch.object(media_info, "find_ffmpeg", return_value=None):
                info = probe(path)

            self.assertEqual(info.path, path)
            self.assertEqual(info.kind, "unknown")
            self.assertTrue(info.notes)
            self.assertEqual(info.as_dict()["path"], str(path))

    def test_probe_parses_ffmpeg_banner(self):
        banner = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':\n"
            "  Duration: 00:01:05.50, start: 0.000000, bitrate: 1500 kb/s\n"
            "    Stream #0:0(und): Video: h264 (High), yuv420p, 1280x720, "
            "300 kb/s, 29.97 fps, 30 tbr (default)\n"
            "    Stream #0:1(und): Audio: aac (LC), 44100 Hz, stereo, fltp, 128 kb/s\n"
            "At least one output file must be specified\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip.mp4"
            path.write_bytes(b"x" * 32)
            fake = SimpleNamespace(stderr=banner, returncode=1)
            with mock.patch.object(media_info, "find_ffmpeg", return_value="ffmpeg"), \
                    mock.patch.object(media_info.subprocess, "run", return_value=fake):
                info = probe(path)

            self.assertEqual(info.kind, "video")
            self.assertTrue(math.isclose(info.duration, 65.5, abs_tol=0.01))
            self.assertEqual((info.width, info.height), (1280, 720))
            self.assertAlmostEqual(info.fps, 29.97)
            self.assertEqual(info.bitrate, 1_500_000)
            self.assertEqual(len(info.streams), 2)
            self.assertEqual(info.streams[1]["sample_rate"], 44100)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
