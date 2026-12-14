"""Validate and prepare artifacts for saving or Discord sharing.

This module never sends files and never handles credentials.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from .utils import sha256_file

DISCORD_FREE_TARGET = 9_500_000
DISCORD_FREE_LIMIT = 10_000_000


@dataclass
class ArtifactReport:
    source: str
    original_bytes: int
    final_bytes: int
    target_bytes: int
    fits: bool
    parts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sha256: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class PreflightResult:
    ok: bool
    files: list[Path]
    reports: list[ArtifactReport]
    problems: list[str] = field(default_factory=list)
    manifest: Path | None = None


def validate_files(
    paths: Iterable[Path | str],
    *,
    target_bytes: int = DISCORD_FREE_TARGET,
    hard_limit: int = DISCORD_FREE_LIMIT,
    require_checksums: bool = False,
) -> PreflightResult:
    """Check that artifacts exist, are regular files, and fit the target."""
    if target_bytes <= 0 or hard_limit <= 0:
        raise ValueError("Size limits must be positive")
    if target_bytes > hard_limit:
        raise ValueError("target_bytes cannot exceed hard_limit")

    files: list[Path] = []
    reports: list[ArtifactReport] = []
    problems: list[str] = []
    seen: set[str] = set()

    for raw in paths:
        path = Path(raw).expanduser()
        key = str(path.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)

        if not path.exists():
            problems.append(f"Missing file: {path}")
            continue
        if not path.is_file():
            problems.append(f"Not a regular file: {path}")
            continue

        size = path.stat().st_size
        fits = size <= target_bytes
        warnings: list[str] = []
        if target_bytes < size <= hard_limit:
            warnings.append("File fits the hard platform limit but exceeds the safe target.")
        checksum = sha256_file(path) if require_checksums else ""
        report = ArtifactReport(
            source=str(path),
            original_bytes=size,
            final_bytes=size,
            target_bytes=target_bytes,
            fits=fits,
            parts=[str(path)],
            warnings=warnings,
            sha256=checksum,
        )
        reports.append(report)
        files.append(path)
        if size > hard_limit:
            problems.append(f"{path.name}: {size} bytes exceeds hard limit {hard_limit}")
        elif not fits:
            problems.append(f"{path.name}: {size} bytes exceeds safe target {target_bytes}")

    return PreflightResult(ok=not problems, files=files, reports=reports, problems=problems)


def _fallback_text_split(source: Path, out_dir: Path, target_bytes: int) -> list[Path]:
    """Small stdlib fallback used when text_split.py has not been added yet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    text = source.read_bytes().decode("utf-8", "replace")
    lines = text.splitlines(keepends=True)
    chunks: list[str] = []
    current = ""
    for line in lines:
        if len((current + line).encode("utf-8")) <= target_bytes:
            current += line
            continue
        if current:
            chunks.append(current)
            current = ""
        while len(line.encode("utf-8")) > target_bytes:
            encoded = line.encode("utf-8")
            cut = encoded[:target_bytes].decode("utf-8", "ignore")
            if not cut:
                raise ValueError("target is too small for one UTF-8 character")
            chunks.append(cut)
            line = line[len(cut):]
        current = line
    if current or not chunks:
        chunks.append(current)

    parts: list[Path] = []
    for index, chunk in enumerate(chunks, 1):
        part = out_dir / f"{source.stem}.part{index:03d}{source.suffix or '.txt'}"
        part.write_text(chunk, encoding="utf-8", newline="")
        parts.append(part)
    return parts


def prepare_for_discord(
    paths: Iterable[Path | str],
    *,
    out_dir: Path | str,
    target_bytes: int = DISCORD_FREE_TARGET,
    split_text: bool = True,
    split_media: bool = True,
) -> PreflightResult:
    """Prepare files, splitting supported oversized content into usable parts."""
    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)
    prepared: list[Path] = []
    problems: list[str] = []
    reports: list[ArtifactReport] = []
    text_suffixes = {
        ".txt", ".md", ".markdown", ".rst", ".log", ".json", ".jsonl",
        ".csv", ".tsv", ".xml", ".html", ".htm", ".yaml", ".yml",
        ".ini", ".cfg", ".conf", ".py", ".js", ".ts", ".css", ".sql", ".srt", ".vtt",
    }
    media_suffixes = {
        ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mp3",
        ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus",
    }

    for raw in paths:
        source = Path(raw).expanduser()
        if not source.is_file():
            problems.append(f"Missing file: {source}")
            continue
        original_size = source.stat().st_size
        candidates = [source]
        suffix = source.suffix.lower()
        if original_size > target_bytes and split_text and (
            suffix in text_suffixes or _looks_like_text(source)
        ):
            try:
                try:
                    from .text_split import split_text_readable

                    split = split_text_readable(
                        source,
                        out_dir=output / f"{source.stem}.text-parts",
                        max_bytes=target_bytes,
                    )
                    candidates = split.parts
                except ImportError:
                    candidates = _fallback_text_split(
                        source, output / f"{source.stem}.text-parts", target_bytes
                    )
            except Exception as exc:
                problems.append(f"Could not split text {source.name}: {type(exc).__name__}: {exc}")
                continue
        elif original_size > target_bytes and split_media and suffix in media_suffixes:
            try:
                from .media_split import split_media_segments

                split = split_media_segments(
                    source,
                    target_bytes=target_bytes,
                    out_dir=output / f"{source.stem}.media-parts",
                )
                candidates = split.parts
            except Exception as exc:
                problems.append(
                    f"Could not create playable media parts for {source.name}: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue

        for candidate in candidates:
            size = candidate.stat().st_size
            if size > target_bytes:
                problems.append(f"{candidate.name}: {size} bytes still exceeds {target_bytes}")
            prepared.append(candidate)
        reports.append(ArtifactReport(
            source=str(source),
            original_bytes=original_size,
            final_bytes=max((p.stat().st_size for p in candidates), default=original_size),
            target_bytes=target_bytes,
            fits=all(p.stat().st_size <= target_bytes for p in candidates),
            parts=[str(p) for p in candidates],
        ))

    result = PreflightResult(ok=not problems, files=prepared, reports=reports, problems=problems)
    result.manifest = write_send_ready_manifest(result, output / "send-ready.json")
    return result


def write_send_ready_manifest(result: PreflightResult, path: Path) -> Path:
    """Write a non-secret report for the user or a subsequent send command."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "wickompress-send-ready",
        "version": 1,
        "ok": result.ok,
        "files": [str(p) for p in result.files],
        "reports": [report.as_dict() for report in result.reports],
        "problems": result.problems,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _looks_like_text(path: Path) -> bool:
    try:
        sample = path.read_bytes()[:8192]
    except OSError:
        return False
    if not sample:
        return True
    if b"\x00" in sample:
        return False
    controls = sum(1 for byte in sample if byte < 32 and byte not in (9, 10, 13))
    return controls / len(sample) < 0.02


__all__ = [
    "ArtifactReport",
    "PreflightResult",
    "DISCORD_FREE_TARGET",
    "DISCORD_FREE_LIMIT",
    "validate_files",
    "prepare_for_discord",
    "write_send_ready_manifest",
]
