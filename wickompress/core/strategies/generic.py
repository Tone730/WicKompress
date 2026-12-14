"""Lossless fallback for any file: the WicKompress container format."""

from __future__ import annotations

from pathlib import Path

from ..container import pack_file
from ..models import Candidate, FileContext
from ..performance import codec_hints
from ..streaming import is_large, stream_pack_file
from ..utils import human_size
from .base import Strategy


class GenericStrategy(Strategy):
    name = "Lossless container"
    categories = ("image", "video", "audio", "text", "archive", "document", "binary")

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        # For tiny files, packing can never beat the original enough to matter;
        # the pipeline already considers the untouched original.
        if ctx.size < 64:
            return []
        destination = self.out_path(workdir, ctx.path, ".wkc", tag="lossless")
        try:
            if is_large(ctx.path):
                # For multi-MB inputs, stream through the compressors and use a
                # learned hint to avoid trying all five codecs when it is already
                # decisively better. Still bit-exact either way.
                hint = codec_hints().get(ctx)
                packed, codec, _ = stream_pack_file(
                    ctx.path, out_path=destination, hint=hint,
                    early_exit_ratio=0.5 if hint else 0.0,
                )
            else:
                packed, codec = pack_file(ctx.path, out_path=destination)
        except (OSError, ValueError, MemoryError):
            return []
        if packed.stat().st_size >= ctx.size:
            packed.unlink(missing_ok=True)
            return []
        note = f"Bit-exact repack ({codec}). Restores with `wickompress unpack`."
        if ctx.category == "text":
            note = f"Bit-exact text compression ({codec})."
        return [
            self.candidate(
                packed,
                lossless=True,
                method=self.name,
                note=note,
                codec=codec,
            )
        ]
