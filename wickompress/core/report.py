"""Human-readable and JSON reporting of compression runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Any

from .models import CompressionResult
from .utils import human_size, percent


def summary(results: Iterable[CompressionResult]) -> dict[str, Any]:
    results = list(results)
    original = sum(r.original_size for r in results)
    final = sum(r.final_size for r in results if r.ok)
    return {
        "files": len(results),
        "succeeded": sum(1 for r in results if r.ok),
        "failed": sum(1 for r in results if not r.ok),
        "lossless": sum(1 for r in results if r.ok and r.lossless),
        "original_bytes": original,
        "final_bytes": final,
        "saved_bytes": max(0, original - final),
        "saved_percent": percent(final, original),
    }


def render_table(results: Iterable[CompressionResult]) -> str:
    rows: list[list[str]] = []
    for result in results:
        status = "OK" if result.ok else "FAIL"
        lossless = "yes" if result.lossless else "no"
        saved = f"{percent(result.final_size, result.original_size)}%" if result.ok else "-"
        rows.append(
            [
                status,
                result.input.name[:34],
                human_size(result.original_size),
                human_size(result.final_size) if result.ok else "-",
                saved,
                lossless,
                result.method[:24],
            ]
        )
    headers = ["STATUS", "FILE", "ORIGINAL", "FINAL", "SAVED", "LOSSLESS", "METHOD"]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    out = [line(headers), "  ".join("-" * w for w in widths)]
    out.extend(line(row) for row in rows)
    return "\n".join(out)


def render_details(result: CompressionResult) -> str:
    lines = [
        f"Input    : {result.input}",
        f"Original : {human_size(result.original_size)}",
        f"Target   : {human_size(result.target) if result.target else 'none'}",
        f"Mode     : {result.mode}",
        f"Result   : {'OK' if result.ok else 'FAILED'} - {result.message}",
    ]
    if result.output:
        lines.append(f"Output   : {result.output}")
    for extra in result.extra_outputs:
        lines.append(f"         : {extra}")
    if result.candidates:
        lines.append("Candidates tried:")
        for candidate in sorted(result.candidates, key=lambda c: c.size):
            flag = "lossless" if candidate.lossless else "lossy   "
            quality = f" | {candidate.psnr} dB" if candidate.psnr is not None else ""
            lines.append(
                f"  - {human_size(candidate.size):>10}  {flag}  {candidate.method}: {candidate.note}{quality}"
            )
    for error in result.errors:
        lines.append(f"  ! {error}")
    return "\n".join(lines)


def render_profile(results: Iterable[CompressionResult]) -> str:
    """Aggregate per-stage timings into a readable profile table."""
    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    for result in results:
        for stage, seconds in result.timings.items():
            key = stage
            totals[key] = totals.get(key, 0.0) + float(seconds)
            counts[key] = counts.get(key, 0) + 1
    if not totals:
        return "No timing data recorded. Run with --profile to enable it."
    rows = []
    for stage, seconds in sorted(totals.items(), key=lambda kv: -kv[1]):
        rows.append([stage, f"{seconds:.3f}", f"{counts[stage]}", f"{seconds / counts[stage]:.3f}"])
    headers = ["STAGE", "TOTAL", "CALLS", "AVG"]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()
    out = [line(headers), "  ".join("-" * w for w in widths)]
    out.extend(line(row) for row in rows)
    return "\n".join(out)


def write_json(results: Iterable[CompressionResult], path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "tool": "WicKompress",
        "summary": summary(results),
        "results": [r.as_dict() for r in results],
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


__all__ = ["summary", "render_table", "render_details", "render_profile", "write_json"]
