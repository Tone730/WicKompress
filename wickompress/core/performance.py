"""Small, opt-in performance helpers for large batches.

Two independent ideas live here:

* :class:`AnalysisCache` remembers file detection results for unchanged files,
  so a resumed batch does not re-read magic bytes and re-run every detector.
* :class:`CodecHints` learns which codec tended to win for a given file type.
  With ``early_exit_ratio`` a hinted codec can be accepted without trying all
  five candidates — still completely lossless, just slightly less exhaustive.

Both caches are best-effort: a corrupt or unwritable cache file simply disables
the optimisation, it never fails a compression run.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .models import FileContext

CACHE_VERSION = 1
MAX_ENTRIES = 5000


def _cache_dir() -> Path:
    override = os.environ.get("WICKOMPRESS_CACHE")
    return Path(override).expanduser() if override else Path.home() / ".wickompress" / "cache"


def _signature(path: Path, stat: os.stat_result) -> str:
    return f"{stat.st_size}:{stat.st_mtime_ns}"


class AnalysisCache:
    """In-memory + on-disk cache of :func:`detector.detect` results."""

    def __init__(self, *, path: Path | None = None, enabled: bool = True,
                 max_entries: int = MAX_ENTRIES) -> None:
        self.path = path or (_cache_dir() / "analysis.json")
        self.enabled = enabled
        self.max_entries = max_entries
        self._memory: dict[str, dict[str, Any]] = {}
        self._hits = 0
        self._misses = 0
        self._loaded = False

    def _load(self) -> None:
        if self._loaded or not self.enabled:
            return
        self._loaded = True
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") == CACHE_VERSION and isinstance(data.get("entries"), dict):
                self._memory.update(data["entries"])
        except (OSError, ValueError, TypeError):
            self._memory = {}

    def get(self, path: Path | str) -> FileContext | None:
        if not self.enabled:
            return None
        file = Path(path)
        try:
            stat = file.stat()
        except OSError:
            return None
        self._load()
        entry = self._memory.get(str(file.resolve()))
        if not entry or entry.get("signature") != _signature(file, stat):
            self._misses += 1
            return None
        self._hits += 1
        return FileContext(
            path=file,
            size=int(entry["size"]),
            category=str(entry["category"]),
            extension=str(entry["extension"]),
            detected_by=str(entry.get("detected_by", "cache")),
            sha256=entry.get("sha256"),
        )

    def put(self, ctx: FileContext) -> None:
        if not self.enabled:
            return
        try:
            stat = ctx.path.stat()
        except OSError:
            return
        self._load()
        self._memory[str(ctx.path.resolve())] = {
            "signature": _signature(ctx.path, stat),
            "size": ctx.size,
            "category": ctx.category,
            "extension": ctx.extension,
            "detected_by": ctx.detected_by,
            "sha256": ctx.sha256,
            "ts": int(time.time()),
        }
        if len(self._memory) > self.max_entries:
            oldest = sorted(self._memory, key=lambda k: self._memory[k].get("ts", 0))
            for key in oldest[: len(self._memory) - self.max_entries]:
                self._memory.pop(key, None)
        self.flush()

    def flush(self) -> None:
        if not self.enabled:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"version": CACHE_VERSION, "entries": self._memory},
                           ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError:
            pass  # caching is an optimisation, never a failure

    def stats(self) -> dict[str, int]:
        return {"entries": len(self._memory), "hits": self._hits, "misses": self._misses}

    def clear(self) -> None:
        self._memory.clear()
        self._hits = self._misses = 0
        self._loaded = True
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


_ANALYSIS_CACHE = AnalysisCache()


def analysis_cache() -> AnalysisCache:
    """Return the process-wide analysis cache."""
    return _ANALYSIS_CACHE


class CodecHints:
    """Learned codec preference per file category/extension."""

    def __init__(self, *, path: Path | None = None, enabled: bool = True) -> None:
        self.path = path or (_cache_dir() / "codec-hints.json")
        self.enabled = enabled
        self._data: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded or not self.enabled:
            return
        self._loaded = True
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") == CACHE_VERSION and isinstance(data.get("hints"), dict):
                self._data.update(data["hints"])
        except (OSError, ValueError, TypeError):
            self._data = {}

    @staticmethod
    def key_for(ctx: FileContext) -> str:
        return ctx.extension or ctx.category or "binary"

    def get(self, ctx: FileContext) -> str | None:
        if not self.enabled:
            return None
        self._load()
        entry = self._data.get(self.key_for(ctx))
        if not entry or not isinstance(entry.get("wins"), dict):
            return None
        wins = entry["wins"]
        total = sum(wins.values()) if isinstance(wins, dict) else 0
        if total < 3:
            return None  # not enough evidence yet
        codec, count = max(wins.items(), key=lambda kv: kv[1])
        return codec if count / total >= 0.7 else None

    def record(self, ctx: FileContext, codec: str) -> None:
        if not self.enabled or not codec:
            return
        self._load()
        key = self.key_for(ctx)
        entry = self._data.setdefault(key, {"wins": {}})
        wins = entry.setdefault("wins", {})
        wins[codec] = int(wins.get(codec, 0)) + 1
        entry["updated"] = int(time.time())
        self.flush()

    def flush(self) -> None:
        if not self.enabled:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"version": CACHE_VERSION, "hints": self._data},
                           ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError:
            pass

    def stats(self) -> dict[str, int]:
        return {"keys": len(self._data)}

    def clear(self) -> None:
        self._data.clear()
        self._loaded = True
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


_CODEC_HINTS = CodecHints()


def codec_hints() -> CodecHints:
    """Return the process-wide codec hint cache."""
    return _CODEC_HINTS


__all__ = [
    "AnalysisCache", "CodecHints", "analysis_cache", "codec_hints", "CACHE_VERSION",
]
