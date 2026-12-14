"""Aggregations over the append-only run history."""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from .utils import human_size


@dataclass
class DayPoint:
    day: str
    label: str
    files: int
    saved: int


@dataclass
class StatBucket:
    label: str
    files: int
    saved: int


@dataclass
class Stats:
    files: int = 0
    succeeded: int = 0
    failed: int = 0
    lossless: int = 0
    lossy: int = 0
    original_bytes: int = 0
    final_bytes: int = 0
    saved_bytes: int = 0
    saved_percent: float = 0.0
    avg_elapsed: float = 0.0
    by_category: list[StatBucket] = field(default_factory=list)
    by_method: list[StatBucket] = field(default_factory=list)
    by_extension: list[StatBucket] = field(default_factory=list)
    by_day: list[DayPoint] = field(default_factory=list)
    best: dict[str, Any] | None = None
    worst: dict[str, Any] | None = None
    streak: int = 0
    days_active: int = 0

    @property
    def success_rate(self) -> float:
        return round(self.succeeded / self.files * 100, 1) if self.files else 0.0


def _buckets(counter: Counter[str], saved: dict[str, int], limit: int = 6) -> list[StatBucket]:
    return [
        StatBucket(label=str(label), files=count, saved=int(saved.get(label, 0)))
        for label, count in counter.most_common(limit)
    ]


def compute_stats(entries: Iterable[dict[str, Any]], *, days: int = 14) -> Stats:
    stats = Stats()
    category_counts: Counter[str] = Counter()
    method_counts: Counter[str] = Counter()
    extension_counts: Counter[str] = Counter()
    category_saved: dict[str, int] = defaultdict(int)
    method_saved: dict[str, int] = defaultdict(int)
    extension_saved: dict[str, int] = defaultdict(int)
    day_counts: Counter[str] = Counter()
    day_saved: dict[str, int] = defaultdict(int)
    elapsed_total = 0.0
    elapsed_count = 0
    active_days: set[str] = set()

    for entry in entries:
        stats.files += 1
        ok = bool(entry.get("ok"))
        if ok:
            stats.succeeded += 1
            if entry.get("lossless"):
                stats.lossless += 1
            else:
                stats.lossy += 1
        else:
            stats.failed += 1
        original = int(entry.get("original_size") or 0)
        final = int(entry.get("final_size") or 0) if ok else original
        saved = max(0, original - final)
        stats.original_bytes += original
        stats.final_bytes += final
        stats.saved_bytes += saved
        elapsed = float(entry.get("elapsed") or 0)
        if elapsed:
            elapsed_total += elapsed
            elapsed_count += 1

        name = str(entry.get("input", ""))
        extension = Path(name).suffix.lstrip(".").lower() or "(none)"
        category = str(entry.get("category") or _guess_category(extension))
        method = str(entry.get("method") or "none")
        extension_counts[extension] += 1
        category_counts[category] += 1
        method_counts[method] += 1
        extension_saved[extension] += saved
        category_saved[category] += saved
        method_saved[method] += saved

        stamp = float(entry.get("timestamp") or 0)
        if stamp:
            day = time.strftime("%Y-%m-%d", time.localtime(stamp))
            day_counts[day] += 1
            day_saved[day] += saved
            active_days.add(day)
            candidate = {
                "timestamp": stamp,
                "input": name,
                "saved": saved,
                "saved_percent": round(saved / original * 100, 1) if original else 0.0,
                "method": method,
            }
            if ok and (stats.best is None or candidate["saved"] > stats.best["saved"]):
                stats.best = candidate
            if ok and (stats.worst is None or candidate["saved"] < stats.worst["saved"]):
                stats.worst = candidate

    stats.saved_percent = round(stats.saved_bytes / stats.original_bytes * 100, 1) if stats.original_bytes else 0.0
    stats.avg_elapsed = round(elapsed_total / elapsed_count, 3) if elapsed_count else 0.0
    stats.by_category = _buckets(category_counts, category_saved)
    stats.by_method = _buckets(method_counts, method_saved)
    stats.by_extension = _buckets(extension_counts, extension_saved)
    stats.days_active = len(active_days)

    today = date.today()
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        key = day.isoformat()
        stats.by_day.append(
            DayPoint(
                day=key,
                label=day.strftime("%a") if days <= 7 else day.strftime("%m/%d"),
                files=day_counts.get(key, 0),
                saved=day_saved.get(key, 0),
            )
        )

    streak = 0
    cursor = today
    if today.isoformat() not in active_days:
        cursor = today - timedelta(days=1)
    while cursor.isoformat() in active_days:
        streak += 1
        cursor -= timedelta(days=1)
    stats.streak = streak
    return stats


def _guess_category(extension: str) -> str:
    images = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "avif"}
    videos = {"mp4", "mkv", "mov", "webm", "avi", "m4v", "flv"}
    audio = {"mp3", "wav", "flac", "aac", "m4a", "ogg", "opus"}
    documents = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx"}
    archives = {"zip", "7z", "rar", "tar", "gz", "bz2", "xz"}
    if extension in images:
        return "image"
    if extension in videos:
        return "video"
    if extension in audio:
        return "audio"
    if extension in documents:
        return "document"
    if extension in archives:
        return "archive"
    return "text"


def _bar(value: int, maximum: int, width: int = 22) -> str:
    filled = int(round(value / maximum * width)) if maximum else 0
    return "#" * filled + "." * (width - filled)


def render_text(stats: Stats) -> str:
    lines = [
        "WicKompress statistics",
        "=" * 58,
        f"Files processed : {stats.files}  ({stats.succeeded} ok, {stats.failed} failed)",
        f"Success rate    : {stats.success_rate}%",
        f"Lossless        : {stats.lossless}   Lossy: {stats.lossy}",
        f"Total saved     : {human_size(stats.saved_bytes)} ({stats.saved_percent}%)",
        f"Average time    : {stats.avg_elapsed}s per file",
        f"Active days     : {stats.days_active}   Current streak: {stats.streak}",
        "",
        "By method:",
    ]
    maximum = max((bucket.saved for bucket in stats.by_method), default=0)
    for bucket in stats.by_method:
        lines.append(
            f"  {bucket.label[:26]:<26} {_bar(bucket.saved, maximum)} "
            f"{human_size(bucket.saved):>10}  ({bucket.files})"
        )
    lines.append("")
    lines.append(f"Last {len(stats.by_day)} days (files):")
    for point in stats.by_day:
        lines.append(f"  {point.label:>6} {_bar(point.files, max((p.files for p in stats.by_day), default=0), 18)} {point.files}")
    if stats.best:
        lines.append("")
        lines.append(f"Best win: {Path(stats.best['input']).name} saved {human_size(stats.best['saved'])}")
    return "\n".join(lines)


__all__ = ["Stats", "StatBucket", "DayPoint", "compute_stats", "render_text"]
