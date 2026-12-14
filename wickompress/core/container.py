"""The WicKompress lossless container format (``.wkc``).

Any file can be packed into a ``.wkc`` and restored *bit-for-bit*.  This is what
makes the "lossless" promise real for documents, archives, binaries and text:
the original bytes (and filename) live inside, compressed with the best
standard-library codec available on this machine.

Layout::

    b"WKC1" | uint32 header length | JSON header (UTF-8) | compressed payload
"""

from __future__ import annotations

import bz2
import gzip
import json
import lzma
import struct
import time
import zlib
from pathlib import Path
from typing import Any

from .safety import SafetyError, assess_wkc, safe_destination, safe_relative_name, safe_write_bytes
from .utils import human_size, safe_filename, sha256_bytes, unique_path

MAGIC = b"WKC1"
HEADER_STRUCT = struct.Struct(">I")
CODECS = ("lzma", "bz2", "gzip", "deflate", "stored")


def _compress(data: bytes, codec: str) -> bytes:
    if codec == "lzma":
        return lzma.compress(data, preset=6)
    if codec == "bz2":
        return bz2.compress(data, compresslevel=9)
    if codec == "gzip":
        return gzip.compress(data, compresslevel=9, mtime=0)
    if codec == "deflate":
        compressor = zlib.compressobj(level=9, wbits=-15)
        return compressor.compress(data) + compressor.flush()
    if codec == "stored":
        return data
    raise ValueError(f"Unknown codec {codec!r}")


def _decompress(data: bytes, codec: str) -> bytes:
    if codec == "lzma":
        return lzma.decompress(data)
    if codec == "bz2":
        return bz2.decompress(data)
    if codec == "gzip":
        return gzip.decompress(data)
    if codec == "deflate":
        return zlib.decompress(data, -15)
    if codec == "stored":
        return data
    raise ValueError(f"Unknown codec {codec!r}")


def choose_codec(data: bytes, original_size: int, *, fast: bool = False) -> tuple[str, bytes]:
    """Pick the codec yielding the smallest payload, falling back to stored."""
    candidates: list[tuple[str, bytes]] = []
    codecs = ("bz2", "gzip", "deflate", "lzma") if not fast else ("gzip", "deflate")
    for codec in codecs:
        try:
            candidates.append((codec, _compress(data, codec)))
        except (MemoryError, OSError, ValueError):
            continue
    candidates.append(("stored", data))
    codec, payload = min(candidates, key=lambda item: len(item[1]))
    # Never grow the file in an attempt to compress it.
    if len(payload) >= original_size:
        return "stored", data
    return codec, payload


def pack_bytes(
    data: bytes,
    name: str,
    *,
    codec: str = "auto",
    fast: bool = False,
) -> tuple[bytes, str]:
    """Pack raw bytes into a ``.wkc`` byte string.

    Returns ``(container_bytes, chosen_codec)``.
    """
    if codec == "auto":
        chosen, payload = choose_codec(data, len(data), fast=fast)
    else:
        if codec not in CODECS:
            raise ValueError(f"Unknown codec {codec!r}")
        chosen = codec
        payload = _compress(data, codec)

    header = {
        "format": "wkc",
        "version": 1,
        "name": safe_filename(name),
        "original_size": len(data),
        "sha256": sha256_bytes(data),
        "codec": chosen,
        "created": int(time.time()),
    }
    header_bytes = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return MAGIC + HEADER_STRUCT.pack(len(header_bytes)) + header_bytes + payload, chosen


def pack_file(
    path: Path | str,
    *,
    out_path: Path | str | None = None,
    codec: str = "auto",
    fast: bool = False,
) -> tuple[Path, str]:
    """Compress one file into a ``.wkc`` container; return ``(path, codec)``."""
    path = Path(path)
    data = path.read_bytes()
    blob, chosen = pack_bytes(data, path.name, codec=codec, fast=fast)
    destination = Path(out_path) if out_path else path.with_name(path.name + ".wkc")
    destination = unique_path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(blob)
    return destination, chosen


def read_header(path: Path | str | bytes) -> dict[str, Any]:
    if isinstance(path, (bytes, bytearray)):
        blob = bytes(path)
    else:
        with open(path, "rb") as handle:
            blob = handle.read(len(MAGIC) + HEADER_STRUCT.size + 4096)
    if blob[:4] != MAGIC:
        raise ValueError("Not a WicKompress (.wkc) file")
    (length,) = HEADER_STRUCT.unpack_from(blob, len(MAGIC))
    start = len(MAGIC) + HEADER_STRUCT.size
    header = json.loads(blob[start: start + length].decode("utf-8"))
    if header.get("format") != "wkc":
        raise ValueError("Unknown container format")
    return header


def unpack_bytes(blob: bytes) -> tuple[bytes, dict[str, Any]]:
    """Restore raw bytes from a ``.wkc`` blob, verifying its checksum."""
    if blob[:4] != MAGIC:
        raise ValueError("Not a WicKompress (.wkc) file")
    (length,) = HEADER_STRUCT.unpack_from(blob, len(MAGIC))
    start = len(MAGIC) + HEADER_STRUCT.size
    header = json.loads(blob[start: start + length].decode("utf-8"))
    payload = blob[start + length:]
    try:
        data = _decompress(payload, header.get("codec", "stored"))
    except Exception as exc:  # zlib/lzma/bz2 raise their own error types
        raise ValueError(f"Could not decompress container payload: {exc}") from exc
    actual = sha256_bytes(data)
    if header.get("sha256") and actual != header["sha256"]:
        raise ValueError("Checksum mismatch - container is damaged")
    return data, header


def unpack_file(
    path: Path | str,
    *,
    out_path: Path | str | None = None,
    out_dir: Path | str | None = None,
    overwrite: bool = False,
) -> Path:
    """Restore a ``.wkc`` file to its original name and bytes.

    The header is assessed before any payload is decompressed; unsafe stored
    names and implausible size declarations are refused.
    """
    path = Path(path)
    assessment = assess_wkc(path)
    if not assessment.safe:
        raise SafetyError("Unsafe .wkc container: " + "; ".join(assessment.risks))

    data, header = unpack_bytes(path.read_bytes())
    if out_path:
        base = Path(out_path).parent
        name = Path(out_path).name
    else:
        base = Path(out_dir) if out_dir else path.parent
        name = safe_filename(header.get("name", path.stem))
        if not overwrite:
            name = unique_path(base / name).name
    safe_relative_name(name)
    destination = safe_destination(base, name, overwrite=overwrite)
    safe_write_bytes(destination, data, overwrite=overwrite)
    return destination


def describe(path: Path | str) -> str:
    header = read_header(path)
    return (
        f"{header.get('name', '?')} | original {human_size(header.get('original_size', 0))}"
        f" | codec {header.get('codec')} | sha256 {str(header.get('sha256', ''))[:12]}…"
    )
