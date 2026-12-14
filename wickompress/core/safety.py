"""Safety guards for untrusted archives, containers and share codes.

Nothing in this module trusts a name supplied by an archive or a container
header.  Names are validated before a destination is chosen, destinations are
re-checked after resolution, and every byte is written through an atomic
same-directory temporary file.  The module deliberately has no third-party
dependencies so it can be used by both the CLI and the GUI.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MAX_WKC_ORIGINAL = 4 * 1024**3  # 4 GiB
_CHUNK = 1024 * 1024
_FLAG_ENCRYPTED = 0x1


class SafetyError(ValueError):
    """Raised when input would escape a directory or exceed a safety limit."""


@dataclass
class Assessment:
    """Result of inspecting an archive/container without extracting it."""

    path: Path
    kind: str
    size: int
    entries: int
    uncompressed: int
    ratio: float
    risks: list[str]
    safe: bool

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly representation of the assessment."""
        return {
            "path": str(self.path),
            "kind": self.kind,
            "size": self.size,
            "entries": self.entries,
            "uncompressed": self.uncompressed,
            "ratio": self.ratio,
            "risks": list(self.risks),
            "safe": self.safe,
        }


def _add_risk(risks: list[str], message: str) -> None:
    if message not in risks:
        risks.append(message)


def safe_relative_name(name: str) -> Path:
    """Validate ``name`` as a relative path and return a normalized ``Path``.

    Absolute paths, drive letters, UNC paths, NUL bytes, ``..`` components and
    backslash-based traversal are all rejected.  Forward and backward slashes
    are treated as equivalent separators on every platform.
    """
    if not isinstance(name, str) or not name.strip():
        raise SafetyError("Name is empty or not a string")
    if "\x00" in name:
        raise SafetyError("Name contains a NUL byte")

    normalized = name.replace("\\", "/")
    if normalized.startswith("//") or name.startswith("\\\\"):
        raise SafetyError(f"UNC paths are not allowed: {name!r}")
    if normalized.startswith("/"):
        raise SafetyError(f"Absolute paths are not allowed: {name!r}")
    if _DRIVE_RE.match(normalized):
        raise SafetyError(f"Drive letters are not allowed: {name!r}")
    if ":" in normalized:
        raise SafetyError(f"Drive-relative or alternate-stream names are not allowed: {name!r}")

    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts:
        raise SafetyError(f"Name has no usable components: {name!r}")
    if any(part == ".." for part in parts):
        raise SafetyError(f"Parent directory ('..') traversal is not allowed: {name!r}")

    result = Path(*parts)
    if result.is_absolute() or Path(name).is_absolute():
        raise SafetyError(f"Absolute paths are not allowed: {name!r}")
    return result


def safe_destination(base: Path, name: str, *, overwrite: bool = False) -> Path:
    """Resolve ``base / name`` and verify the result stays inside ``base``.

    The containment check is repeated on the resolved path so symlinked parent
    directories cannot redirect a write outside ``base``.
    """
    root = Path(base)
    relative = safe_relative_name(name)
    root_resolved = root.resolve()
    candidate = root_resolved / relative
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise SafetyError(f"Destination escapes base directory: {name!r}") from exc
    if resolved.exists() and not overwrite:
        raise SafetyError(f"Refusing to overwrite existing file: {resolved}")
    # Return the un-resolved (but absolute) candidate: resolving would follow a
    # symlink that os.replace() is about to replace, not write through.
    return candidate


def assess_zip(path: Path | str) -> Assessment:
    """Inspect a ZIP's metadata without extracting any member."""
    source = Path(path)
    risks: list[str] = []
    entries = 0
    uncompressed = 0
    ratio = 0.0

    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            entries += 1
            uncompressed += info.file_size
            label = f"ZIP entry {info.filename!r}"

            if stat.S_ISLNK(info.external_attr >> 16):
                _add_risk(risks, f"{label} is a symlink")
            try:
                safe_relative_name(info.filename)
            except SafetyError as exc:
                _add_risk(risks, f"{label} has an unsafe name: {exc}")
            if info.flag_bits & _FLAG_ENCRYPTED:
                _add_risk(risks, f"{label} is encrypted")
            if info.compress_size:
                entry_ratio = info.file_size / info.compress_size
            else:
                entry_ratio = float("inf") if info.file_size else 0.0
            ratio = max(ratio, entry_ratio)
            if entry_ratio > 200:
                _add_risk(risks, f"{label} has an absurd compression ratio ({entry_ratio:.0f}:1)")

    return Assessment(
        path=source,
        kind="zip",
        size=source.stat().st_size,
        entries=entries,
        uncompressed=uncompressed,
        ratio=ratio,
        risks=risks,
        safe=not risks,
    )


def assess_wkc(path: Path | str) -> Assessment:
    """Inspect a ``.wkc`` header without decompressing its payload."""
    # Imported lazily: container imports this module's guards for unpack_file.
    from .container import read_header

    source = Path(path)
    risks: list[str] = []
    header = read_header(source)

    name = str(header.get("name", ""))
    try:
        safe_relative_name(name)
    except SafetyError as exc:
        _add_risk(risks, f"Unsafe stored name: {exc}")

    digest = header.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        _add_risk(risks, "Invalid or missing sha256 checksum format")

    original_size = 0
    try:
        original_size = int(header.get("original_size", 0))
    except (TypeError, ValueError):
        _add_risk(risks, "Invalid declared original_size")
    else:
        if original_size < 0:
            _add_risk(risks, "Negative declared original_size")
        if original_size > _MAX_WKC_ORIGINAL:
            _add_risk(risks, f"Oversized declared original_size ({original_size} bytes)")

    return Assessment(
        path=source,
        kind="wkc",
        size=source.stat().st_size,
        entries=1,
        uncompressed=max(0, original_size),
        ratio=0.0,
        risks=risks,
        safe=not risks,
    )


def safe_extract_zip(
    path: Path | str,
    out_dir: Path | str,
    *,
    overwrite: bool = False,
    max_entries: int = 10_000,
    max_total_bytes: int = 2 * 1024**3,
    max_ratio: int = 200,
) -> list[Path]:
    """Extract a ZIP with name, symlink, size and ratio guards.

    Members are streamed with :meth:`zipfile.ZipFile.open` into temporary
    siblings and atomically renamed; ``extractall`` is never used.
    """
    source = Path(path)
    target_dir = Path(out_dir)
    planned: list[tuple[zipfile.ZipInfo, Path]] = []
    seen: set[Path] = set()
    declared_total = 0
    actual_total = 0

    with zipfile.ZipFile(source) as archive:
        infos = archive.infolist()
        if len(infos) > max_entries:
            raise SafetyError(f"ZIP has too many entries ({len(infos)} > {max_entries})")

        for info in infos:
            label = f"ZIP entry {info.filename!r}"
            relative = safe_relative_name(info.filename)
            if stat.S_ISLNK(info.external_attr >> 16):
                raise SafetyError(f"{label} is a symlink")
            if info.flag_bits & _FLAG_ENCRYPTED:
                raise SafetyError(f"{label} is encrypted")
            if info.file_size:
                entry_ratio = info.file_size / info.compress_size if info.compress_size else float("inf")
                if entry_ratio > max_ratio:
                    raise SafetyError(f"{label} has an absurd compression ratio ({entry_ratio:.0f}:1)")
            declared_total += info.file_size
            if declared_total > max_total_bytes:
                raise SafetyError(f"ZIP declares too much uncompressed data (> {max_total_bytes} bytes)")
            if info.is_dir():
                continue
            destination = safe_destination(target_dir, str(relative), overwrite=overwrite)
            key = destination.resolve()
            if key in seen:
                raise SafetyError(f"Duplicate ZIP destination: {destination}")
            seen.add(key)
            planned.append((info, destination))

        target_dir.mkdir(parents=True, exist_ok=True)
        for info, destination in planned:
            destination.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            fd, temp_name = tempfile.mkstemp(
                dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "wb") as output, archive.open(info) as member:
                    while True:
                        chunk = member.read(_CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > info.file_size:
                            raise SafetyError(
                                f"ZIP entry {info.filename!r} produced more bytes than declared"
                            )
                        if written + actual_total > max_total_bytes:
                            raise SafetyError(f"Extraction exceeds {max_total_bytes} bytes")
                        output.write(chunk)
                if written != info.file_size:
                    raise SafetyError(
                        f"ZIP entry {info.filename!r} produced {written} bytes, "
                        f"expected {info.file_size}"
                    )
                actual_total += written
                if not overwrite and destination.exists():
                    raise SafetyError(f"Refusing to overwrite existing file: {destination}")
                os.replace(temp_name, destination)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)

    return [destination for _, destination in planned]


def safe_write_bytes(dest: Path, data: bytes, *, overwrite: bool = False) -> Path:
    """Atomically write ``data`` to ``dest`` via a ``.tmp`` sibling.

    Refuses to replace an existing file unless ``overwrite`` is true, and
    verifies that both the destination and the temporary file stay in the
    destination's parent directory.
    """
    destination = Path(dest)
    if destination.name in ("", ".", ".."):
        raise SafetyError(f"Invalid destination: {dest!r}")
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    parent_resolved = parent.resolve()
    resolved = (parent / destination.name).resolve()
    if resolved.parent != parent_resolved:
        raise SafetyError(f"Destination escapes its parent directory: {destination}")

    if not overwrite and destination.exists():
        raise SafetyError(f"Refusing to overwrite existing file: {destination}")

    fd, temp_name = tempfile.mkstemp(
        dir=parent, prefix=f".{destination.name}.", suffix=".tmp"
    )
    try:
        if Path(temp_name).resolve().parent != parent_resolved:
            raise SafetyError("Temporary file would be created outside the destination directory")
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        if not overwrite and destination.exists():  # re-check just before the rename
            raise SafetyError(f"Refusing to overwrite existing file: {destination}")
        os.replace(temp_name, destination)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return destination


__all__ = [
    "SafetyError",
    "Assessment",
    "safe_relative_name",
    "safe_destination",
    "assess_zip",
    "assess_wkc",
    "safe_extract_zip",
    "safe_write_bytes",
]
