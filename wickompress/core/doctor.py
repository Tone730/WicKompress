"""Environment health checks for WicKompress (the ``doctor`` command).

Every check is defensive: a missing optional dependency, an unwritable
optional directory or an unavailable disk query is reported as a
:class:`Check` with a ``warn``/``fail``/``skip`` status instead of raising to
the caller.  Webhook environment variables are inspected by *name only* - their
values are never placed in a check detail or in the rendered report.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .backends import (
    find_7z, find_avifenc, find_brotli_cli, find_cjxl, find_cwebp, find_ffmpeg,
    find_ffprobe, find_gifsicle, find_jpegoptim, find_magick, find_oxipng,
    find_pngquant, find_zstd,
)
from .config import config_path
from .plugins import plugin_dir
from .utils import human_size

_MIB = 1024 * 1024
_DISK_WARN = 500 * _MIB
_DISK_FAIL = 100 * _MIB
_WEBHOOK_VARS = ("DISCORD_WEBHOOK_URL", "WICKOMPRESS_WEBHOOK")


@dataclass
class Check:
    """One environment check and its human-readable result."""

    name: str
    status: str  # "ok" | "warn" | "fail" | "skip"
    detail: str
    fix: str = ""


def _python_check() -> Check:
    info = sys.version_info
    current = ".".join(str(part) for part in info[:3])
    if (info.major, info.minor) >= (3, 10):
        return Check("Python version", "ok", f"{current} (>= 3.10 required)")
    return Check(
        "Python version",
        "fail",
        f"{current} is older than the required 3.10",
        "Install Python 3.10 or newer and run WicKompress with that interpreter.",
    )


def _codecs_check() -> Check:
    missing: list[str] = []
    for name in ("lzma", "bz2", "gzip", "zlib"):
        try:
            __import__(name)
        except Exception as exc:  # pragma: no cover - broken stdlib is rare
            missing.append(f"{name} ({type(exc).__name__})")
    if missing:
        return Check(
            "Standard-library codecs",
            "fail",
            "unavailable: " + ", ".join(missing),
            "Reinstall Python with its standard library intact.",
        )
    return Check("Standard-library codecs", "ok", "lzma, bz2, gzip and zlib are importable")


def _optional_module(name: str, label: str, fix: str, *, status: str = "warn") -> Check:
    """Report an optional Python dependency without ever raising."""
    try:
        module = __import__(name)
    except Exception as exc:
        return Check(label, status, f"not installed ({type(exc).__name__})", fix)
    version = getattr(module, "__version__", "")
    detail = f"available{(' ' + str(version)) if version else ''}"
    return Check(label, "ok", detail)


def _optional_tool(label: str, path: str | None, fix: str, *, status: str = "warn") -> Check:
    if path:
        return Check(label, "ok", path)
    return Check(label, status, "not found", fix)


def _writable_check(directory: Path, name: str, fix: str) -> Check:
    """Create a temporary probe file in ``directory`` and remove it again."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, probe_name = tempfile.mkstemp(
            prefix=".wickompress_probe_", dir=str(directory)
        )
        try:
            os.write(descriptor, b"ok")
        finally:
            os.close(descriptor)
            Path(probe_name).unlink(missing_ok=True)
    except Exception as exc:
        return Check(name, "fail", f"{directory}: {type(exc).__name__}: {exc}", fix)
    return Check(name, "ok", f"writable: {directory}")


def _disk_check() -> Check:
    directory = config_path().parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
        free = int(shutil.disk_usage(directory).free)
    except Exception as exc:
        return Check(
            "Free disk space", "skip",
            f"cannot measure {directory}: {type(exc).__name__}: {exc}",
        )
    where = str(getattr(directory, "drive", "") or directory)
    detail = f"{human_size(free)} free on {where}"
    if free < _DISK_FAIL:
        return Check(
            "Free disk space", "fail", detail,
            "Free at least 500 MiB before compressing large files.",
        )
    if free < _DISK_WARN:
        return Check(
            "Free disk space", "warn", detail,
            "Disk space is getting low; free some room to avoid failed writes.",
        )
    return Check("Free disk space", "ok", detail)


def _webhook_check() -> Check:
    present = [name for name in _WEBHOOK_VARS if os.environ.get(name)]
    if not present:
        return Check(
            "Webhook environment", "skip",
            "no webhook environment variables set (optional)",
        )
    return Check(
        "Webhook environment", "ok",
        "set: " + ", ".join(present) + " (values hidden)",
    )


def check() -> list[Check]:
    """Run every environment check and return an ordered list of results."""
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    checks = [
        _python_check(),
        _codecs_check(),
        _optional_tool(
            "ffmpeg", ffmpeg,
            "Install ffmpeg and add it to PATH, or set FFMPEG_BINARY / "
            "the 'ffmpeg_path' config key to its full path. "
            "Enables video/audio strategies and richer media probes.",
        ),
        _optional_tool(
            "ffprobe", ffprobe,
            "Install ffprobe (usually bundled with ffmpeg) and add it to PATH, "
            "or set 'ffprobe_path' in config. Enables accurate JSON media inspection.",
        ),
        _optional_tool(
            "ImageMagick (magick)", find_magick(),
            "Install ImageMagick and add `magick` to PATH to unlock extra image conversion/optimization candidates.",
        ),
        _optional_tool(
            "7-Zip (7z)", find_7z(),
            "Install 7-Zip and add 7z to PATH for optional high-ratio archive tooling/interop.",
            status="skip",
        ),
        _optional_tool(
            "zstd CLI", find_zstd(),
            "Install zstd (or use a Python zstandard wheel if available) for fast high-ratio compression options.",
            status="skip",
        ),
        _optional_tool(
            "brotli CLI", find_brotli_cli(),
            "Install brotli CLI (or Python brotli wheel if available) for text-friendly compression options.",
            status="skip",
        ),
        _optional_tool(
            "oxipng", find_oxipng(),
            "Install oxipng for lossless PNG optimization candidates.",
            status="skip",
        ),
        _optional_tool(
            "pngquant", find_pngquant(),
            "Install pngquant for lossy palette-based PNG optimization candidates.",
            status="skip",
        ),
        _optional_tool(
            "jpegoptim", find_jpegoptim(),
            "Install jpegoptim for JPEG stripping/recompression candidates.",
            status="skip",
        ),
        _optional_tool(
            "cwebp", find_cwebp(),
            "Install WebP tools (cwebp) for additional WebP encoding candidates.",
            status="skip",
        ),
        _optional_tool(
            "avifenc", find_avifenc(),
            "Install libavif tools (avifenc) for additional AVIF encoding candidates.",
            status="skip",
        ),
        _optional_tool(
            "cjxl", find_cjxl(),
            "Install JPEG XL tools (cjxl) for experimental JPEG XL candidates.",
            status="skip",
        ),
        _optional_tool(
            "gifsicle", find_gifsicle(),
            "Install gifsicle for GIF optimization candidates.",
            status="skip",
        ),
        _optional_module(
            "PIL", "Pillow",
            "Install with `pip install Pillow` for image compression and previews.",
        ),
        _optional_module(
            "pypdf", "pypdf",
            "Install with `pip install pypdf` for PDF strategies.",
        ),
        _optional_module(
            "pystray", "pystray",
            "Install with `pip install pystray` for the system-tray icon.",
        ),
        _optional_module(
            "tkinterdnd2", "tkinterdnd2",
            "Install with `pip install tkinterdnd2` for drag-and-drop in the GUI.",
        ),
        _optional_module(
            "pillow_heif", "AVIF / HEIC support",
            "Install with `pip install pillow-heif` to enable AVIF/HEIC decoding.",
        ),
        _optional_module(
            "imageio_ffmpeg", "imageio-ffmpeg",
            "Install with `pip install imageio-ffmpeg` to provide a bundled ffmpeg fallback on some platforms.",
            status="skip",
        ),
        _optional_module(
            "cryptography", "cryptography",
            "Install with `pip install cryptography` to enable future encrypted/signed container/archive features.",
            status="skip",
        ),
        _optional_module(
            "watchdog", "watchdog",
            "Install with `pip install watchdog` for efficient filesystem watching (watch mode can fall back to polling).",
            status="skip",
        ),
        _optional_module(
            "rich", "rich",
            "Install with `pip install rich` for enhanced CLI tables/progress rendering (plain output remains available).",
            status="skip",
        ),
        _optional_module(
            "tqdm", "tqdm",
            "Install with `pip install tqdm` for progress bars in compatible CLI flows.",
            status="skip",
        ),
        _optional_module(
            "psutil", "psutil",
            "Install with `pip install psutil` for richer system/job diagnostics.",
            status="skip",
        ),
        _optional_module(
            "lz4", "lz4 (Python)",
            "Install with `pip install lz4` for optional fast compression candidates (may require build tools on Python 3.15/Windows).",
            status="skip",
        ),
        _optional_module(
            "py7zr", "py7zr",
            "Install with `pip install py7zr` for Python-side 7z archive support (may require build tools on Python 3.15/Windows).",
            status="skip",
        ),
        _optional_module(
            "zstandard", "zstandard (Python)",
            "Install with `pip install zstandard` if a compatible wheel is available for your Python/OS; stdlib codecs remain fully supported.",
            status="skip",
        ),
        _optional_module(
            "brotli", "brotli (Python)",
            "Install with `pip install brotli` if a compatible wheel is available for your Python/OS; stdlib codecs remain fully supported.",
            status="skip",
        ),
        _optional_module(
            "pytest", "pytest",
            "Install with `pip install pytest` for running/extending the test suite with pytest.",
            status="skip",
        ),
        _optional_module(
            "ruff", "ruff",
            "Install with `pip install ruff` for fast linting/formatting checks.",
            status="skip",
        ),
        _optional_module(
            "mypy", "mypy",
            "Install with `pip install mypy` for optional static type checking.",
            status="skip",
        ),
        _writable_check(
            config_path().parent, "Config directory",
            "Set WICKOMPRESS_CONFIG to a path in a directory you can write to.",
        ),
        _writable_check(
            plugin_dir(), "Plugins directory",
            "Set WICKOMPRESS_PLUGINS to a writable directory, or fix its permissions.",
        ),
        _disk_check(),
        _webhook_check(),
    ]
    # Extra context: if imageio-ffmpeg is installed but ffmpeg binary not resolved.
    try:
        import imageio_ffmpeg  # type: ignore  # noqa: F401
        has_imageio = True
    except Exception:
        has_imageio = False
    if has_imageio and not ffmpeg:
        checks.append(Check(
            "ffmpeg (imageio fallback)",
            "warn",
            "imageio-ffmpeg is installed but no usable ffmpeg binary was resolved",
            "Reinstall imageio-ffmpeg or install a system ffmpeg and set PATH/FFMPEG_BINARY.",
        ))
    return checks


def has_failures(checks: list[Check]) -> bool:
    """Return ``True`` if at least one check has ``fail`` status."""
    return any(item.status == "fail" for item in checks)


def overall(checks: list[Check]) -> str:
    """Return a one-line verdict for a set of checks."""
    counts = {status: 0 for status in ("ok", "warn", "fail", "skip")}
    for item in checks:
        if item.status in counts:
            counts[item.status] += 1
    tally = (
        f"{counts['ok']} ok, {counts['warn']} warning(s), "
        f"{counts['fail']} failure(s), {counts['skip']} skipped"
    )
    if counts["fail"]:
        return f"FAIL - {tally}. Fix the failures above before compressing."
    if counts["warn"]:
        return f"OK with warnings - {tally}. Optional features may be unavailable."
    return f"OK - all checks passed ({tally})."


def render(checks: list[Check]) -> str:
    """Render checks as an aligned plain-text report."""
    headers = ["STATUS", "CHECK", "DETAIL"]
    rows = [[item.status.upper(), item.name, item.detail] for item in checks]
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells)).rstrip()

    output = [
        "WicKompress environment check",
        "=" * 72,
        line(headers),
        "  ".join("-" * width for width in widths),
    ]
    output.extend(line(row) for row in rows)
    output.extend(["", overall(checks)])

    fixes = [item for item in checks if item.fix and item.status != "ok"]
    if fixes:
        output.extend(["", "How to fix:"])
        for item in fixes:
            output.append(f"  {item.name}: {item.fix}")
    return "\n".join(output)


__all__ = ["Check", "check", "has_failures", "overall", "render"]


def has_failures(checks: list[Check]) -> bool:
    """Return ``True`` if at least one check has ``fail`` status."""
    return any(item.status == "fail" for item in checks)


def overall(checks: list[Check]) -> str:
    """Return a one-line verdict for a set of checks."""
    counts = {status: 0 for status in ("ok", "warn", "fail", "skip")}
    for item in checks:
        if item.status in counts:
            counts[item.status] += 1
    tally = (
        f"{counts['ok']} ok, {counts['warn']} warning(s), "
        f"{counts['fail']} failure(s), {counts['skip']} skipped"
    )
    if counts["fail"]:
        return f"FAIL - {tally}. Fix the failures above before compressing."
    if counts["warn"]:
        return f"OK with warnings - {tally}. Optional features may be unavailable."
    return f"OK - all checks passed ({tally})."


def render(checks: list[Check]) -> str:
    """Render checks as an aligned plain-text report."""
    headers = ["STATUS", "CHECK", "DETAIL"]
    rows = [[item.status.upper(), item.name, item.detail] for item in checks]
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells)).rstrip()

    output = [
        "WicKompress environment check",
        "=" * 72,
        line(headers),
        "  ".join("-" * width for width in widths),
    ]
    output.extend(line(row) for row in rows)
    output.extend(["", overall(checks)])

    fixes = [item for item in checks if item.fix and item.status != "ok"]
    if fixes:
        output.extend(["", "How to fix:"])
        for item in fixes:
            output.append(f"  {item.name}: {item.fix}")
    return "\n".join(output)


__all__ = ["Check", "check", "has_failures", "overall", "render"]
