"""Output filename templates and conflict policies.

Templates use simple ``{name}``-style variables and are always sanitised into a
single safe filename.  The same module is used by the CLI and the GUI so a
saved template behaves identically in both.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import CompressionResult
from .utils import human_size, safe_filename

CONFLICT_POLICIES = ("unique", "overwrite", "skip")

VARIABLES: dict[str, str] = {
    "name": "Original filename including extension",
    "stem": "Original filename without extension",
    "ext": "Output extension without the dot",
    "preset": "Preset or platform name",
    "mode": "Compression mode",
    "target": "Target size, compact (e.g. 19.5MB)",
    "size": "Final size, compact",
    "original": "Original size, compact",
    "saved": "Percentage saved",
    "date": "Date as YYYYMMDD",
    "time": "Time as HHMMSS",
    "datetime": "Date and time as YYYYMMDD-HHMMSS",
    "index": "1-based position in the batch",
    "category": "Detected file category",
    "method": "Winning compression method",
    "part": "Split part number (when splitting)",
    "parts": "Total split parts (when splitting)",
}

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def compact_size(value: int | float) -> str:
    return human_size(value, precision=1).replace(" ", "")


@dataclass
class NamingContext:
    path: Path
    target: int = 0
    mode: str = "auto"
    preset: str = ""
    index: int = 1
    category: str = ""
    now: datetime | None = None
    result: CompressionResult | None = None
    part: int | None = None
    parts: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def values(self) -> dict[str, str]:
        path = Path(self.path)
        now = self.now or datetime.now()
        result = self.result
        final_size = result.final_size if result and result.ok else 0
        saved = 0.0
        if result and result.original_size:
            saved = round((1 - final_size / result.original_size) * 100)
        ext_source = result.output if result and result.output else path
        values: dict[str, str] = {
            "name": path.name,
            "stem": path.stem,
            "ext": ext_source.suffix.lstrip(".").lower() or path.suffix.lstrip(".").lower(),
            "preset": self.preset or "custom",
            "mode": self.mode,
            "target": compact_size(self.target) if self.target else "any",
            "size": compact_size(final_size) if final_size else "pending",
            "original": compact_size(path.stat().st_size if path.exists() else 0),
            "saved": f"{saved}%",
            "date": now.strftime("%Y%m%d"),
            "time": now.strftime("%H%M%S"),
            "datetime": now.strftime("%Y%m%d-%H%M%S"),
            "index": str(self.index),
            "category": self.category or "file",
            "method": (result.method if result and result.ok else "pending").replace(" ", "-"),
            "part": str(self.part or 1),
            "parts": str(self.parts or 1),
        }
        values.update({k: str(v) for k, v in self.extra.items()})
        return values


def render_template(template: str | None, context: NamingContext) -> str:
    """Render a template into a safe filename, preserving the output extension."""
    values = context.values()
    if not template or not template.strip():
        stem = context.path.stem
        ext = values["ext"]
        return f"{stem}.{ext}" if ext else stem

    def substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(values.get(key, match.group(0)))

    rendered = _PLACEHOLDER.sub(substitute, template.strip())
    rendered = safe_filename(rendered)
    stem, dot, suffix = rendered.rpartition(".")
    known = {
        values["ext"], "png", "jpg", "jpeg", "webp", "avif", "gif", "bmp",
        "mp4", "m4a", "mp3", "wav", "ogg", "zip", "tar", "xz", "wkc",
        "json", "txt", "pdf", "html", "css", "xml", "csv",
    }
    if not (dot and stem and suffix.lower() in known):
        ext = values["ext"]
        rendered = f"{rendered}.{ext}" if ext else rendered or "output"
    return rendered


def resolve_output_path(
    template: str | None,
    out_dir: Path | str | None,
    context: NamingContext,
    *,
    policy: str = "unique",
) -> Path | None:
    """Return the destination path for an output, or ``None`` when skipping."""
    if policy not in CONFLICT_POLICIES:
        raise ValueError(f"Unknown conflict policy {policy!r}; choose {', '.join(CONFLICT_POLICIES)}")
    parent = Path(out_dir) if out_dir else context.path.parent
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / render_template(template, context)
    if policy == "overwrite" or not destination.exists():
        return destination
    if policy == "skip":
        return None
    stem, suffix = destination.stem, destination.suffix
    for index in range(2, 10_000):
        candidate = parent / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Could not find a free name for {destination}")


__all__ = [
    "CONFLICT_POLICIES", "VARIABLES", "NamingContext", "compact_size",
    "render_template", "resolve_output_path",
]
