"""Bounded-memory ``.wkc`` pack/unpack for very large files.

The regular :mod:`wickompress.core.container` helpers hold the whole payload in
RAM, which is fine for attachments but wasteful for multi-gigabyte inputs. These
functions stream through incremental compressors in fixed-size chunks and build
the identical container format, so ``unpack`` can read anything ``pack`` writes.

Codec auto-selection still tries every codec, but with ``early_exit_ratio`` a
learned hint (see :mod:`wickompress.core.performance`) can be accepted as soon
as it is decisively smaller — still bit-exact, just less exhaustive.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import json
import lzma
import os
import shutil
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any

from .container import HEADER_STRUCT, MAGIC
from .utils import safe_filename, unique_path

CHUNK = 1024 * 1024
LARGE_THRESHOLD = 16 * 1024 * 1024
MAX_HEADER = 1024 * 1024


def is_large(path: Path | str, threshold: int = LARGE_THRESHOLD) -> bool:
    """True when streaming is worthwhile for this file."""
    try:
        return Path(path).stat().st_size >= threshold
    except OSError:
        return False


def _encode_to_temp(source: Path, dest: Path, codec: str, chunk: int) -> str:
    """Stream ``source`` into ``dest``; return the SHA-256 of the original."""
    digest = hashlib.sha256()
    if codec == "stored":
        with source.open("rb") as src, dest.open("wb") as out:
            while True:
                block = src.read(chunk)
                if not block:
                    break
                digest.update(block)
                out.write(block)
        return digest.hexdigest()

    with source.open("rb") as src, dest.open("wb") as raw_out:
        if codec == "gzip":
            # mtime=0 keeps output deterministic; filename="" avoids an embedded name.
            out: Any = gzip.GzipFile(fileobj=raw_out, mode="wb", filename="", mtime=0)
        elif codec == "lzma":
            compressor = lzma.LZMACompressor(preset=6)
            out = None
        elif codec == "bz2":
            compressor = bz2.BZ2Compressor(9)  # Python 3.15 takes level positionally
            out = None
        elif codec == "deflate":
            compressor = zlib.compressobj(level=9, wbits=-15)
            out = None
        else:
            raise ValueError(f"Unknown codec {codec!r}")
        while True:
            block = src.read(chunk)
            if not block:
                break
            digest.update(block)
            if out is not None:
                out.write(block)
            else:
                raw_out.write(compressor.compress(block))
        if out is not None:
            out.close()
        else:
            raw_out.write(compressor.flush())
    return digest.hexdigest()


def _build_header(name: str, original_size: int, sha: str, codec: str) -> bytes:
    header = {
        "format": "wkc",
        "version": 1,
        "name": safe_filename(name),
        "original_size": original_size,
        "sha256": sha,
        "codec": codec,
        "created": int(time.time()),
    }
    return json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def stream_pack_file(
    path: Path | str,
    *,
    out_path: Path | str | None = None,
    codec: str = "auto",
    hint: str | None = None,
    early_exit_ratio: float = 0.0,
    chunk: int = CHUNK,
) -> tuple[Path, str, dict[str, Any]]:
    """Pack a file into a ``.wkc`` without loading it all into memory.

    Returns ``(path, codec, header)``. ``hint`` is tried first; when its result
    is at most ``early_exit_ratio`` of the original size it is accepted without
    trying the remaining codecs. Set ``early_exit_ratio=0`` (default) to always
    search for the smallest payload.
    """
    source = Path(path)
    original = source.stat().st_size
    destination = Path(out_path) if out_path else source.with_name(source.name + ".wkc")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination = unique_path(destination)

    with tempfile.TemporaryDirectory(prefix="wkc_stream_") as tmp:
        workdir = Path(tmp)
        candidates: list[tuple[int, str, Path, str]] = []  # size, codec, file, sha

        def try_codec(name: str) -> None:
            target = workdir / f"payload-{name}.bin"
            try:
                sha = _encode_to_temp(source, target, name, chunk)
                candidates.append((target.stat().st_size, name, target, sha))
            except (OSError, ValueError, MemoryError):
                target.unlink(missing_ok=True)

        ordered = [codec] if codec != "auto" else (
            ([hint] if hint in ("lzma", "bz2", "gzip", "deflate", "stored") else [])
            + [c for c in ("lzma", "bz2", "gzip", "deflate") if c != hint]
        )
        for name in dict.fromkeys(ordered):
            try_codec(name)
            if (codec == "auto" and early_exit_ratio > 0 and hint == name and candidates
                    and candidates[-1][0] <= original * early_exit_ratio):
                break

        if not candidates:
            raise ValueError("No codec could stream this file")
        size, chosen, payload, sha = min(candidates, key=lambda item: item[0])
        if size >= original:  # never grow the file
            chosen, sha = "stored", hashlib.sha256(source.read_bytes()).hexdigest() if original <= chunk else ""
            if not sha:
                digest = hashlib.sha256()
                with source.open("rb") as src:
                    for block in iter(lambda: src.read(chunk), b""):
                        digest.update(block)
                sha = digest.hexdigest()
            stored = workdir / "payload-stored.bin"
            shutil.copyfile(source, stored)
            payload, size = stored, original
        header = _build_header(source.name, original, sha, chosen)
        header_bytes = header
        with destination.open("wb") as out:
            out.write(MAGIC + HEADER_STRUCT.pack(len(header_bytes)) + header_bytes)
            with payload.open("rb") as src:
                shutil.copyfileobj(src, out, chunk)
    return destination, chosen, json.loads(header_bytes.decode("utf-8"))


def _read_header(handle: Any) -> dict[str, Any]:
    prefix = handle.read(len(MAGIC) + HEADER_STRUCT.size)
    if prefix[: len(MAGIC)] != MAGIC:
        raise ValueError("Not a WicKompress (.wkc) file")
    (length,) = HEADER_STRUCT.unpack_from(prefix, len(MAGIC))
    if not 0 < length <= MAX_HEADER:
        raise ValueError("Container header is malformed")
    header = json.loads(handle.read(length).decode("utf-8"))
    if header.get("format") != "wkc":
        raise ValueError("Unknown container format")
    return header


def stream_unpack_file(
    path: Path | str,
    *,
    out_path: Path | str | None = None,
    out_dir: Path | str | None = None,
    overwrite: bool = False,
    chunk: int = CHUNK,
) -> tuple[Path, dict[str, Any]]:
    """Restore a ``.wkc`` container in bounded memory, verifying its checksum."""
    source = Path(path)
    with source.open("rb") as handle:
        header = _read_header(handle)
        codec = header.get("codec", "stored")
        expected = header.get("sha256")
        payload_offset = handle.tell()

    name = safe_filename(str(header.get("name", source.stem)))
    if out_path:
        destination = Path(out_path)
    else:
        base = Path(out_dir) if out_dir else source.parent
        destination = base / name
        if not overwrite:
            destination = unique_path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    digest = hashlib.sha256()
    temp = destination.with_name(destination.name + ".part")
    try:
        with source.open("rb") as handle:
            handle.seek(payload_offset)
            if codec == "stored":
                with temp.open("wb") as out:
                    while True:
                        block = handle.read(chunk)
                        if not block:
                            break
                        digest.update(block)
                        out.write(block)
            elif codec == "gzip":
                with gzip.GzipFile(fileobj=handle, mode="rb") as gz, temp.open("wb") as out:
                    while True:
                        block = gz.read(chunk)
                        if not block:
                            break
                        digest.update(block)
                        out.write(block)
            else:
                if codec == "lzma":
                    decompressor = lzma.LZMADecompressor()
                elif codec == "bz2":
                    decompressor = bz2.BZ2Decompressor()
                elif codec == "deflate":
                    decompressor = zlib.decompressobj(-15)
                else:
                    raise ValueError(f"Unknown codec {codec!r}")
                with temp.open("wb") as out:
                    while True:
                        block = handle.read(chunk)
                        if not block:
                            break
                        data = decompressor.decompress(block)
                        if data:
                            digest.update(data)
                            out.write(data)
                    # Only zlib's decompressobj has flush(); lzma/bz2 emit all
                    # remaining bytes from decompress() and have no flush method.
                    if codec == "deflate":
                        tail = decompressor.flush()
                        if tail:
                            digest.update(tail)
                            out.write(tail)
        if expected and digest.hexdigest() != expected:
            raise ValueError("Checksum mismatch - container is damaged")
        expected_size = int(header.get("original_size", 0))
        if expected_size and temp.stat().st_size != expected_size:
            raise ValueError("Restored size does not match the container header")
        if destination.exists() and not overwrite:
            destination = unique_path(destination)
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination, header


__all__ = ["stream_pack_file", "stream_unpack_file", "is_large", "CHUNK", "LARGE_THRESHOLD"]
