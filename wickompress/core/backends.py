"""Locate optional external backends and report what is available.

WicKompress never hard-fails at import time because a backend is missing.
Each capability is detected lazily and strategies skip themselves with a clear
message when their backend is unavailable.
"""

from __future__ import annotations

import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from .config import load_config


def _is_usable_file(path: Path) -> bool:
    """A bundled binary is real only if it is a non-trivial regular file."""
    try:
        return path.is_file() and path.stat().st_size > 1024
    except OSError:
        return False


def _which_any(names: Iterable[str]) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _first_existing(candidates: Iterable[Path]) -> str | None:
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


@lru_cache(maxsize=1)
def find_ffmpeg() -> str | None:
    """Return a usable ffmpeg executable path, or ``None``."""
    # A PyInstaller build carries its own ffmpeg.  Depending on how the spec
    # declares the destination, PyInstaller may place it at the bundle root or
    # inside a directory named after the destination entry.  Search both, and
    # only ever accept a real non-empty file (not a same-named directory).
    if getattr(sys, "frozen", False):
        bundle = Path(getattr(sys, "_MEIPASS", "."))
        roots = [bundle, Path(sys.executable).resolve().parent]
        for root in roots:
            for pattern in ("ffmpeg.exe", "ffmpeg", "ffmpeg*.exe", "**/ffmpeg*.exe"):
                try:
                    matches = sorted(root.glob(pattern))
                except OSError:
                    continue
                for candidate in matches:
                    if candidate.is_file() and _is_usable_file(candidate):
                        return str(candidate)
    configured = load_config().get("ffmpeg_path")
    if configured and Path(configured).is_file():
        return str(configured)
    env = os.environ.get("FFMPEG_BINARY")
    if env and Path(env).is_file():
        return env
    try:  # imageio-ffmpeg bundles a static binary with no system install
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    return _first_existing((
        Path(os.environ.get("ProgramFiles", "")) / "ffmpeg" / "bin" / "ffmpeg.exe",
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
        Path("/usr/bin/ffmpeg"),
        Path("/usr/local/bin/ffmpeg"),
    ))


@lru_cache(maxsize=1)
def find_ffprobe() -> str | None:
    """Return an ffprobe executable path, or ``None``."""
    configured = load_config().get("ffprobe_path")
    if configured and Path(configured).is_file():
        return str(configured)
    found = shutil.which("ffprobe")
    if found:
        return found
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        probe = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if probe.is_file():
            return str(probe)
    return _first_existing((
        Path(os.environ.get("ProgramFiles", "")) / "ffmpeg" / "bin" / "ffprobe.exe",
        Path("C:/ffmpeg/bin/ffprobe.exe"),
        Path("/usr/bin/ffprobe"),
        Path("/usr/local/bin/ffprobe"),
    ))


@lru_cache(maxsize=1)
def find_magick() -> str | None:
    """Return an ImageMagick 7 ``magick`` executable path, or ``None``."""
    found = shutil.which("magick")
    if found:
        return found
    for candidate in Path(os.environ.get("ProgramFiles", "")).glob(
        "ImageMagick-*/magick.exe"
    ):
        if candidate.is_file():
            return str(candidate)
    return None


@lru_cache(maxsize=1)
def find_7z() -> str | None:
    """Return a 7-Zip executable path, or ``None``."""
    found = _which_any(("7z", "7za", "7zz"))
    if found:
        return found
    return _first_existing((
        Path(os.environ.get("ProgramFiles", "")) / "7-Zip" / "7z.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "7-Zip" / "7z.exe",
        Path("/usr/bin/7z"),
        Path("/usr/local/bin/7z"),
    ))


@lru_cache(maxsize=1)
def find_zstd() -> str | None:
    return _which_any(("zstd", "zstd.exe"))


@lru_cache(maxsize=1)
def find_brotli_cli() -> str | None:
    return _which_any(("brotli", "brotli.exe"))


@lru_cache(maxsize=1)
def find_oxipng() -> str | None:
    return _which_any(("oxipng", "oxipng.exe"))


@lru_cache(maxsize=1)
def find_pngquant() -> str | None:
    return _which_any(("pngquant", "pngquant.exe"))


@lru_cache(maxsize=1)
def find_jpegoptim() -> str | None:
    return _which_any(("jpegoptim", "jpegoptim.exe"))


@lru_cache(maxsize=1)
def find_cwebp() -> str | None:
    return _which_any(("cwebp", "cwebp.exe"))


@lru_cache(maxsize=1)
def find_avifenc() -> str | None:
    return _which_any(("avifenc", "avifenc.exe"))


@lru_cache(maxsize=1)
def find_cjxl() -> str | None:
    return _which_any(("cjxl", "cjxl.exe"))


@lru_cache(maxsize=1)
def find_gifsicle() -> str | None:
    return _which_any(("gifsicle", "gifsicle.exe"))


def has_module(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def capabilities() -> dict[str, Any]:
    """Snapshot of all backends, used by the CLI ``info``/``doctor`` and GUI."""
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    magick = find_magick()
    pillow = has_module("PIL")
    return {
        # external binaries
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "magick": magick,
        "7z": find_7z(),
        "zstd_cli": find_zstd(),
        "brotli_cli": find_brotli_cli(),
        "oxipng": find_oxipng(),
        "pngquant": find_pngquant(),
        "jpegoptim": find_jpegoptim(),
        "cwebp": find_cwebp(),
        "avifenc": find_avifenc(),
        "cjxl": find_cjxl(),
        "gifsicle": find_gifsicle(),
        # python modules
        "pillow": pillow,
        "pillow_heif": has_module("pillow_heif"),
        "pypdf": has_module("pypdf"),
        "pystray": has_module("pystray"),
        "tkinterdnd2": has_module("tkinterdnd2"),
        "tkinter": has_module("tkinter"),
        "imageio_ffmpeg": has_module("imageio_ffmpeg"),
        "cryptography": has_module("cryptography"),
        "watchdog": has_module("watchdog"),
        "rich": has_module("rich"),
        "tqdm": has_module("tqdm"),
        "psutil": has_module("psutil"),
        "lz4": has_module("lz4"),
        "py7zr": has_module("py7zr"),
        "zstandard": has_module("zstandard"),
        "brotli": has_module("brotli"),
        "pytest": has_module("pytest"),
        "ruff": has_module("ruff"),
        "mypy": has_module("mypy"),
        # derived readiness
        "stdlib_codecs": True,
        "ffmpeg_ready": ffmpeg is not None,
        "ffprobe_ready": ffprobe is not None,
        "image_ready": pillow or magick is not None,
        "archive_ready": find_7z() is not None or has_module("py7zr"),
        "watch_ready": has_module("watchdog"),
    }


def clear_cache() -> None:
    for name in (
        "find_ffmpeg", "find_ffprobe", "find_magick", "find_7z", "find_zstd",
        "find_brotli_cli", "find_oxipng", "find_pngquant", "find_jpegoptim",
        "find_cwebp", "find_avifenc", "find_cjxl", "find_gifsicle", "capabilities",
    ):
        func = globals().get(name)
        cache_clear = getattr(func, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()
