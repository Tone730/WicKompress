"""Objective quality comparison between an original image and a candidate.

PSNR and a global-luminance SSIM approximation give a concrete answer to
"how much did lossy compression hurt?" instead of a vague quality number.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .utils import human_size


@dataclass
class Comparison:
    original: Path
    candidate: Path
    original_size: int
    candidate_size: int
    psnr: float | None
    ssim: float | None
    original_dimensions: tuple[int, int] | None
    candidate_dimensions: tuple[int, int] | None
    resized_for_metrics: bool = False

    @property
    def saved_bytes(self) -> int:
        return max(0, self.original_size - self.candidate_size)

    @property
    def saved_percent(self) -> float:
        return round(self.saved_bytes / self.original_size * 100, 1) if self.original_size else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "original": str(self.original),
            "candidate": str(self.candidate),
            "original_size": self.original_size,
            "candidate_size": self.candidate_size,
            "saved_bytes": self.saved_bytes,
            "saved_percent": self.saved_percent,
            "psnr_db": self.psnr,
            "ssim": self.ssim,
            "original_dimensions": self.original_dimensions,
            "candidate_dimensions": self.candidate_dimensions,
            "resized_for_metrics": self.resized_for_metrics,
        }


def psnr(original, candidate) -> float | None:
    """Peak signal-to-noise ratio in dB; 99 dB means identical pixels."""
    try:
        from PIL import ImageChops, ImageStat  # type: ignore

        a = original.convert("RGB")
        b = candidate.convert("RGB")
        if a.size != b.size:
            return None
        stat = ImageStat.Stat(ImageChops.difference(a, b))
        mse = sum(value * value for value in stat.rms) / 3
        if mse <= 0:
            return 99.0
        return round(min(99.0, 20 * math.log10(255 / math.sqrt(mse))), 2)
    except Exception:
        return None


def ssim(original, candidate) -> float | None:
    """Global-luminance structural similarity (0..1, 1 means identical)."""
    try:
        from PIL import ImageChops, ImageStat  # type: ignore

        a = original.convert("L")
        b = candidate.convert("L")
        if a.size != b.size:
            return None
        stat_a, stat_b = ImageStat.Stat(a), ImageStat.Stat(b)
        mean_a, mean_b = stat_a.mean[0], stat_b.mean[0]
        var_a, var_b = stat_a.var[0], stat_b.var[0]
        covariance = ImageStat.Stat(ImageChops.multiply(a, b)).mean[0] - mean_a * mean_b
        c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
        numerator = (2 * mean_a * mean_b + c1) * (2 * covariance + c2)
        denominator = (mean_a**2 + mean_b**2 + c1) * (var_a + var_b + c2)
        if denominator == 0:
            return None
        return round(max(0.0, min(1.0, numerator / denominator)), 4)
    except Exception:
        return None


def compare_images(original: Path | str, candidate: Path | str) -> Comparison:
    """Open two image files and compute size and quality metrics."""
    from PIL import Image  # type: ignore

    original, candidate = Path(original), Path(candidate)
    with Image.open(original) as a, Image.open(candidate) as b:
        a.load()
        b.load()
        original_dimensions, candidate_dimensions = a.size, b.size
        resized = a.size != b.size
        b_for_metrics = b.resize(a.size, Image.Resampling.LANCZOS) if resized else b
        result = Comparison(
            original=original,
            candidate=candidate,
            original_size=original.stat().st_size,
            candidate_size=candidate.stat().st_size,
            psnr=psnr(a, b_for_metrics),
            ssim=ssim(a, b_for_metrics),
            original_dimensions=original_dimensions,
            candidate_dimensions=candidate_dimensions,
            resized_for_metrics=resized,
        )
    return result


def make_diff_image(
    original: Path | str,
    candidate: Path | str,
    out: Path,
    *,
    amplification: int = 6,
) -> Path:
    """Save an amplified absolute-difference image for visual inspection."""
    from PIL import Image, ImageChops, ImageEnhance, ImageOps  # type: ignore

    with Image.open(original) as a, Image.open(candidate) as b:
        a = a.convert("RGB")
        b = b.convert("RGB")
        if b.size != a.size:
            b = b.resize(a.size, Image.Resampling.LANCZOS)
        diff = ImageChops.difference(a, b)
        diff = ImageEnhance.Contrast(diff).enhance(amplification)
        ImageOps.autocontrast(diff).save(out, format="PNG")
    return out


def describe(comparison: Comparison) -> str:
    lines = [
        f"Original : {comparison.original.name}  {human_size(comparison.original_size)}",
        f"Candidate: {comparison.candidate.name}  {human_size(comparison.candidate_size)}",
        f"Saving   : {human_size(comparison.saved_bytes)} ({comparison.saved_percent}%)",
        f"PSNR     : {comparison.psnr if comparison.psnr is not None else 'n/a'} dB",
        f"SSIM     : {comparison.ssim if comparison.ssim is not None else 'n/a'}",
    ]
    if comparison.resized_for_metrics:
        lines.append(
            "Note     : candidate resized to the original dimensions for metrics."
        )
    return "\n".join(lines)


__all__ = ["Comparison", "compare_images", "make_diff_image", "psnr", "ssim", "describe"]
