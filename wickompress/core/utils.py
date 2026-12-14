"""Small, dependency-free helpers shared across WicKompress."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import BinaryIO

_UNITS = {
    "B": 1,
    "KB": 1000,
    "KIB": 1024,
    "MB": 1000**2,
    "MIB": 1024**2,
    "GB": 1000**3,
    "GIB": 1024**3,
    "TB": 1000**4,
    "TIB": 1024**4,
}
_SIZE_RE = re.compile(r"^\s*([\d.]+)\s*([a-zA-Z]*)\s*$")


def human_size(num_bytes: float, *, precision: int = 1) -> str:
    """Return a compact human-readable byte count (e.g. ``"1.4 MiB"``)."""
    value = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.{precision}f} {unit}"
        value /= 1024
    return f"{value:.{precision}f} TiB"  # pragma: no cover


def parse_size(text: str | int | float) -> int:
    """Parse a size such as ``"20MB"``, ``"20 MiB"`` or ``"1.5gb"`` to bytes.

    Bare numbers are interpreted as bytes.  Decimal units (MB) use 1000-based
    sizes; binary units (MiB) use 1024-based sizes, matching Discord's
    advertised limits which are decimal.
    """
    if isinstance(text, (int, float)):
        return max(0, int(text))
    match = _SIZE_RE.match(str(text))
    if not match:
        raise ValueError(f"Invalid size: {text!r}")
    amount = float(match.group(1))
    unit = match.group(2).upper() or "B"
    if unit not in _UNITS:
        raise ValueError(f"Unknown size unit {unit!r} in {text!r}")
    return max(0, int(amount * _UNITS[unit]))


def sha256_file(path: Path | str, *, chunk_size: int = 1024 * 1024) -> str:
    """Stream a file through SHA-256 and return its hex digest."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ensure_parent(path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def safe_filename(name: str, *, fallback: str = "file") -> str:
    """Strip path separators and control characters from a filename."""
    name = os.path.basename(str(name)).strip()
    name = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", name)
    name = name.strip(" .")
    return name or fallback


def unique_path(path: Path) -> Path:
    """Return ``path`` or a ``path (2)``-style sibling if it already exists."""
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    for index in range(2, 10_000):
        candidate = parent / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Could not find a free name for {path}")


def copy_stream(source: BinaryIO, dest: BinaryIO, *, chunk_size: int = 1024 * 1024) -> int:
    """Copy bytes between binary streams, returning the number of bytes copied."""
    total = 0
    while True:
        chunk = source.read(chunk_size)
        if not chunk:
            break
        dest.write(chunk)
        total += len(chunk)
    return total


def percent(part: int | float, whole: int | float) -> float:
    if not whole:
        return 0.0
    return round((1 - part / whole) * 100, 1)


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"
