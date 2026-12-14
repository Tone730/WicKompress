"""Base class shared by all compression strategies."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ..models import Candidate, FileContext


class Strategy(ABC):
    """A strategy inspects a file and emits zero or more output candidates."""

    name: str = "base"
    categories: tuple[str, ...] = ()

    def supports(self, ctx: FileContext) -> bool:
        return ctx.category in self.categories

    @abstractmethod
    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        """Produce candidates.  Implementations must not raise on ordinary
        failures - append a zero-size candidate with an explanatory note or
        simply return an empty list; the pipeline records the reason."""
        raise NotImplementedError

    # ---- helpers -----------------------------------------------------
    @staticmethod
    def out_path(workdir: Path, original: Path, suffix: str, tag: str = "") -> Path:
        stem = original.stem
        middle = f"-{tag}" if tag else ""
        return workdir / f"{stem}{middle}{suffix}"

    @staticmethod
    def candidate(
        path: Path,
        *,
        lossless: bool,
        method: str,
        note: str = "",
        quality: float | None = None,
        codec: str | None = None,
        psnr: float | None = None,
    ) -> Candidate:
        return Candidate(
            path=path,
            size=path.stat().st_size if path.exists() else 0,
            lossless=lossless,
            method=method,
            note=note,
            quality=quality,
            codec=codec,
            psnr=psnr,
        )
