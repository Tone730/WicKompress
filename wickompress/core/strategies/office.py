"""Lossless repacking for ZIP-based Office documents and single-stream codecs.

Office formats (``.docx``, ``.xlsx``, ``.pptx``, ``.odt``, ``.ods``, ``.epub``)
are ZIP containers.  Their entries can be recompressed at maximum deflate
strength with zero data loss - one of the biggest real-world wins for this
tool.  We deliberately stay with DEFLATE (not LZMA) because Office readers only
understand DEFLATE, and we preserve the special uncompressed ``mimetype`` entry
that ODF/EPUB require to be first and stored.

Single-stream files (``.gz``, ``.bz2``, ``.xz``) are decoded to their original
bytes and re-encoded with stronger settings (and offered as XZ when that helps).
The decoded bytes are bit-identical, so every candidate here is lossless.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import zipfile
from pathlib import Path

from ..models import Candidate, FileContext
from .base import Strategy

#: Office containers that are ZIP files underneath.
OFFICE_ZIP_EXTENSIONS = {
    "docx", "xlsx", "pptx", "odt", "ods", "odp", "epub",
}

#: Single-stream codecs we can losslessly decode / re-encode with the stdlib.
SINGLE_STREAM_EXTENSIONS = {"gz", "bz2", "xz"}


def _stored_mimetype(name: str) -> bool:
    return name.lower() == "mimetype"


def _iter_zip_entries(ctx: FileContext) -> list[tuple[zipfile.ZipInfo, bytes]] | None:
    try:
        with zipfile.ZipFile(ctx.path, "r") as source:
            return [(info, source.read(info.filename)) for info in source.infolist()]
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        return None


class OfficeStrategy(Strategy):
    name = "Office repacker"
    # A ZIP magic signature can route these files to "archive"; accept either.
    categories = ("document", "archive")

    def supports(self, ctx: FileContext) -> bool:
        return ctx.extension in OFFICE_ZIP_EXTENSIONS

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        entries = _iter_zip_entries(ctx)
        if not entries:
            return []

        out = self.out_path(workdir, ctx.path, ctx.path.suffix.lower(), tag="repack")
        try:
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as sink:
                for info, data in entries:
                    new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    new_info.external_attr = info.external_attr
                    new_info.internal_attr = info.internal_attr
                    new_info.create_system = info.create_system
                    # ODF/EPUB require 'mimetype' to be the first, STORED entry.
                    if _stored_mimetype(info.filename):
                        new_info.compress_type = zipfile.ZIP_STORED
                    else:
                        new_info.compress_type = zipfile.ZIP_DEFLATED
                    sink.writestr(new_info, data)
        except (OSError, ValueError, RuntimeError, zipfile.LargeZipFile):
            out.unlink(missing_ok=True)
            return []

        if not out.exists() or out.stat().st_size <= 0 or out.stat().st_size >= ctx.size:
            out.unlink(missing_ok=True)
            return []
        return [self.candidate(
            out,
            lossless=True,
            method="Office repack",
            note="Entries recompressed with DEFLATE level 9; contents bit-exact.",
            codec="deflate9",
        )]


def _decode(ctx: FileContext) -> bytes | None:
    try:
        data = ctx.path.read_bytes()
        if ctx.extension == "gz":
            return gzip.decompress(data)
        if ctx.extension == "bz2":
            return bz2.decompress(data)
        if ctx.extension == "xz":
            return lzma.decompress(data)
    except (OSError, EOFError, ValueError, lzma.LZMAError):
        return None
    return None


class SingleStreamStrategy(Strategy):
    name = "Single-stream codec"
    categories = ("archive",)

    def supports(self, ctx: FileContext) -> bool:
        return super().supports(ctx) and ctx.extension in SINGLE_STREAM_EXTENSIONS

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        payload = _decode(ctx)
        if payload is None:
            return []
        candidates: list[Candidate] = []

        def make(suffix: str, tag: str, encode, method: str, codec: str, note: str) -> None:
            out = self.out_path(workdir, ctx.path, suffix, tag=tag)
            try:
                out.write_bytes(encode(payload))
            except OSError:
                out.unlink(missing_ok=True)
                return
            if not out.exists() or out.stat().st_size <= 0 or out.stat().st_size >= ctx.size:
                out.unlink(missing_ok=True)
                return
            candidates.append(self.candidate(
                out, lossless=True, method=method,
                note=note, codec=codec,
            ))

        note = "Decoded bytes are bit-identical; only the compression changed."
        if ctx.extension == "gz":
            make(".gz", "gz9", lambda p: gzip.compress(p, compresslevel=9, mtime=0),
                 "Gzip re-encode", "gzip9", note)
            make(".xz", "xz", lambda p: lzma.compress(p, preset=9 | lzma.PRESET_EXTREME),
                 "Gzip -> XZ", "xz", note + " XZ usually compresses better.")
        elif ctx.extension == "bz2":
            make(".bz2", "bz9", lambda p: bz2.compress(p, compresslevel=9),
                 "Bzip2 re-encode", "bzip9", note)
            make(".xz", "xz", lambda p: lzma.compress(p, preset=9 | lzma.PRESET_EXTREME),
                 "Bzip2 -> XZ", "xz", note + " XZ usually compresses better.")
        else:  # xz
            make(".xz", "xz9", lambda p: lzma.compress(p, preset=9 | lzma.PRESET_EXTREME),
                 "XZ re-encode", "xz", note)
            make(".gz", "gz", lambda p: gzip.compress(p, compresslevel=9, mtime=0),
                 "XZ -> Gzip", "gzip9", note + " Gzip is more widely readable.")
        return candidates


__all__ = ["OfficeStrategy", "SingleStreamStrategy", "OFFICE_ZIP_EXTENSIONS"]
