"""The compression pipeline: detect, generate candidates, select, verify.

Batch runs can be parallel (``jobs``), cancellable (``stop_event``), resumable
(``skip_existing``) and dry-run (``dry_run``).  Progress reporting supports both
the classic ``progress(index, total, file)`` callback and a richer
``progress_detail(info)`` callback carrying ETA and throughput.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable

from . import diagnostics
from .backends import capabilities
from .detector import detect, describe
from .models import Candidate, CompressionResult, FileContext
from .naming import NamingContext, render_template, resolve_output_path
from .performance import analysis_cache, codec_hints
from .report import summary
from .splitter import split_file
from .strategies import strategies_for
from .utils import human_size, percent, unique_path


def analyze(path: Path | str) -> dict:
    """Inspect a file and report which strategies would be applied."""
    ctx = detect(path)
    return {
        "file": str(ctx.path),
        "description": describe(ctx),
        "category": ctx.category,
        "extension": ctx.extension,
        "size": ctx.size,
        "detected_by": ctx.detected_by,
        "strategies": [s.name for s in strategies_for(ctx)],
        "backends": capabilities(),
    }


def select_best(candidates: list[Candidate], target: int, mode: str) -> Candidate | None:
    """Choose the best fitting candidate according to the quality policy."""
    limit = target if target > 0 else float("inf")
    fitting = [c for c in candidates if 0 < c.size <= limit]
    if not fitting:
        return None
    if mode == "aggressive":
        return min(fitting, key=lambda c: c.size)
    lossless = [c for c in fitting if c.lossless]
    if lossless:
        return min(lossless, key=lambda c: c.size)
    if mode == "lossless":
        return None
    return max(fitting, key=lambda c: (c.quality if c.quality is not None else -1, -c.size))


def expand_paths(paths: Iterable[Path | str], *, recursive: bool = False) -> list[Path]:
    """Expand directories into files, optionally walking subdirectories."""
    expanded: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_file():
            expanded.append(path)
        elif path.is_dir():
            iterator = path.rglob("*") if recursive else path.glob("*")
            expanded.extend(p for p in iterator if p.is_file())
        else:
            expanded.append(path)  # let detect() raise a clear error
    return sorted(set(expanded), key=lambda p: str(p).lower())


def _wait_if_paused(
    stop_event: threading.Event | None,
    pause_event: threading.Event | None,
) -> bool:
    """Block while paused. Return True if cancelled while waiting."""
    while pause_event is not None and pause_event.is_set():
        if stop_event is not None and stop_event.is_set():
            return True
        time.sleep(0.1)
    return stop_event is not None and stop_event.is_set()


def compress_one(
    path: Path | str,
    *,
    target: int,
    mode: str = "auto",
    out_dir: Path | str | None = None,
    strip_metadata: bool = False,
    split: bool = False,
    template: str | None = None,
    conflict: str = "unique",
    preset: str = "",
    index: int = 1,
    dry_run: bool = False,
    stop_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    force_container: bool = False,
) -> CompressionResult:
    """Compress a single file and return a detailed result.

    ``target`` is in bytes; ``0`` means "no size target" (lossless repack only).
    ``template`` and ``conflict`` control the destination filename.  With
    ``dry_run`` no output is written and the result describes the plan.
    """
    started = time.perf_counter()
    cache = analysis_cache()
    ctx = cache.get(path)
    if ctx is None:
        ctx = detect(path)
        cache.put(ctx)
    detect_seconds = time.perf_counter() - started
    result = CompressionResult(
        input=ctx.path,
        original_size=ctx.size,
        target=target,
        mode=mode,
        ok=False,
        message="",
        dry_run=dry_run,
        timings={"detect": round(detect_seconds, 4)},
    )
    limit = target if target > 0 else float("inf")

    def finish() -> CompressionResult:
        result.elapsed = time.perf_counter() - started
        diagnostics.event(
            "file_done", level=logging.DEBUG,
            path=str(ctx.path), method=result.method,
            elapsed=round(result.elapsed, 3), bytes=result.final_size,
        )
        return result

    if _wait_if_paused(stop_event, pause_event):
        result.cancelled = True
        result.message = "Cancelled before starting."
        return finish()

    # Nothing to do if the file already fits.
    if target > 0 and ctx.size <= limit:
        result.ok = True
        result.output = ctx.path
        result.final_size = ctx.size
        result.method = "Already within target"
        result.message = (
            f"[plan] Already {human_size(ctx.size)} - under the {human_size(target)} target."
            if dry_run else
            f"Already {human_size(ctx.size)} - under the {human_size(target)} target."
        )
        return finish()

    destination_dir = Path(out_dir) if out_dir else ctx.path.parent
    if not dry_run:
        destination_dir.mkdir(parents=True, exist_ok=True)
    original_candidate = Candidate(
        path=ctx.path,
        size=ctx.size,
        lossless=True,
        method="Original",
        note="Untouched original.",
    )

    with tempfile.TemporaryDirectory(prefix="wickompress_") as tmp:
        workdir = Path(tmp)
        generated: list[Candidate] = []
        strategies = strategies_for(ctx)
        diagnostics.event("strategies", level=logging.DEBUG,
                          path=str(ctx.path), strategy=", ".join(s.name for s in strategies))
        for strategy in strategies:
            if _wait_if_paused(stop_event, pause_event):
                result.cancelled = True
                result.message = "Cancelled during processing."
                return finish()
            strategy_started = time.perf_counter()
            try:
                produced = strategy.run(
                    ctx, target=target, mode=mode, workdir=workdir,
                    strip_metadata=strip_metadata,
                )
                generated.extend(produced)
                spent = time.perf_counter() - strategy_started
                result.timings[f"strategy:{strategy.name}"] = (
                    result.timings.get(f"strategy:{strategy.name}", 0.0) + spent
                )
                diagnostics.event(
                    "strategy", level=logging.DEBUG,
                    path=str(ctx.path), strategy=strategy.name,
                    elapsed=round(spent, 3),
                    bytes=len(produced),
                )
            except Exception as exc:  # a broken strategy must not abort the batch
                message = f"{strategy.name}: {type(exc).__name__}: {exc}"
                result.errors.append(message)
                diagnostics.error(message, event="strategy_error", path=str(ctx.path),
                                  strategy=strategy.name)

        candidates = [original_candidate, *generated]
        result.candidates = [c for c in candidates if c is not original_candidate]
        select_started = time.perf_counter()
        best = select_best(candidates, target, mode)
        result.timings["select"] = round(time.perf_counter() - select_started, 4)
        if best is not None:
            if best.codec:
                codec_hints().record(ctx, best.codec)
            diagnostics.event("candidate_selected", level=logging.DEBUG,
                              path=str(ctx.path), method=best.method, bytes=best.size)

        if best is None:
            if force_container and not dry_run and candidates:
                try:
                    from .container import pack_file as _pack_file

                    source = min(candidates, key=lambda c: c.size).path
                    packed, codec = _pack_file(source, out_path=workdir / (ctx.path.name + ".wkc"))
                    best = Candidate(
                        path=packed,
                        size=packed.stat().st_size,
                        lossless=True,
                        method="Lossless container",
                        note=f"Bit-exact container ({codec}).",
                        codec=codec,
                    )
                except Exception as exc:
                    result.errors.append(f"container: {exc}")
            if best is None and force_container and dry_run and candidates:
                source = min(candidates, key=lambda c: c.size).path
                result.ok = True
                result.output = None
                result.final_size = source.stat().st_size
                result.method = "Lossless container (plan)"
                result.lossless = True
                result.message = (
                    f"[plan] Would pack {human_size(source.stat().st_size)} into a .wkc container."
                )
                return finish()
            if best is None and split and candidates:
                # Split the smallest thing we have so every part fits Discord.
                source = min(candidates, key=lambda c: c.size).path
                if dry_run:
                    chunk = target or parse_fallback_chunk()
                    parts = max(1, -(-source.stat().st_size // max(1, chunk)))
                    result.ok = True
                    result.method = "Chunk split (plan)"
                    result.message = (
                        f"[plan] Would split {human_size(source.stat().st_size)} into "
                        f"{parts} parts under {human_size(target)}."
                    )
                    return finish()
                try:
                    split_result = split_file(source, chunk_size=target or "19MB",
                                              out_dir=destination_dir)
                    if template:
                        renamed: list[Path] = []
                        for number, part in enumerate(split_result.parts, 1):
                            destination = resolve_output_path(
                                template,
                                destination_dir,
                                NamingContext(
                                    path=ctx.path, target=target, mode=mode,
                                    preset=preset, index=index, category=ctx.category,
                                    part=number, parts=len(split_result.parts),
                                ),
                                policy="unique",
                            )
                            if destination and destination != part:
                                shutil.move(str(part), str(destination))
                            renamed.append(destination or part)
                        split_result.parts = renamed
                    result.ok = True
                    result.output = split_result.parts[0]
                    result.extra_outputs = split_result.parts[1:] + [split_result.manifest]
                    result.final_size = max(p.stat().st_size for p in split_result.parts)
                    result.lossless = True
                    result.method = "Chunk split"
                    result.message = (
                        f"No single-file candidate fit {human_size(target)}; split into "
                        f"{len(split_result.parts)} parts. Rejoin with `wickompress join`."
                    )
                except Exception as exc:
                    result.errors.append(f"split: {exc}")
                    result.message = f"Could not split: {exc}"
            elif best is None:
                best_try = min(candidates, key=lambda c: c.size)
                reason = ("No lossless candidate fits the target." if mode == "lossless"
                          else "No candidate reached the target size.")
                result.message = (
                    f"{reason} Smallest attempt: {human_size(best_try.size)} "
                    f"({best_try.method}). Try a larger target or a different mode."
                )
            if best is None:
                return finish()

        # ---- materialise the winning output --------------------------------
        write_started = time.perf_counter()

        # If requested, always emit a .wkc container for guaranteed "compress anything" output.
        if force_container and not dry_run:
            try:
                if best.path != ctx.path and best.path.suffix.lower() == ".wkc":
                    pass  # already a container
                else:
                    from .container import pack_file as _pack_file

                    source_for_pack = best.path if best.path != ctx.path else ctx.path
                    packed_path = workdir / (ctx.path.name + ".wkc")
                    packed, codec = _pack_file(source_for_pack, out_path=packed_path)
                    best = Candidate(
                        path=packed,
                        size=packed.stat().st_size,
                        lossless=True,
                        method="Lossless container",
                        note=f"Packed as .wkc ({codec}).",
                        codec=codec,
                    )
            except Exception as exc:
                result.errors.append(f"container: {exc}")

        if dry_run:
            plan_note = " (force .wkc)" if force_container else ""
            result.ok = True
            result.output = None
            result.final_size = best.size
            result.method = best.method + plan_note if force_container and not best.method.endswith("(force .wkc)") else best.method
            result.lossless = best.lossless
            result.message = (
                f"[plan] Would write {human_size(ctx.size)} -> {human_size(best.size)} "
                f"via {result.method}."
            )
            return finish()

        if template:
            preview = CompressionResult(
                input=ctx.path,
                original_size=ctx.size,
                target=target,
                mode=mode,
                ok=True,
                output=best.path,
                final_size=best.size,
                method=best.method,
                lossless=best.lossless,
            )
            destination = resolve_output_path(
                template,
                destination_dir,
                NamingContext(
                    path=ctx.path, target=target, mode=mode, preset=preset,
                    index=index, category=ctx.category, result=preview,
                ),
                policy=conflict,
            )
            if destination is None:
                result.message = "Output already exists; skipped by the conflict policy."
                return finish()
        elif best.path == ctx.path:
            # The original itself was selected (only possible with target == 0
            # or when no other candidate was smaller).
            destination = ctx.path
        else:
            destination = unique_path(destination_dir / best.path.name)
        if destination != best.path:
            shutil.copy2(best.path, destination)
        result.timings["write"] = round(time.perf_counter() - write_started, 4)

        result.ok = True
        result.output = destination
        result.final_size = destination.stat().st_size
        result.method = best.method
        result.lossless = best.lossless
        result.message = (
            f"{best.note} {human_size(ctx.size)} -> {human_size(result.final_size)}"
            f" ({percent(result.final_size, ctx.size)}% smaller)"
        ).strip()
        return finish()


def parse_fallback_chunk() -> int:
    """Chunk size used by dry-run split plans when no target is set."""
    from .utils import parse_size

    return parse_size("19MB")


def _existing_output(file: Path, *, out_dir: Path | str | None, template: str | None,
                     target: int, mode: str, preset: str) -> bool:
    """Cheap check used by ``skip_existing`` to decide if a file was done."""
    dest_dir = Path(out_dir) if out_dir else file.parent
    if template and "{result" not in template:
        context = NamingContext(path=file, target=target, mode=mode,
                                preset=preset, category="")
        try:
            return (dest_dir / render_template(template, context)).exists()
        except (KeyError, ValueError):  # pragma: no cover - unusual templates
            return False
    # No template: look for the concrete filenames our strategies produce.
    stem, suffix = file.stem, file.suffix
    candidates = (
        f"{stem}.wkc",
        f"{stem}.min{suffix}",
        f"{stem}-opt{suffix}",
        f"{stem}-repack{suffix}",
        f"{stem}-gz9{suffix}",
        f"{stem}-xz{suffix}",
    )
    return any((dest_dir / name).exists() for name in candidates)


def compress_batch(
    paths: Iterable[Path | str],
    *,
    target: int,
    mode: str = "auto",
    out_dir: Path | str | None = None,
    strip_metadata: bool = False,
    split: bool = False,
    recursive: bool = False,
    template: str | None = None,
    conflict: str = "unique",
    preset: str = "",
    progress: Callable[[int, int, Path], None] | None = None,
    progress_detail: Callable[[dict[str, Any]], None] | None = None,
    jobs: int = 1,
    stop_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    skip_existing: bool = False,
    dry_run: bool = False,
    force_container: bool = False,
) -> list[CompressionResult]:
    """Compress many files (directories are expanded).

    Parameters
    ----------
    jobs:
        Number of parallel worker threads.  One keeps output deterministic and
        uses minimal memory; higher values speed up I/O-bound batches.
    stop_event:
        When set, remaining files are reported as cancelled rather than run.
    skip_existing:
        Skip files whose output already exists (resume an interrupted batch).
    progress / progress_detail:
        Optional callbacks.  ``progress`` gets ``(index, total, file)``;
        ``progress_detail`` gets a dict with ``index``, ``total``, ``elapsed``,
        ``eta_seconds``, ``throughput_bps`` and result counts.
    """
    files = expand_paths(paths, recursive=recursive)
    total = len(files)
    results: list[CompressionResult | None] = [None] * total
    jobs = max(1, int(jobs))

    diagnostics.event("batch_start", files=total, jobs=jobs, target=target, mode=mode)
    diagnostics.debug(f"batch start: {total} file(s), jobs={jobs}, target={target}")

    def cancelled(index: int, file: Path, reason: str) -> CompressionResult:
        return CompressionResult(
            input=file,
            original_size=file.stat().st_size if file.exists() else 0,
            target=target, mode=mode, ok=False,
            method="cancelled", message=reason,
            cancelled=True, dry_run=dry_run,
        )

    def run_one(index: int, file: Path) -> CompressionResult:
        if _wait_if_paused(stop_event, pause_event):
            return cancelled(index, file, "Cancelled by user.")
        if skip_existing and _existing_output(
            file, out_dir=out_dir, template=template, target=target, mode=mode, preset=preset
        ):
            result = CompressionResult(
                input=file,
                original_size=file.stat().st_size if file.exists() else 0,
                target=target, mode=mode, ok=True,
                method="Skipped (exists)",
                message="Output already exists; skipped (resume mode).",
                dry_run=dry_run,
            )
            result.final_size = result.original_size
            return result
        try:
            return compress_one(
                file,
                target=target, mode=mode, out_dir=out_dir,
                strip_metadata=strip_metadata, split=split,
                template=template, conflict=conflict, preset=preset, index=index + 1,
                dry_run=dry_run, stop_event=stop_event, pause_event=pause_event,
                force_container=force_container,
            )
        except Exception as exc:  # keep the batch alive
            return CompressionResult(
                input=file,
                original_size=file.stat().st_size if file.exists() else 0,
                target=target, mode=mode, ok=False,
                message=f"{type(exc).__name__}: {exc}",
                dry_run=dry_run,
            )

    completed = 0
    elapsed_total = 0.0
    bytes_total = 0
    ok_count = 0
    batch_started = time.perf_counter()

    def record(index: int, file: Path, result: CompressionResult) -> None:
        nonlocal completed, elapsed_total, bytes_total, ok_count
        results[index] = result
        completed += 1
        elapsed_total += result.elapsed
        bytes_total += result.original_size
        ok_count += 1 if result.ok else 0
        if progress:
            progress(completed, total, file)
        if progress_detail:
            avg = elapsed_total / completed
            wall = max(0.001, time.perf_counter() - batch_started)
            progress_detail({
                "index": completed,
                "total": total,
                "file": str(file),
                "name": file.name,
                "elapsed": round(result.elapsed, 3),
                "wall": round(wall, 3),
                "eta_seconds": round(max(0.0, avg * (total - completed)), 1),
                "throughput_bps": int(bytes_total / wall),
                "ok": ok_count,
                "failed": completed - ok_count,
            })

    if jobs == 1:
        for index, file in enumerate(files):
            if _wait_if_paused(stop_event, pause_event):
                record(index, file, cancelled(index, file, "Cancelled by user."))
                continue
            record(index, file, run_one(index, file))
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {pool.submit(run_one, index, file): (index, file)
                       for index, file in enumerate(files)}
            for future in as_completed(futures):
                index, file = futures[future]
                try:
                    record(index, file, future.result())
                except Exception as exc:  # pragma: no cover - defensive
                    record(index, file, CompressionResult(
                        input=file, original_size=file.stat().st_size if file.exists() else 0,
                        target=target, mode=mode, ok=False,
                        message=f"{type(exc).__name__}: {exc}", dry_run=dry_run,
                    ))

    final = [r for r in results if r is not None]
    totals = summary(final)
    diagnostics.event(
        "batch_done", files=totals["files"], bytes=totals["saved_bytes"],
        elapsed=round(time.perf_counter() - batch_started, 3),
    )
    return final


__all__ = [
    "analyze",
    "compress_one",
    "compress_batch",
    "expand_paths",
    "select_best",
    "summary",
]
