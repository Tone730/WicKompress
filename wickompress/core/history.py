"""Append-only run history (JSONL) for auditing and quick lookup."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable

from .models import CompressionResult


def history_path() -> Path:
    return Path.home() / ".wickompress" / "history.jsonl"


def append_run(
    results: Iterable[CompressionResult],
    *,
    target: int,
    mode: str,
    preset: str | None = None,
) -> Path:
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.time()
    with open(path, "a", encoding="utf-8") as handle:
        for result in results:
            record = result.as_dict()
            record.update(
                {
                    "timestamp": stamp,
                    "preset": preset,
                    "target": target,
                    "mode": mode,
                }
            )
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def load_history(
    limit: int = 50,
    *,
    status: str | None = None,
    preset: str | None = None,
    contains: str | None = None,
    since: float | None = None,
) -> list[dict[str, Any]]:
    """Load recent history entries, optionally filtered.

    ``status`` may be ``"ok"``, ``"failed"`` or ``"cancelled"``.
    ``contains`` matches the input filename/path case-insensitively.
    ``since`` is a unix timestamp lower bound.
    """
    path = history_path()
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    needle = contains.lower() if contains else None
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not _matches(entry, status=status, preset=preset, needle=needle, since=since):
                continue
            entries.append(entry)
    return entries[-max(1, limit):]


def _matches(
    entry: dict[str, Any],
    *,
    status: str | None,
    preset: str | None,
    needle: str | None,
    since: float | None,
) -> bool:
    if status:
        ok = bool(entry.get("ok"))
        cancelled = bool(entry.get("cancelled"))
        if status == "ok" and not ok:
            return False
        if status in {"failed", "fail"} and (ok or cancelled):
            return False
        if status == "cancelled" and not cancelled:
            return False
    if preset and str(entry.get("preset") or "") != preset:
        return False
    if since is not None and float(entry.get("timestamp", 0) or 0) < since:
        return False
    if needle:
        hay = str(entry.get("input", "")).lower()
        if needle not in hay:
            return False
    return True


def failed_inputs(limit: int = 100, **filters: Any) -> list[Path]:
    """Return unique existing input paths of failed/cancelled history entries."""
    paths: list[Path] = []
    seen: set[str] = set()
    for entry in load_history(limit=limit, status="failed", **filters):
        raw = entry.get("input")
        if not raw:
            continue
        key = str(raw).lower()
        if key in seen:
            continue
        seen.add(key)
        path = Path(str(raw))
        if path.exists():
            paths.append(path)
    return paths


def clear_history() -> None:
    history_path().unlink(missing_ok=True)


def format_time(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))
