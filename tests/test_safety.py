"""Tests for the safety/integrity bundle: traversal, bombs and atomic writes."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from wickompress.core import container, sharecode, splitter
from wickompress.core.safety import (
    Assessment,
    SafetyError,
    assess_wkc,
    assess_zip,
    safe_destination,
    safe_extract_zip,
    safe_relative_name,
    safe_write_bytes,
)
from wickompress.core.utils import sha256_bytes


def _make_wkc(name: str, *, original_size: int, digest: str, payload: bytes = b"data") -> bytes:
    header = {
        "format": "wkc",
        "version": 1,
        "name": name,
        "original_size": original_size,
        "sha256": digest,
        "codec": "stored",
        "created": 0,
    }
    encoded = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return container.MAGIC + container.HEADER_STRUCT.pack(len(encoded)) + encoded + payload


class RelativeNameTests(unittest.TestCase):
    def test_valid_names_are_normalized(self):
        self.assertEqual(safe_relative_name("hello.txt"), Path("hello.txt"))
        self.assertEqual(safe_relative_name("dir\\sub\\file.txt"), Path("dir/sub/file.txt"))
        self.assertEqual(safe_relative_name("dir/./file.txt"), Path("dir/file.txt"))

    def test_traversal_and_absolute_names_are_rejected(self):
        bad_names = [
            "../evil.txt",
            "dir/../../evil.txt",
            "dir\\..\\evil.txt",
            "..\\evil.txt",
            "/etc/passwd",
            "\\windows\\system32\\evil.dll",
            "C:\\evil.txt",
            "D:evil.txt",
            "//server/share/evil.txt",
            "\\\\server\\share\\evil.txt",
            "good\x00bad.txt",
            "file.txt:stream",
        ]
        for name in bad_names:
            with self.subTest(name=name), self.assertRaises(SafetyError):
                safe_relative_name(name)

    def test_safe_destination_checks_containment_and_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "out"
            base.mkdir()
            destination = safe_destination(base, "nested/file.txt")
            self.assertEqual(destination, base.resolve() / "nested/file.txt")

            with self.assertRaises(SafetyError):
                safe_destination(base, "../escape.txt")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"existing")
            with self.assertRaises(SafetyError):
                safe_destination(base, "nested/file.txt", overwrite=False)
            self.assertEqual(safe_destination(base, "nested/file.txt", overwrite=True), destination)


class AssessmentTests(unittest.TestCase):
    def test_assessment_as_dict(self):
        result = Assessment(Path("a.zip"), "zip", 1, 2, 3, 4.5, ["risk"], False)
        data = result.as_dict()
        self.assertEqual(data["path"], "a.zip")
        self.assertEqual(data["risks"], ["risk"])
        self.assertFalse(data["safe"])

    def test_safe_wkc_assessment(self):
        data = b"bit-for-bit content\n" * 100
        blob, _ = container.pack_bytes(data, "notes.txt")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.wkc"
            path.write_bytes(blob)
            result = assess_wkc(path)
            self.assertTrue(result.safe, result.risks)
            self.assertEqual(result.kind, "wkc")
            self.assertEqual(result.entries, 1)
            self.assertEqual(result.uncompressed, len(data))

    def test_unsafe_wkc_assessment(self):
        cases = [
            ("../escape.txt", 16, sha256_bytes(b"data")),
            ("ok.txt", 5 * 1024**3, sha256_bytes(b"data")),
            ("ok.txt", 4, "not-a-sha256"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.wkc"
            for index, (name, size, digest) in enumerate(cases):
                with self.subTest(index=index):
                    path.write_bytes(_make_wkc(name, original_size=size, digest=digest))
                    result = assess_wkc(path)
                    self.assertFalse(result.safe)
                    self.assertTrue(result.risks)


class ZipSafetyTests(unittest.TestCase):
    def test_zip_assessment_and_safe_extraction_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "good.zip"
            payloads = {"hello.txt": b"hello\n", "nested/data.bin": os.urandom(4096)}
            with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in payloads.items():
                    archive.writestr(name, data)
            result = assess_zip(source)
            self.assertTrue(result.safe, result.risks)
            self.assertEqual(result.entries, 2)
            self.assertEqual(result.uncompressed, sum(map(len, payloads.values())))

            out = Path(tmp) / "extracted"
            written = safe_extract_zip(source, out)
            self.assertEqual(len(written), 2)
            for name, data in payloads.items():
                self.assertEqual((out / name).read_bytes(), data)
            with self.assertRaises(SafetyError):
                safe_extract_zip(source, out)

    def test_zip_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("../escape.txt", b"nope")
            result = assess_zip(source)
            self.assertFalse(result.safe)
            self.assertTrue(any("unsafe name" in risk for risk in result.risks))
            with self.assertRaises(SafetyError):
                safe_extract_zip(source, Path(tmp) / "out")

    def test_zip_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "link.zip"
            info = zipfile.ZipInfo("link")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr(info, b"/etc/passwd")
            result = assess_zip(source)
            self.assertFalse(result.safe)
            self.assertTrue(any("symlink" in risk for risk in result.risks))
            with self.assertRaises(SafetyError):
                safe_extract_zip(source, Path(tmp) / "out")

    def test_zip_bomb_ratio_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "bomb.zip"
            with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("zeros.txt", b"0" * 1_000_000)
            result = assess_zip(source)
            self.assertFalse(result.safe)
            self.assertGreater(result.ratio, 200)
            self.assertTrue(any("compression ratio" in risk for risk in result.risks))
            with self.assertRaises(SafetyError):
                safe_extract_zip(source, Path(tmp) / "out")

    def test_zip_limits_are_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "small.zip"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("a.txt", b"x" * 100)
                archive.writestr("b.txt", b"y" * 100)
            with self.assertRaises(SafetyError):
                safe_extract_zip(source, Path(tmp) / "out", max_entries=1)
            with self.assertRaises(SafetyError):
                safe_extract_zip(source, Path(tmp) / "out", max_total_bytes=150)


class WriteGuardTests(unittest.TestCase):
    def test_safe_write_bytes_overwrite_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"
            self.assertEqual(safe_write_bytes(target, b"first"), target)
            self.assertEqual(target.read_bytes(), b"first")
            with self.assertRaises(SafetyError):
                safe_write_bytes(target, b"second")
            self.assertEqual(target.read_bytes(), b"first")
            safe_write_bytes(target, b"second", overwrite=True)
            self.assertEqual(target.read_bytes(), b"second")
            self.assertFalse(any(p.name.endswith(".tmp") for p in target.parent.iterdir()))


class ExistingWorkflowTests(unittest.TestCase):
    def test_unpack_save_code_and_join_parts_still_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            payload = b"round trip\n" * 250

            source = base / "source.txt"
            source.write_bytes(payload)
            packed, _ = container.pack_file(source, out_path=base / "source.wkc")
            restored = container.unpack_file(packed, out_path=base / "restored.txt")
            self.assertEqual(restored.read_bytes(), payload)

            code = sharecode.encode_file(source)
            shared = sharecode.save_code(code, out_path=base / "shared.txt")
            self.assertEqual(shared.read_bytes(), payload)

            result = splitter.split_file(source, chunk_size="1KB", out_dir=base / "parts")
            joined = splitter.join_parts(result.manifest, out_path=base / "joined.txt")
            self.assertEqual(joined.read_bytes(), payload)

    def test_unpack_refuses_unsafe_container(self):
        data = b"data"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.wkc"
            path.write_bytes(
                _make_wkc("../escape.txt", original_size=len(data), digest=sha256_bytes(data), payload=data)
            )
            with self.assertRaises(SafetyError):
                container.unpack_file(path, out_dir=Path(tmp) / "out")


if __name__ == "__main__":
    unittest.main(verbosity=2)
