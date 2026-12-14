"""Real logging plus opt-in JSON-lines diagnostics.

Unlike :mod:`wickompress.core.history` (one record per *run*), this module is
for developers and power users who want to know *why* something happened:
which strategies ran, which candidate won, why a strategy failed, which
webhook destination was used (always masked), and how long each stage took.

Nothing is logged by default.  Enable with ``--verbose`` / ``--log-file`` on
the CLI or with the ``--diagnostics PATH`` flag to get machine-readable events.
The public :func:`event` helper is safe to call anywhere; it is a no-op unless
diagnostics have been configured.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOG = logging.getLogger("wickompress")

_CONSOLE_CONFIGURED = False
_DIAG_PATH: Path | None = None


class _JsonLineFormatter(logging.Formatter):
    """Format a log record as a single JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("event", "path", "strategy", "method", "elapsed", "bytes"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def diagnostics_path() -> Path:
    """Default location for the JSON-lines diagnostics log."""
    return Path.home() / ".wickompress" / "diagnostics.jsonl"


def configure(
    *,
    verbose: bool = False,
    log_file: str | Path | None = None,
    diagnostics: str | Path | None = None,
) -> None:
    """Configure console/file/JSONL logging.  Safe to call more than once.

    ``diagnostics=True`` (literal boolean) uses :func:`diagnostics_path`.
    """
    global _CONSOLE_CONFIGURED, _DIAG_PATH

    LOG.setLevel(logging.DEBUG if verbose else logging.WARNING)
    LOG.propagate = False

    if not _CONSOLE_CONFIGURED:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        LOG.addHandler(handler)
        _CONSOLE_CONFIGURED = True

    if log_file:
        path = Path(log_file).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not any(isinstance(h, logging.FileHandler) and h.baseFilename == str(path.resolve())
                   for h in LOG.handlers):
            file_handler = logging.FileHandler(path, encoding="utf-8")
            file_handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
            )
            LOG.addHandler(file_handler)

    if diagnostics:
        diag_path = diagnostics_path() if diagnostics is True else Path(diagnostics).expanduser()
        diag_path.parent.mkdir(parents=True, exist_ok=True)
        _DIAG_PATH = diag_path
        if not any(getattr(h, "_wickompress_jsonl", False) for h in LOG.handlers):
            handler = logging.FileHandler(diag_path, encoding="utf-8")
            handler.setFormatter(_JsonLineFormatter())
            handler._wickompress_jsonl = True  # type: ignore[attr-defined]
            LOG.addHandler(handler)


def event(name: str, *, level: int = logging.INFO, **fields: Any) -> None:
    """Emit a structured diagnostic event (no-op unless configured)."""
    if _DIAG_PATH is None and not LOG.isEnabledFor(level):
        return
    LOG.log(level, name, extra={"event": name, **fields})


def debug(message: str, **fields: Any) -> None:
    LOG.debug(message, extra=fields)


def info(message: str, **fields: Any) -> None:
    LOG.info(message, extra=fields)


def warning(message: str, **fields: Any) -> None:
    LOG.warning(message, extra=fields)


def error(message: str, **fields: Any) -> None:
    LOG.error(message, extra=fields)


def reset() -> None:
    """Remove all handlers and restore defaults (mainly for tests)."""
    global _CONSOLE_CONFIGURED, _DIAG_PATH
    for handler in list(LOG.handlers):
        LOG.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover - defensive
            pass
    _CONSOLE_CONFIGURED = False
    _DIAG_PATH = None
    LOG.setLevel(logging.WARNING)


def read_diagnostics(*, limit: int = 50, path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return the most recent diagnostic events (newest last)."""
    diag_path = Path(path).expanduser() if path else diagnostics_path()
    if not diag_path.exists():
        return []
    lines = [line for line in diag_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    records: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


__all__ = [
    "LOG", "configure", "event", "debug", "info", "warning", "error",
    "diagnostics_path", "read_diagnostics", "reset",
]
