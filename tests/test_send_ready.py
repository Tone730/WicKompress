import tempfile
import unittest
from pathlib import Path

from wickompress.core.send_ready import prepare_for_discord, validate_files


class SendReadyTests(unittest.TestCase):
    def test_size_validation_and_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            small = root / "small.txt"
            large = root / "large.bin"
            small.write_text("hello", encoding="utf-8")
            large.write_bytes(b"x" * 101)

            result = validate_files(
                [small, large, root / "missing.txt"],
                target_bytes=100,
                hard_limit=100,
            )

            self.assertFalse(result.ok)
            self.assertTrue(result.reports[0].fits)
            self.assertFalse(result.reports[1].fits)
            self.assertEqual(len(result.problems), 2)

    def test_checksum_is_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.txt"
            path.write_text("abc", encoding="utf-8")

            result = validate_files([path], target_bytes=100, require_checksums=True)

            self.assertTrue(result.ok)
            self.assertEqual(len(result.reports[0].sha256), 64)

    def test_prepare_text_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "notes.txt"
            path.write_text("alpha\n" * 100, encoding="utf-8")

            result = prepare_for_discord([path], out_dir=root / "ready", target_bytes=50)

            self.assertTrue(result.ok, result.problems)
            self.assertGreater(len(result.files), 1)
            self.assertTrue(all(p.stat().st_size <= 50 for p in result.files))
            self.assertTrue(result.manifest and result.manifest.exists())

    def test_duplicate_inputs_are_checked_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.txt"
            path.write_text("abc", encoding="utf-8")

            result = validate_files([path, path], target_bytes=100)

            self.assertTrue(result.ok)
            self.assertEqual(len(result.files), 1)
            self.assertEqual(len(result.reports), 1)


if __name__ == "__main__":
    unittest.main()
