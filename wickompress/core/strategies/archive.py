"""Lossless archive repacking with stronger codecs."""

from __future__ import annotations

import io
import lzma
import tarfile
import zipfile
from pathlib import Path

from ..models import Candidate, FileContext
from .base import Strategy

ARCHIVE_EXTENSIONS = {"zip", "tar"}


class ArchiveStrategy(Strategy):
    name = "Archive repacker"
    categories = ("archive",)

    def supports(self, ctx: FileContext) -> bool:
        return super().supports(ctx) and ctx.extension in ARCHIVE_EXTENSIONS

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        if ctx.extension == "zip":
            return self._repack_zip(ctx, workdir)
        return self._repack_tar(ctx, workdir)

    @staticmethod
    def _emit(out: Path, ctx: FileContext, codec: str, method: str, note: str) -> Candidate | None:
        if not out.exists() or out.stat().st_size <= 0 or out.stat().st_size >= ctx.size:
            out.unlink(missing_ok=True)
            return None
        return Candidate(
            path=out,
            size=out.stat().st_size,
            lossless=True,
            method=method,
            note=note,
            codec=codec,
        )

    def _repack_zip(self, ctx: FileContext, workdir: Path) -> list[Candidate]:
        candidates: list[Candidate] = []
        try:
            with zipfile.ZipFile(ctx.path, "r") as source:
                infos = [info for info in source.infolist() if not info.is_dir()]
                if not infos:
                    return []
                payloads = [(info, source.read(info.filename)) for info in infos]
        except (OSError, zipfile.BadZipFile, RuntimeError):
            return []

        for tag, compression, level, codec, label in (
            ("zdeflate", zipfile.ZIP_DEFLATED, 9, "deflate9", "Deflate level 9"),
            ("zlzma", zipfile.ZIP_LZMA, None, "lzma", "LZMA"),
        ):
            out = self.out_path(workdir, ctx.path, ".zip", tag=tag)
            try:
                with zipfile.ZipFile(out, "w", compression=compression, compresslevel=level or None) as target_zip:
                    for info, data in payloads:
                        new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                        new_info.external_attr = info.external_attr
                        new_info.compress_type = compression
                        target_zip.writestr(new_info, data)
            except (OSError, ValueError, RuntimeError):
                out.unlink(missing_ok=True)
                continue
            candidate = self._emit(
                out, ctx, codec, "ZIP repack", f"Bit-exact entries repacked with {label}."
            )
            if candidate:
                candidates.append(candidate)
        return candidates

    @staticmethod
    def _repack_tar(ctx: FileContext, workdir: Path) -> list[Candidate]:
        out = workdir / f"{ctx.path.stem}.tar.xz"
        try:
            with tarfile.open(ctx.path, "r:*") as source, tarfile.open(
                out, "w:xz", preset=6 | lzma.PRESET_EXTREME
            ) as sink:
                for member in source:
                    if not member.isfile():
                        continue
                    extracted = source.extractfile(member)
                    if extracted is None:
                        continue
                    data = extracted.read()
                    info = tarfile.TarInfo(name=member.name)
                    info.size = len(data)
                    info.mode = member.mode
                    info.mtime = member.mtime
                    info.uid = member.uid
                    info.gid = member.gid
                    sink.addfile(info, io.BytesIO(data))
        except Exception:
            out.unlink(missing_ok=True)
            return []
        candidate = ArchiveStrategy._emit(
            out, ctx, "xz", "TAR repack", "Bit-exact tar members recompressed with XZ."
        )
        return [candidate] if candidate else []


__all__ = ["ArchiveStrategy"]
