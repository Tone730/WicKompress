"""Round-trip and hardening tests for the archive builder."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from wickompress.core import archive
from wickompress.core.archive import (
    build_archive,
    describe_archive,
    extract_archive,
    list_archive,
)
from wickompress.core.utils import sha256_bytes


def _manifest(entries: list[dict], **overrides) -> dict:
    data = {
        "format": "wkcarchive",
        "version": 1,
        "name": "evil",
        "created": 1,
        "entries": entries,
        "stats": {
            "files": len(entries),
            "original_bytes": sum(e.get("size", 0) for e in entries),
            "deduplicated_bytes": 0,
            "unique_payloads": len(entries),
            "methods": {"raw": len(entries)},
        },
    }
    data.update(overrides)
    return data


def _entry(name: str, data: bytes, stored_as: str = "payload/000000.bin") -> dict:
    return {
        "name": name,
        "sha256": sha256_bytes(data),
        "size": len(data),
        "stored_as": stored_as,
        "method": "raw",
        "container": False,
    }


def _write_zip(path: Path, manifest, members: dict[str, bytes], *, symlink: str | None = None) -> None:
    raw = manifest if isinstance(manifest, str) else json.dumps(manifest)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("manifest.json", raw.encode("utf-8"))
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if name == symlink:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


class ArchiveRoundTripTests(unittest.TestCase):
    def test_dedupe_roundtrip(self):
        shared = b"identical payload\n" * 200
        other = b"a different payload\n" * 200
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_bytes(shared)
            (root / "b.txt").write_bytes(shared)
            (root / "c.txt").write_bytes(other)

            result = build_archive(
                [root / "a.txt", root / "b.txt", root / "c.txt"],
                out=root / "bundle.zip",
                name="bundle",
                dedupe=True,
                optimize=False,
            )
            self.assertEqual(result.files, 3)
            self.assertEqual(result.original_bytes, 2 * len(shared) + len(other))
            self.assertEqual(result.deduplicated_bytes, len(shared))
            self.assertEqual(result.methods, {"raw": 3})

            manifest = list_archive(result.path)
            self.assertEqual(len(manifest["entries"]), 3)
            self.assertEqual(manifest["stats"]["unique_payloads"], 2)
            self.assertEqual(len({e["stored_as"] for e in manifest["entries"]}), 2)

            extracted = extract_archive(result.path, root / "out")
            self.assertEqual(len(extracted), 3)
            restored = {p.name: p.read_bytes() for p in extracted}
            self.assertEqual(restored, {"a.txt": shared, "b.txt": shared, "c.txt": other})

    def test_optimize_uses_smaller_lossless_payload(self):
        data = b"Lossless compression is great!\n" * 3000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "notes.txt"
            source.write_bytes(data)

            result = build_archive([source], out=root / "opt.zip", optimize=True)
            self.assertLess(result.archive_bytes, len(data))
            self.assertIn("Lossless container", result.methods)
            entry = result.entries[0]
            self.assertTrue(entry["container"])
            self.assertNotEqual(entry["method"], "raw")

            restored = extract_archive(result.path, root / "out")
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0].read_bytes(), data)

    def test_no_dedupe_stores_every_file(self):
        data = b"twins\n" * 100
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "twin.txt"
            second = root / "copies" / "twin.txt"
            second.parent.mkdir()
            first.write_bytes(data)
            second.write_bytes(data)

            result = build_archive(
                [first, second], out=root / "nodup.zip", dedupe=False, optimize=False
            )
            self.assertEqual(len(result.entries), 2)
            self.assertEqual(len({e["stored_as"] for e in result.entries}), 2)
            self.assertEqual(result.deduplicated_bytes, 0)

            restored = extract_archive(result.path, root / "out")
            self.assertEqual([p.read_bytes() for p in restored], [data, data])
            self.assertEqual({p.name for p in restored}, {"twin.txt", "twin (2).txt"})

    def test_recursive_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "tree"
            (folder / "sub").mkdir(parents=True)
            (folder / "top.txt").write_bytes(b"top level")
            (folder / "sub" / "deep.txt").write_bytes(b"deep level")

            result = build_archive([folder], out=root / "tree.zip", optimize=False, recursive=True)
            self.assertEqual(result.files, 2)
            restored = extract_archive(result.path, root / "out")
            self.assertEqual({p.name for p in restored}, {"top.txt", "deep.txt"})

            flat = build_archive([folder], out=root / "flat.zip", optimize=False)
            self.assertEqual(flat.files, 1)

    def test_manifest_never_leaks_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "secret-name.txt"
            source.write_bytes(b"private content" * 20)
            result = build_archive([source], out=root / "manifest.zip", optimize=False)

            with zipfile.ZipFile(result.path) as zf:
                raw = zf.read("manifest.json").decode("utf-8")
            self.assertNotIn(str(root), raw)
            self.assertNotIn(str(source), raw)
            self.assertNotIn("\\", raw.replace("\\\\", ""))
            manifest = json.loads(raw)
            for entry in manifest["entries"]:
                self.assertEqual(entry["name"], "secret-name.txt")
                self.assertNotIn("/", entry["name"])
                self.assertNotIn(":", entry["name"])

    def test_describe_and_as_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sample.txt"
            source.write_bytes(b"sample" * 100)
            result = build_archive([source], out=root / "describe.zip", optimize=False)
            text = describe_archive(result.path)
            self.assertIn("archive", text)
            self.assertIn("file(s)", text)
            self.assertIn("deduplicated", text)
            self.assertEqual(result.as_dict()["files"], 1)
            self.assertEqual(result.as_dict()["path"], str(result.path))

    def test_extract_overwrite_controls_collisions(self):
        data = b"overwrite me"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "one.txt"
            source.write_bytes(data)
            result = build_archive([source], out=root / "one.zip", optimize=False)

            extract_archive(result.path, root / "out")
            again = extract_archive(result.path, root / "out")
            self.assertEqual(again[0].name, "one (2).txt")
            forced = extract_archive(result.path, root / "out", overwrite=True)
            self.assertEqual(forced[0].name, "one.txt")
            self.assertEqual(forced[0].read_bytes(), data)


class ArchiveValidationTests(unittest.TestCase):
    def test_safe_relative_rejects_traversal(self):
        for bad in (
            "../escape.txt",
            "a/../../escape.txt",
            "a\\..\\escape.txt",
            "C:\\Windows\\evil.txt",
            "C:evil.txt",
            "/absolute.txt",
            "//server/share/evil.txt",
            "nul\x00byte.txt",
            "folder//double.txt",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    archive._safe_relative(bad)
        self.assertEqual(archive._safe_relative("folder\\file.txt"), "folder/file.txt")

    def test_malformed_manifests_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = _entry("file.txt", b"data")

            cases = {
                "bad-json.zip": "{not json",
                "missing-version.zip": _manifest([good], version=2),
                "missing-entries.zip": {"version": 1, "name": "x", "created": 1},
                "bad-entry.zip": _manifest([{"name": "x"}]),
                "no-manifest.zip": None,
            }
            for filename, payload in cases.items():
                with self.subTest(filename=filename):
                    path = root / filename
                    if payload is None:
                        with zipfile.ZipFile(path, "w") as zf:
                            zf.writestr("something.txt", "hello")
                    else:
                        manifest = payload
                        _write_zip(path, manifest, {"payload/000000.bin": b"data"})
                    with self.assertRaises(ValueError):
                        list_archive(path)

            not_zip = root / "not-a-zip.zip"
            not_zip.write_bytes(b"this is not a zip file")
            with self.assertRaises(ValueError):
                list_archive(not_zip)

    def test_traversal_in_manifest_rejected_on_extract(self):
        payload = b"escape attempt"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "evil.zip"
            _write_zip(
                path,
                _manifest([_entry("../escape.txt", payload)]),
                {"payload/000000.bin": payload},
            )
            with self.assertRaises(ValueError):
                extract_archive(path, root / "out")

    def test_symlink_entry_rejected(self):
        payload = b"link target"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "symlink.zip"
            _write_zip(
                path,
                _manifest([_entry("link.txt", payload)]),
                {"payload/000000.bin": payload},
                symlink="payload/000000.bin",
            )
            with self.assertRaises(ValueError):
                extract_archive(path, root / "out")

    def test_zip_bomb_ratio_rejected(self):
        payload = b"\x00" * 400_000  # compresses far beyond a 200:1 ratio
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "bomb.zip"
            _write_zip(
                path,
                _manifest([_entry("bomb.bin", payload)]),
                {"payload/000000.bin": payload},
            )
            with self.assertRaises(ValueError):
                extract_archive(path, root / "out")

    def test_entry_and_size_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "file.txt"
            source.write_bytes(b"0123456789" * 10)
            result = build_archive([source], out=root / "limits.zip", optimize=False)

            with mock.patch.object(archive, "MAX_ENTRIES", 1):
                with self.assertRaises(ValueError):
                    extract_archive(result.path, root / "out1")
            with mock.patch.object(archive, "MAX_TOTAL_UNCOMPRESSED", 1):
                with self.assertRaises(ValueError):
                    extract_archive(result.path, root / "out2")

    def test_checksum_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "mismatch.zip"
            entry = _entry("file.txt", b"expected bytes")
            entry["sha256"] = "0" * 64
            _write_zip(path, _manifest([entry]), {"payload/000000.bin": b"expected bytes"})
            with self.assertRaises(ValueError):
                extract_archive(path, root / "out")

    def test_invalid_codec_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "file.txt"
            source.write_bytes(b"data")
            with self.assertRaises(ValueError):
                build_archive([source], out=root / "bad.zip", codec="not-a-codec")


if __name__ == "__main__":
    unittest.main(verbosity=2)
