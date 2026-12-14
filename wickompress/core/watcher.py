"""Background folder watcher: compress new files automatically.

A file is only processed once its size and mtime stay unchanged across two
checks, so partially-written downloads are never compressed mid-write.

Uses ``watchdog`` for efficient event-driven watching when installed, otherwise
falls back to portable polling.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .pipeline import compress_one, expand_paths
from .utils import human_size

EventCallback = Callable[[str, Any], None]

OUTPUT_MARKERS = (".wkc", ".wkmanifest.json", ".wkpart.")
MANIFEST_SUFFIX = ".wkmanifest.json"


def _is_output(path: Path, out_dir: Path | None) -> bool:
    name = path.name.lower()
    if name.endswith(OUTPUT_MARKERS) or ".wkpart." in name:
        return True
    if out_dir:
        try:
            return path.resolve().is_relative_to(out_dir.resolve())
        except (OSError, ValueError):
            return False
    return False


def _process_stable_file(
    path: Path,
    *,
    target: int,
    mode: str,
    out_dir: Path | str | None,
    strip_metadata: bool,
    split: bool,
    delete_original: bool,
    emit: Callable[[str, str], None],
) -> tuple[bool, bool]:
    """Compress a stable file. Returns ``(handled, processed_ok)``."""
    try:
        stat = path.stat()
    except OSError:
        return False, False
    emit("working", f"Compressing {path.name} ({human_size(stat.st_size)})")
    try:
        result = compress_one(
            path,
            target=target,
            mode=mode,
            out_dir=out_dir,
            strip_metadata=strip_metadata,
            split=split,
        )
        if result.ok:
            emit(
                "compressed",
                f"{path.name} -> {result.output.name if result.output else '?'} "
                f"({human_size(result.original_size)} -> {human_size(result.final_size)}, "
                f"{'lossless' if result.lossless else 'lossy'})",
            )
            if delete_original:
                try:
                    path.unlink()
                    emit("deleted", f"Removed original: {path.name}")
                except OSError as exc:
                    emit("error", f"Could not remove original: {exc}")
            return True, True
        emit("failed", f"{path.name}: {result.message}")
        return True, False
    except Exception as exc:
        emit("error", f"{path.name}: {type(exc).__name__}: {exc}")
        return True, False


def _watch_poll(
    paths: list[Path],
    *,
    target: int,
    mode: str,
    out_dir: Path | str | None,
    interval: float,
    recursive: bool,
    strip_metadata: bool,
    split: bool,
    delete_original: bool,
    stop_event: Any | None,
    emit: Callable[[str, str], None],
) -> int:
    resolved_out = Path(out_dir) if out_dir else None
    state: dict[str, tuple[int, int]] = {}
    processed = 0
    emit("start", f"Watching {len(paths)} path(s) (polling); interval {interval:g}s")
    while stop_event is None or not stop_event.is_set():
        try:
            files = expand_paths(paths, recursive=recursive)
        except OSError as exc:
            emit("error", f"Scan failed: {exc}")
            files = []

        live = {str(p) for p in files}
        for dead in set(state) - live:
            state.pop(dead, None)

        for path in files:
            if stop_event is not None and stop_event.is_set():
                break
            if _is_output(path, resolved_out):
                continue
            try:
                stat = path.stat()
                signature = (stat.st_size, stat.st_mtime_ns)
            except OSError:
                continue
            key = str(path)
            previous = state.get(key)
            if previous is None:
                state[key] = signature
                emit("seen", f"New file: {path.name}")
                continue
            if previous != signature:
                state[key] = signature
                emit("changing", f"Still writing: {path.name} - waiting")
                continue

            # Stable across a full poll - safe to compress.
            state.pop(key, None)
            handled, ok = _process_stable_file(
                path, target=target, mode=mode, out_dir=out_dir,
                strip_metadata=strip_metadata, split=split,
                delete_original=delete_original, emit=emit,
            )
            if handled and ok:
                processed += 1

        deadline = time.monotonic() + max(0.5, interval)
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                break
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

    emit("stop", "Watch stopped.")
    return processed


def _watch_watchdog(
    paths: list[Path],
    *,
    target: int,
    mode: str,
    out_dir: Path | str | None,
    interval: float,
    recursive: bool,
    strip_metadata: bool,
    split: bool,
    delete_original: bool,
    stop_event: Any | None,
    emit: Callable[[str, str], None],
) -> int:
    try:
        from watchdog.events import FileSystemEventHandler  # type: ignore
        from watchdog.observers import Observer  # type: ignore
    except Exception:
        return _watch_poll(
            paths, target=target, mode=mode, out_dir=out_dir, interval=interval,
            recursive=recursive, strip_metadata=strip_metadata, split=split,
            delete_original=delete_original, stop_event=stop_event, emit=emit,
        )

    resolved_out = Path(out_dir) if out_dir else None
    pending: dict[str, tuple[int, int] | None] = {}
    processed = 0

    class Handler(FileSystemEventHandler):  # type: ignore[misc]
        def _mark(self, src: str) -> None:
            path = Path(src)
            if _is_output(path, resolved_out):
                return
            key = str(path)
            if key not in pending:
                emit("seen", f"New file: {path.name}")
            pending[key] = None  # force re-check

        def on_created(self, event):  # type: ignore[override]
            if not event.is_directory:
                self._mark(event.src_path)

        def on_modified(self, event):  # type: ignore[override]
            if not event.is_directory:
                self._mark(event.src_path)

        def on_moved(self, event):  # type: ignore[override]
            if not event.is_directory:
                self._mark(getattr(event, "dest_path", event.src_path))

    observer = Observer()
    handler = Handler()
    watched = 0
    for root in paths:
        try:
            if root.is_dir():
                observer.schedule(handler, str(root), recursive=recursive)
                watched += 1
            elif root.is_file():
                pending[str(root)] = None
        except Exception:
            continue
    if watched:
        observer.start()
    emit("start", f"Watching {len(paths)} path(s) (watchdog); interval {interval:g}s")

    try:
        # Prime with existing files.
        try:
            for path in expand_paths(paths, recursive=recursive):
                if not _is_output(path, resolved_out):
                    pending.setdefault(str(path), None)
        except Exception:
            pass

        while stop_event is None or not stop_event.is_set():
            keys = list(pending.keys())
            for key in keys:
                if stop_event is not None and stop_event.is_set():
                    break
                path = Path(key)
                if _is_output(path, resolved_out) or not path.is_file():
                    pending.pop(key, None)
                    continue
                try:
                    st = path.stat()
                    sig = (st.st_size, st.st_mtime_ns)
                except OSError:
                    pending.pop(key, None)
                    continue
                prev = pending.get(key)
                if prev is None:
                    pending[key] = sig
                    continue
                if prev != sig:
                    pending[key] = sig
                    emit("changing", f"Still writing: {path.name} - waiting")
                    continue
                pending.pop(key, None)
                handled, ok = _process_stable_file(
                    path, target=target, mode=mode, out_dir=out_dir,
                    strip_metadata=strip_metadata, split=split,
                    delete_original=delete_original, emit=emit,
                )
                if handled and ok:
                    processed += 1

            deadline = time.monotonic() + max(0.5, interval)
            while time.monotonic() < deadline:
                if stop_event is not None and stop_event.is_set():
                    break
                time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
    finally:
        if watched:
            try:
                observer.stop()
                observer.join(timeout=2)
            except Exception:
                pass
    emit("stop", "Watch stopped.")
    return processed


def watch(
    paths: Iterable[Path | str],
    *,
    target: int,
    mode: str = "auto",
    out_dir: Path | str | None = None,
    interval: float = 5.0,
    recursive: bool = True,
    strip_metadata: bool = False,
    split: bool = False,
    delete_original: bool = False,
    stop_event: Any | None = None,
    on_event: EventCallback | None = None,
) -> int:
    """Watch folders until ``stop_event`` is set.  Returns files processed."""
    raw_emit = on_event or (lambda event, payload: None)
    materialized = [Path(p) for p in paths]
    resolved_out = Path(out_dir) if out_dir else None

    def emit(event: str, text: str) -> None:
        raw_emit(event, text)

    # Prefer watchdog when installed for lower-latency/lower-overhead watching.
    try:
        import watchdog  # type: ignore  # noqa: F401
        has_watchdog = True
    except Exception:
        has_watchdog = False

    if has_watchdog:
        return _watch_watchdog(
            materialized, target=target, mode=mode, out_dir=out_dir,
            interval=interval, recursive=recursive, strip_metadata=strip_metadata,
            split=split, delete_original=delete_original, stop_event=stop_event,
            emit=emit,
        )
    return _watch_poll(
        materialized, target=target, mode=mode, out_dir=out_dir,
        interval=interval, recursive=recursive, strip_metadata=strip_metadata,
        split=split, delete_original=delete_original, stop_event=stop_event,
        emit=emit,
    )
