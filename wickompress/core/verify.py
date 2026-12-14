"""Integrity checks for WicKompress outputs and manifests.

The helpers here answer a simple question: "is this file still exactly what we
think it is?"  They never modify inputs.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import container
from .archive import list_archive
from .safety import assess_wkc, assess_zip
from .splitter import load_manifest
from .utils import human_size, sha256_file


def _is_encrypted(path: Path) -> bool:
    try:
        from . import secure

        return secure.is_encrypted_file(path)
    except Exception:
        return False


@dataclass
class VerifyResult:
    """Outcome of one verification pass."""

    path: Path
    kind: str
    ok: bool
    checks: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "kind": self.kind,
            "ok": self.ok,
            "checks": self.checks,
            "problems": self.problems,
            "details": self.details,
        }


def _result(path: Path | str, kind: str) -> VerifyResult:
    return VerifyResult(path=Path(path), kind=kind, ok=True)


def verify_wkc(path: Path | str) -> VerifyResult:
    """Verify a ``.wkc`` container header and payload checksum."""
    source = Path(path)
    result = _result(source, "wkc")
    try:
        assessment = assess_wkc(source)
        result.details["assessment"] = assessment.as_dict()
        if not assessment.safe:
            result.problems.extend(assessment.risks)
        header = container.read_header(source)
        result.details["header"] = header
        result.checks.append("header readable")
        with source.open("rb") as handle:
            handle.seek(0)
            prefix = handle.read(len(container.MAGIC) + container.HEADER_STRUCT.size)
            (length,) = container.HEADER_STRUCT.unpack_from(prefix, len(container.MAGIC))
            handle.seek(len(container.MAGIC) + container.HEADER_STRUCT.size + length)
            digest = hashlib.sha256()
            codec = header.get("codec", "stored")
            if codec == "stored":
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
            else:
                # Reuse the standard unpack path logic by streaming the payload
                # through the matching decompressor.
                import bz2
                import gzip
                import lzma
                import zlib

                if codec == "gzip":
                    with gzip.GzipFile(fileobj=handle, mode="rb") as gz:
                        for block in iter(lambda: gz.read(1024 * 1024), b""):
                            digest.update(block)
                else:
                    if codec == "lzma":
                        decompressor = lzma.LZMADecompressor()
                    elif codec == "bz2":
                        decompressor = bz2.BZ2Decompressor()
                    elif codec == "deflate":
                        decompressor = zlib.decompressobj(-15)
                    else:
                        raise ValueError(f"Unknown codec {codec!r}")
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        data = decompressor.decompress(block)
                        if data:
                            digest.update(data)
                    if codec == "deflate":
                        tail = decompressor.flush()
                        if tail:
                            digest.update(tail)
        result.checks.append("payload readable")
        expected = header.get("sha256")
        actual = digest.hexdigest()
        result.details["sha256"] = actual
        if expected and actual != expected:
            result.problems.append(f"checksum mismatch: expected {expected}, got {actual}")
        else:
            result.checks.append("checksum matches header")
        declared = int(header.get("original_size", 0) or 0)
        if declared < 0:
            result.problems.append("declared original size is negative")
    except Exception as exc:
        result.problems.append(f"{type(exc).__name__}: {exc}")
    result.ok = not result.problems
    return result


def verify_archive(path: Path | str, *, password: str | None = None) -> VerifyResult:
    """Verify every payload referenced by an archive manifest."""
    source = Path(path)
    result = _result(source, "encrypted-archive" if _is_encrypted(source) else "archive")
    try:
        if _is_encrypted(source) and password is None:
            result.problems.append("Archive is encrypted; provide --password to verify contents")
            result.ok = False
            return result
        if not _is_encrypted(source):
            assessment = assess_zip(source)
            result.details["assessment"] = assessment.as_dict()
            if not assessment.safe:
                result.problems.extend(assessment.risks)
        manifest = list_archive(source, password=password)
        result.details["entries"] = len(manifest.get("entries", []))
        result.checks.append("manifest readable")
        import os
        import tempfile
        import zipfile

        readable_path = source
        tmp = None
        if _is_encrypted(source):
            from . import secure

            data = secure.decrypt_bytes(source.read_bytes(), password or "")
            fd, tmp_name = tempfile.mkstemp(prefix="wickompress_verify_", suffix=".zip")
            os.close(fd)
            tmp = Path(tmp_name)
            tmp.write_bytes(data)
            readable_path = tmp
            result.checks.append("decrypted with provided password")
        try:
            with zipfile.ZipFile(readable_path) as archive:
                for entry in manifest.get("entries", []):
                    stored_as = entry["stored_as"]
                    try:
                        blob = archive.read(stored_as)
                    except KeyError:
                        result.problems.append(f"missing payload: {stored_as}")
                        continue
                    data = blob
                    if entry.get("container"):
                        data, _ = container.unpack_bytes(blob)
                    if len(data) != int(entry["size"]):
                        result.problems.append(f"size mismatch for {entry['name']}")
                    elif hashlib.sha256(data).hexdigest() != entry["sha256"]:
                        result.problems.append(f"checksum mismatch for {entry['name']}")
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        if not result.problems:
            result.checks.append("all entries match their recorded checksums")
    except Exception as exc:
        result.problems.append(f"{type(exc).__name__}: {exc}")
    result.ok = not result.problems
    return result


def verify_split_manifest(path: Path | str) -> VerifyResult:
    """Verify a ``.wkmanifest.json`` and every referenced part."""
    source = Path(path)
    result = _result(source, "split-manifest")
    try:
        manifest = load_manifest(source)
        parts = sorted(manifest.get("parts", []), key=lambda part: part.get("index", 0))
        result.details.update({
            "name": manifest.get("name"),
            "original_size": manifest.get("original_size"),
            "parts": len(parts),
        })
        result.checks.append("manifest readable")
        base = source.parent
        for index, part in enumerate(parts, 1):
            name = part.get("name") or part.get("file") or f"part-{index}"
            part_path = base / str(name)
            if not part_path.is_file():
                result.problems.append(f"missing part: {name}")
                continue
            actual = part_path.stat().st_size
            expected_size = int(part.get("size", actual))
            if actual != expected_size:
                result.problems.append(f"size mismatch for {name}: {actual} != {expected_size}")
            expected_sha = part.get("sha256")
            if expected_sha and sha256_file(part_path) != expected_sha:
                result.problems.append(f"checksum mismatch for {name}")
        expected_total = manifest.get("sha256")
        if expected_total and not result.problems:
            digest = hashlib.sha256()
            for part in parts:
                name = part.get("name") or part.get("file") or ""
                part_path = base / str(name)
                with part_path.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
            if digest.hexdigest() != expected_total:
                result.problems.append("rejoined content checksum mismatch")
            else:
                result.checks.append("rejoined checksum matches manifest")
        elif not result.problems:
            result.checks.append("all parts present with matching sizes/checksums")
    except Exception as exc:
        result.problems.append(f"{type(exc).__name__}: {exc}")
    result.ok = not result.problems
    return result


def verify_file(path: Path | str, *, expected_sha256: str | None = None) -> VerifyResult:
    """Verify a regular file, optionally against a known SHA-256."""
    source = Path(path)
    result = _result(source, "file")
    try:
        if not source.is_file():
            raise FileNotFoundError(str(source))
        actual = sha256_file(source)
        result.details = {"sha256": actual, "size": source.stat().st_size}
        result.checks.append("file readable")
        if expected_sha256:
            if actual.lower() != expected_sha256.lower():
                result.problems.append(f"checksum mismatch: expected {expected_sha256}, got {actual}")
            else:
                result.checks.append("checksum matches expected value")
        else:
            result.checks.append("checksum computed")
    except Exception as exc:
        result.problems.append(f"{type(exc).__name__}: {exc}")
    result.ok = not result.problems
    return result


def _looks_like_wkc_archive(path: Path) -> bool:
    if path.suffix.lower() != ".zip":
        return False
    try:
        import zipfile

        with zipfile.ZipFile(path) as archive:
            if "manifest.json" not in archive.namelist():
                return False
            raw = archive.read("manifest.json")
        manifest = json.loads(raw.decode("utf-8"))
        return isinstance(manifest, dict) and manifest.get("format") == "wkcarchive"
    except Exception:
        return False


def verify_auto(path: Path | str, *, expected_sha256: str | None = None, password: str | None = None) -> VerifyResult:
    """Pick the best verifier for ``path`` based on its name/contents."""
    source = Path(path)
    name = source.name.lower()
    if name.endswith(".wkc"):
        return verify_wkc(source)
    if name.endswith(".wkmanifest.json"):
        return verify_split_manifest(source)
    if name.endswith(".wkenc") or _is_encrypted(source):
        # Encrypted WicKompress archive/file: try archive verification if password given.
        if password:
            try:
                return verify_archive(source, password=password)
            except Exception:
                pass
        result = _result(source, "encrypted")
        result.problems.append("Encrypted file; provide --password to verify contents")
        result.ok = False
        return result
    if name.endswith(".wkcarchive.zip") or (source.suffix.lower() == ".zip" and ".wkcarchive" in name):
        return verify_archive(source, password=password)
    if expected_sha256:
        return verify_file(source, expected_sha256=expected_sha256)
    # Heuristic: try to detect known formats by content.
    try:
        with source.open("rb") as handle:
            head = handle.read(4)
        if head == container.MAGIC:
            return verify_wkc(source)
    except OSError:
        pass
    if _looks_like_wkc_archive(source):
        return verify_archive(source, password=password)
    return verify_file(source, expected_sha256=expected_sha256)


def render_result(result: VerifyResult) -> str:
    """Format a verification result for humans."""
    status = "OK" if result.ok else "FAIL"
    lines = [
        f"{status}  {result.path.name}  [{result.kind}]",
        f"  path: {result.path}",
    ]
    for check in result.checks:
        lines.append(f"  + {check}")
    for problem in result.problems:
        lines.append(f"  ! {problem}")
    details = result.details
    if "sha256" in details:
        lines.append(f"  sha256: {details['sha256']}")
    if "size" in details:
        lines.append(f"  size: {human_size(int(details['size']))}")
    return "\n".join(lines)


def write_checksum_manifest(paths: list[Path | str], out_path: Path | str) -> Path:
    """Write a JSON checksum manifest for the given files."""
    destination = Path(out_path)
    entries = []
    for raw in paths:
        path = Path(raw)
        if path.is_file():
            entries.append({
                "file": path.name,
                "path": str(path),
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            })
    data = {"format": "wkc-checksums", "version": 1, "entries": entries}
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return destination


__all__ = [
    "VerifyResult",
    "verify_wkc",
    "verify_archive",
    "verify_split_manifest",
    "verify_file",
    "verify_auto",
    "render_result",
    "write_checksum_manifest",
]
