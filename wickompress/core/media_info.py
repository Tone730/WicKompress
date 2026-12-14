"""Media inspection helpers built on optional Pillow / ffmpeg / ffprobe.

Everything in this module degrades gracefully: ``probe`` prefers ``ffprobe`` JSON
when available, falls back to ffmpeg banner parsing or the file extension, and
the Pillow-based helpers return an ``error`` result (or raise a clear
``ValueError`` for an empty gallery) instead of failing at import time.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .backends import find_ffmpeg, find_ffprobe
from .detector import EXTENSION_CATEGORIES
from .utils import format_duration, human_size

_MEDIA_KINDS = frozenset({"image", "video", "audio"})
_SUBTITLE_SUFFIXES = frozenset({".srt", ".vtt", ".ass"})

# Contact-sheet geometry (kept public so callers/tests can predict the size).
CELL_PADDING = 4
LABEL_HEIGHT = 18

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_BITRATE_RE = re.compile(r"bitrate:\s*(\d+)\s*kb/s", re.IGNORECASE)
_CONTAINER_RE = re.compile(r"Input\s+#\d+,\s*(.*?),\s*from", re.IGNORECASE)
_STREAM_RE = re.compile(
    r"Stream\s+#\d+:\d+[^:]*:\s*(Video|Audio|Subtitle|Data|Attachment):\s*(.*)",
    re.IGNORECASE,
)
_RES_RE = re.compile(r"(?<!\d)([1-9]\d{1,4})x([1-9]\d{1,4})(?!\d)")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps", re.IGNORECASE)
_RATE_RE = re.compile(r"(\d{2,6})\s*Hz", re.IGNORECASE)
_CHANNELS_RE = re.compile(r"\b(mono|stereo|[\d.]+\s*channels?)\b", re.IGNORECASE)


@dataclass
class MediaInfo:
    """Normalised metadata for one media file, whatever backend produced it."""

    path: Path
    kind: str = "unknown"  # "image" | "video" | "audio" | "unknown"
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    streams: list[dict] = field(default_factory=list)
    bitrate: int | None = None  # bits per second
    details: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "kind": self.kind,
            "duration": self.duration,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "streams": self.streams,
            "bitrate": self.bitrate,
            "details": self.details,
            "notes": self.notes,
        }


def _kind_from_extension(path: Path) -> str:
    """Return image/video/audio for a known suffix, else ``"unknown"``."""
    ext = path.suffix.lower().lstrip(".")
    kind = EXTENSION_CATEGORIES.get(ext, "unknown")
    return kind if kind in _MEDIA_KINDS else "unknown"


def _parse_stream_line(line: str) -> dict[str, Any] | None:
    match = _STREAM_RE.search(line)
    if not match:
        return None
    stype = match.group(1).lower()
    description = match.group(2).strip()
    stream: dict[str, Any] = {
        "type": stype,
        "codec": description.split()[0].rstrip(",") if description else None,
        "description": description,
    }
    if stype == "video":
        res = _RES_RE.search(description)
        if res:
            stream["width"], stream["height"] = int(res.group(1)), int(res.group(2))
        fps = _FPS_RE.search(description)
        if fps:
            stream["fps"] = float(fps.group(1))
    elif stype == "audio":
        rate = _RATE_RE.search(description)
        if rate:
            stream["sample_rate"] = int(rate.group(1))
        channels = _CHANNELS_RE.search(description)
        if channels:
            stream["channels"] = channels.group(1)
    return stream


def _parse_ffmpeg_output(text: str, info: MediaInfo) -> None:
    """Fill ``info`` from ffmpeg's human-readable stderr banner."""
    duration = _DURATION_RE.search(text)
    if duration:
        hours, minutes, seconds = duration.groups()
        info.duration = round(
            int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3
        )
    bitrate = _BITRATE_RE.search(text)
    if bitrate:
        info.bitrate = int(bitrate.group(1)) * 1000
    container = _CONTAINER_RE.search(text)
    if container:
        info.details["container"] = container.group(1).strip()

    for line in text.splitlines():
        stream = _parse_stream_line(line)
        if stream is not None:
            info.streams.append(stream)

    _finalize_kind(info)


def _finalize_kind(info: MediaInfo) -> None:
    video_streams = [s for s in info.streams if s.get("type") == "video"]
    if video_streams:
        primary = video_streams[0]
        if info.width is None and "width" in primary:
            info.width = primary.get("width")
        if info.height is None and "height" in primary:
            info.height = primary.get("height")
        if info.fps is None and "fps" in primary:
            info.fps = primary.get("fps")

    # ffprobe/ffmpeg report still images as a video stream; trust the extension.
    if info.kind == "image":
        return
    if any(s.get("type") == "video" for s in info.streams):
        info.kind = "video"
    elif any(s.get("type") == "audio" for s in info.streams):
        info.kind = "audio"


def _parse_fps(value: Any) -> float | None:
    if value in (None, "0/0", "N/A"):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value)
    if "/" in text:
        try:
            num, den = text.split("/", 1)
            den_f = float(den)
            if den_f == 0:
                return None
            return round(float(num) / den_f, 3)
        except Exception:
            return None
    try:
        return float(text)
    except Exception:
        return None


def _probe_with_ffprobe(path: Path, info: MediaInfo) -> bool:
    exe = find_ffprobe()
    if not exe:
        return False
    try:
        proc = subprocess.run(
            [
                exe, "-v", "error",
                "-show_format", "-show_streams",
                "-of", "json", str(path),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
    except Exception as exc:
        info.notes.append(f"ffprobe could not run: {exc}")
        return False
    stdout = getattr(proc, "stdout", "") or ""
    if proc.returncode != 0 and not stdout.strip():
        info.notes.append("ffprobe reported no JSON output")
        return False
    try:
        data = json.loads(stdout or "{}")
    except Exception as exc:
        info.notes.append(f"ffprobe JSON parse failed: {exc}")
        return False

    fmt = data.get("format") or {}
    if fmt.get("duration") is not None:
        try:
            info.duration = round(float(fmt["duration"]), 3)
        except Exception:
            pass
    if fmt.get("bit_rate") is not None:
        try:
            info.bitrate = int(float(fmt["bit_rate"]))
        except Exception:
            pass
    if fmt.get("format_name"):
        info.details["container"] = str(fmt.get("format_name"))

    streams = []
    for raw in data.get("streams") or []:
        stype = str(raw.get("codec_type") or "unknown").lower()
        stream: dict[str, Any] = {
            "type": stype,
            "codec": raw.get("codec_name") or raw.get("codec_tag_string"),
            "description": raw.get("codec_long_name") or raw.get("codec_name") or "",
        }
        if stype == "video":
            if raw.get("width") is not None:
                try:
                    stream["width"] = int(raw["width"])
                except Exception:
                    pass
            if raw.get("height") is not None:
                try:
                    stream["height"] = int(raw["height"])
                except Exception:
                    pass
            fps = _parse_fps(raw.get("avg_frame_rate") or raw.get("r_frame_rate"))
            if fps is not None:
                stream["fps"] = fps
        elif stype == "audio":
            if raw.get("sample_rate") is not None:
                try:
                    stream["sample_rate"] = int(raw["sample_rate"])
                except Exception:
                    pass
            if raw.get("channels") is not None:
                stream["channels"] = raw.get("channels")
            if raw.get("channel_layout"):
                stream["channel_layout"] = raw.get("channel_layout")
        if raw.get("bit_rate") is not None:
            try:
                stream["bit_rate"] = int(float(raw["bit_rate"]))
            except Exception:
                pass
        streams.append(stream)
    info.streams = streams
    info.details["probe_backend"] = "ffprobe"
    _finalize_kind(info)
    if not info.streams and info.duration is None:
        info.notes.append("ffprobe reported no media streams for this file")
    return True


def probe(path: Path | str) -> MediaInfo:
    """Inspect a file with ffprobe/ffmpeg without writing an output file.

    Prefers ffprobe JSON for accuracy. Falls back to ffmpeg banner parsing, or
    extension-only inference when neither tool is available.
    """
    path = Path(path)
    info = MediaInfo(path=path, kind=_kind_from_extension(path))
    if not path.is_file():
        info.notes.append("Not a regular file")
        return info

    if _probe_with_ffprobe(path, info):
        return info

    exe = find_ffmpeg()
    if not exe:
        info.notes.append("ffmpeg/ffprobe unavailable; kind inferred from extension")
        return info

    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
    except Exception as exc:  # OSError, TimeoutExpired, anything unexpected
        info.notes.append(f"ffmpeg could not run: {exc}")
        return info

    try:
        _parse_ffmpeg_output(getattr(proc, "stderr", "") or "", info)
        info.details["probe_backend"] = "ffmpeg"
    except Exception as exc:  # never let a weird ffmpeg build break callers
        info.notes.append(f"Could not fully parse ffmpeg output: {exc}")
    if not info.streams and info.duration is None:
        info.notes.append("ffmpeg reported no media streams for this file")
    return info


def image_report(path: Path | str) -> dict[str, Any]:
    """Pillow-only analysis plus concrete format recommendations."""
    path = Path(path)
    try:
        from PIL import Image  # type: ignore
    except Exception as exc:  # pragma: no cover - Pillow is optional
        return {
            "path": str(path),
            "error": f"Pillow unavailable: {exc}",
            "recommendations": [],
        }

    try:
        with Image.open(path) as image:
            image.load()
            width, height = image.size
            fmt = image.format
            mode = image.mode
            has_alpha = "A" in image.getbands() or "transparency" in image.info
            metadata_entries = len(image.info)
            try:
                exif_entries = len(image.getexif())
            except Exception:
                exif_entries = 0

            probe_image = image.convert("RGBA" if has_alpha else "RGB")
            quantised = probe_image.quantize(colors=256)
            used = quantised.getcolors(maxcolors=256)
            distinct_colors = len(used) if used else 256

        recommendations: list[str] = []
        if has_alpha:
            recommendations.append(
                "Keep a channel for transparency: lossless WebP is usually "
                "smaller than PNG with identical alpha quality."
            )
        if distinct_colors <= 16:
            recommendations.append(
                f"Only ~{distinct_colors} colours detected: an indexed/palette "
                "PNG will cut size dramatically."
            )
        if exif_entries >= 5:
            recommendations.append(
                f"{exif_entries} EXIF entries found: strip metadata before sharing."
            )
        recommendations.append(
            "AVIF can shrink photos further where supported; verify decoder "
            "compatibility before switching."
        )

        return {
            "path": str(path),
            "format": fmt,
            "mode": mode,
            "size": [width, height],
            "width": width,
            "height": height,
            "alpha": has_alpha,
            "distinct_colors": distinct_colors,
            "metadata_entries": metadata_entries,
            "exif_entries": exif_entries,
            "recommendations": recommendations,
        }
    except Exception as exc:
        return {
            "path": str(path),
            "error": f"{type(exc).__name__}: {exc}",
            "recommendations": [],
        }


def contact_sheet(
    paths: Any,
    out: Path | str,
    *,
    cols: int = 4,
    thumb: int = 160,
    labels: bool = True,
    bg: tuple[int, int, int] = (14, 20, 32),
) -> Path:
    """Save a labelled thumbnail grid as PNG; skip unreadable inputs."""
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps  # type: ignore
    except Exception as exc:  # pragma: no cover - Pillow is optional
        raise ValueError(f"Pillow is required for contact sheets: {exc}") from exc

    out = Path(out)
    cols = max(1, int(cols))
    thumb = max(1, int(thumb))

    opened: list[tuple[Path, Any]] = []
    for raw in paths:
        path = Path(raw)
        try:
            with Image.open(path) as image:
                image.load()
                opened.append((path, image.convert("RGB").copy()))
        except Exception:
            continue  # unreadable file: skip it rather than fail the sheet
    if not opened:
        raise ValueError("No readable images found for the contact sheet")

    label_height = LABEL_HEIGHT if labels else 0
    cell_w = thumb + 2 * CELL_PADDING
    cell_h = thumb + label_height + 2 * CELL_PADDING
    rows = (len(opened) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), bg)
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()

    for index, (path, image) in enumerate(opened):
        row, col = divmod(index, cols)
        x = col * cell_w + CELL_PADDING
        y = row * cell_h + CELL_PADDING
        fitted = ImageOps.contain(image, (thumb, thumb))
        sheet.paste(fitted, (x, y))
        if labels:
            text = path.name
            try:
                while len(text) > 1 and draw.textlength(text, font=font) > cell_w:
                    text = text[:-1]
            except Exception:  # pragma: no cover - very old Pillow fallback
                text = text[: max(1, cell_w // 6)]
            draw.text((x, y + thumb + 2), text, fill=(240, 244, 252), font=font)

    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, format="PNG")
    return out


def sidecar_subtitles(path: Path | str) -> list[Path]:
    """Return sorted ``.srt``/``.vtt``/``.ass`` files sharing ``path``'s stem."""
    path = Path(path)
    try:
        entries = list(path.parent.iterdir())
    except OSError:
        return []
    return sorted(
        entry
        for entry in entries
        if entry.is_file()
        and entry.stem == path.stem
        and entry.suffix.lower() in _SUBTITLE_SUFFIXES
    )


def render(info: MediaInfo) -> str:
    """Return a compact, one-page human-readable media report."""
    lines = [
        "Media report",
        "============",
        f"File       : {info.path.name}",
        f"Path       : {info.path}",
        f"Kind       : {info.kind}",
    ]
    if info.duration is not None:
        lines.append(
            f"Duration   : {format_duration(info.duration)} ({info.duration:.2f}s)"
        )
    else:
        lines.append("Duration   : n/a")
    try:
        lines.append(f"Size       : {human_size(info.path.stat().st_size)}")
    except OSError:
        pass
    if info.width is not None and info.height is not None:
        lines.append(f"Dimensions : {info.width}x{info.height}")
    if info.fps is not None:
        lines.append(f"Frame rate : {info.fps:g} fps")
    if info.bitrate is not None:
        lines.append(f"Bitrate    : {info.bitrate // 1000} kb/s")
    if info.details.get("container"):
        lines.append(f"Container  : {info.details['container']}")
    lines.append(f"Streams    : {len(info.streams)}")
    for index, stream in enumerate(info.streams):
        stype = stream.get("type", "?")
        codec = stream.get("codec") or "?"
        extra = ""
        if stype == "video" and stream.get("width") and stream.get("height"):
            extra = f"  {stream['width']}x{stream['height']}"
            if stream.get("fps"):
                extra += f"  {stream['fps']:g}fps"
        elif stream.get("sample_rate"):
            extra = f"  {stream['sample_rate']} Hz"
        lines.append(f"  [{index}] {stype:8} {codec}{extra}")

    subtitles = sidecar_subtitles(info.path)
    if subtitles:
        lines.append("Subtitles  : " + ", ".join(p.name for p in subtitles))
    if info.notes:
        lines.append("Notes      :")
        for note in info.notes:
            lines.append(f"  - {note}")
    return "\n".join(lines)


__all__ = [
    "CELL_PADDING",
    "LABEL_HEIGHT",
    "MediaInfo",
    "contact_sheet",
    "image_report",
    "probe",
    "render",
    "sidecar_subtitles",
]
