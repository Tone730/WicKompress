"""Codec benchmark: run every applicable strategy and rank the results."""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .detector import detect
from .models import Candidate
from .strategies import strategies_for
from .utils import human_size, percent


@dataclass
class BenchRow:
    strategy: str
    method: str
    codec: str | None
    size: int
    original_size: int
    lossless: bool
    elapsed: float
    quality: float | None = None
    psnr: float | None = None
    fits: bool = True
    note: str = ""

    @property
    def ratio(self) -> float:
        return round(self.size / self.original_size * 100, 1) if self.original_size else 0.0

    @property
    def saved(self) -> int:
        return max(0, self.original_size - self.size)

    @property
    def score(self) -> tuple[float, float, float]:
        """Lower is better: fitting, lossless, then size/quality."""
        quality = self.quality if self.quality is not None else 0.0
        return (
            0.0 if self.fits else 1.0,
            0.0 if self.lossless else 1.0,
            float(self.size) if self.lossless else -quality,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "method": self.method,
            "codec": self.codec,
            "size": self.size,
            "original_size": self.original_size,
            "ratio_percent": self.ratio,
            "saved_bytes": self.saved,
            "lossless": self.lossless,
            "elapsed": round(self.elapsed, 3),
            "quality": self.quality,
            "psnr_db": self.psnr,
            "fits": self.fits,
            "note": self.note,
        }


@dataclass
class BenchmarkReport:
    path: Path
    target: int
    mode: str
    original_size: int
    rows: list[BenchRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    duration: float = 0.0

    @property
    def winner(self) -> BenchRow | None:
        generated = [row for row in self.rows if row.method != "Original (baseline)"]
        if not generated:
            return None
        return min(generated, key=lambda row: row.score)

    @property
    def ranked(self) -> list[BenchRow]:
        return sorted(self.rows, key=lambda row: row.score)

    def as_dict(self) -> dict[str, Any]:
        return {
            "file": str(self.path),
            "target": self.target,
            "mode": self.mode,
            "original_size": self.original_size,
            "duration": round(self.duration, 3),
            "winner": self.winner.as_dict() if self.winner else None,
            "rows": [row.as_dict() for row in self.ranked],
            "errors": self.errors,
        }


def benchmark(
    path: Path | str,
    *,
    target: int,
    mode: str = "auto",
    strip_metadata: bool = False,
    progress=None,
) -> BenchmarkReport:
    """Run each applicable strategy on one file and return ranked candidates."""
    started = time.perf_counter()
    ctx = detect(path)
    report = BenchmarkReport(
        path=ctx.path,
        target=target,
        mode=mode,
        original_size=ctx.size,
    )
    report.rows.append(
        BenchRow(
            strategy="Baseline",
            method="Original (baseline)",
            codec=None,
            size=ctx.size,
            original_size=ctx.size,
            lossless=True,
            elapsed=0.0,
            fits=target <= 0 or ctx.size <= target,
            note="Untouched input file.",
        )
    )

    strategies = strategies_for(ctx)
    with tempfile.TemporaryDirectory(prefix="wickompress_bench_") as tmp:
        root = Path(tmp)
        for index, strategy in enumerate(strategies, 1):
            if progress:
                progress(index, len(strategies), strategy.name)
            workdir = root / f"{index:02d}_{strategy.name.replace(' ', '_')}"
            workdir.mkdir(parents=True, exist_ok=True)
            strategy_started = time.perf_counter()
            try:
                candidates: list[Candidate] = strategy.run(
                    ctx,
                    target=target,
                    mode=mode,
                    workdir=workdir,
                    strip_metadata=strip_metadata,
                )
            except Exception as exc:  # a broken strategy must not kill the benchmark
                report.errors.append(f"{strategy.name}: {type(exc).__name__}: {exc}")
                continue
            elapsed = time.perf_counter() - strategy_started
            for candidate in candidates:
                report.rows.append(
                    BenchRow(
                        strategy=strategy.name,
                        method=candidate.method,
                        codec=candidate.codec,
                        size=candidate.size,
                        original_size=ctx.size,
                        lossless=candidate.lossless,
                        elapsed=elapsed,
                        quality=candidate.quality,
                        psnr=candidate.psnr,
                        fits=target <= 0 or 0 < candidate.size <= target,
                        note=candidate.note,
                    )
                )
    report.duration = time.perf_counter() - started
    return report


def render_text(report: BenchmarkReport) -> str:
    lines = [
        f"Benchmark: {report.path.name}  original {human_size(report.original_size)}",
        f"Target   : {human_size(report.target) if report.target else 'none'}  mode {report.mode}",
        "",
        f"{'Rank':>4}  {'Result':<32} {'Size':>10} {'Of orig':>8} {'Saved':>10} {'Time':>8}  Flags",
        "-" * 96,
    ]
    for rank, row in enumerate(report.ranked, 1):
        flags = []
        if row.fits:
            flags.append("fits")
        if row.lossless:
            flags.append("lossless")
        if row.psnr is not None:
            flags.append(f"PSNR {row.psnr}dB")
        lines.append(
            f"{rank:>4}  {row.method[:32]:<32} {human_size(row.size):>10} "
            f"{row.ratio:>7}% {human_size(row.saved):>10} {row.elapsed:>7.2f}s  "
            f"{', '.join(flags) or '-'}"
        )
    winner = report.winner
    if winner:
        lines.append("")
        lines.append(
            f"Winner: {winner.method} - {human_size(winner.size)} "
            f"({percent(winner.size, report.original_size)}% smaller)"
        )
    for error in report.errors:
        lines.append(f"Error : {error}")
    return "\n".join(lines)


__all__ = ["BenchRow", "BenchmarkReport", "benchmark", "render_text"]
