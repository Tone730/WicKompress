"""PDF optimisation via pypdf, with a safe no-op when pypdf is unavailable."""

from __future__ import annotations

from pathlib import Path

from ..backends import has_module
from ..models import Candidate, FileContext
from .base import Strategy


class PdfStrategy(Strategy):
    name = "PDF optimiser"
    categories = ("document",)

    def supports(self, ctx: FileContext) -> bool:
        return super().supports(ctx) and ctx.extension == "pdf"

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        if not has_module("pypdf"):
            return []
        try:
            from pypdf import PdfReader, PdfWriter  # type: ignore
        except Exception:
            return []

        out = self.out_path(workdir, ctx.path, ".pdf", tag="opt")
        try:
            reader = PdfReader(str(ctx.path))
            writer = PdfWriter()
            for page in reader.pages:
                writer.add_page(page)
                try:
                    page.compress_content_streams()
                except Exception:
                    pass
            try:
                writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
            except Exception:
                pass
            writer.add_metadata({})
            with open(out, "wb") as handle:
                writer.write(handle)
        except Exception:
            out.unlink(missing_ok=True)
            return []

        if not out.exists() or out.stat().st_size <= 0 or out.stat().st_size >= ctx.size:
            out.unlink(missing_ok=True)
            return []
        return [
            self.candidate(
                out,
                lossless=True,
                method="PDF optimise",
                note="Content streams recompressed and metadata cleared; pages unchanged.",
                codec="pdf",
            )
        ]


__all__ = ["PdfStrategy"]
