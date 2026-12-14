"""Datatypes that flow through the compression pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Compression intent.  ``auto`` tries lossless first, then carefully tuned
#: lossy.  ``lossless`` never degrades data.  ``aggressive`` favours size.
MODES = ("auto", "lossless", "balanced", "aggressive")

#: File categories used by the detector and strategy registry.
CATEGORIES = (
    "image",
    "video",
    "audio",
    "text",
    "archive",
    "document",
    "binary",
)


@dataclass
class FileContext:
    """Everything the pipeline knows about one input file before work starts."""

    path: Path
    size: int
    category: str
    extension: str
    detected_by: str = "extension"
    sha256: str | None = None

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class Candidate:
    """One possible output produced by a strategy."""

    path: Path
    size: int
    lossless: bool
    method: str
    note: str = ""
    quality: float | None = None
    codec: str | None = None
    psnr: float | None = None  # peak signal-to-noise ratio in dB (images)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "size": self.size,
            "lossless": self.lossless,
            "method": self.method,
            "note": self.note,
            "quality": self.quality,
            "codec": self.codec,
            "psnr_db": self.psnr,
        }


@dataclass
class CompressionResult:
    """Final outcome for a single input file."""

    input: Path
    original_size: int
    target: int
    mode: str
    ok: bool
    output: Path | None = None
    final_size: int = 0
    method: str = "none"
    lossless: bool = True
    message: str = ""
    candidates: list[Candidate] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    extra_outputs: list[Path] = field(default_factory=list)
    elapsed: float = 0.0
    dry_run: bool = False
    cancelled: bool = False
    #: Seconds spent in each pipeline stage (detect, strategies, select, write).
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def saved_bytes(self) -> int:
        return max(0, self.original_size - self.final_size)

    def as_dict(self) -> dict[str, Any]:
        return {
            "input": str(self.input),
            "original_size": self.original_size,
            "final_size": self.final_size,
            "target": self.target,
            "mode": self.mode,
            "ok": self.ok,
            "output": str(self.output) if self.output else None,
            "method": self.method,
            "lossless": self.lossless,
            "message": self.message,
            "saved_bytes": self.saved_bytes,
            "saved_percent": round(self.saved_bytes / self.original_size * 100, 1)
            if self.original_size
            else 0.0,
            "candidates": [c.as_dict() for c in self.candidates],
            "errors": self.errors,
            "extra_outputs": [str(p) for p in self.extra_outputs],
            "elapsed": round(self.elapsed, 3),
            "dry_run": self.dry_run,
            "cancelled": self.cancelled,
            "timings": {k: round(v, 4) for k, v in self.timings.items()},
        }


@dataclass
class Preset:
    """A named, reusable set of compression settings."""

    name: str
    target: int
    mode: str = "auto"
    description: str = ""
    strip_metadata: bool = False
    split: bool = False
    builtin: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "target": self.target,
            "mode": self.mode,
            "description": self.description,
            "strip_metadata": self.strip_metadata,
            "split": self.split,
            "builtin": self.builtin,
        }
