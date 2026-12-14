"""Split oversized files into Discord-sized chunks and rejoin them losslessly."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .safety import safe_destination, safe_relative_name, safe_write_bytes
from .utils import human_size, parse_size, safe_filename, sha256_file, unique_path

MANIFEST_VERSION = 1
MANIFEST_SUFFIX = ".wkmanifest.json"


@dataclass
class SplitResult:
    source: Path
    manifest: Path
    parts: list[Path]
    chunk_size: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "manifest": str(self.manifest),
            "parts": [str(p) for p in self.parts],
            "chunk_size": self.chunk_size,
            "count": len(self.parts),
        }


def _part_name(original_name: str, index: int) -> str:
    return f"{safe_filename(original_name)}.wkpart.{index:04d}"


def split_file(
    path: Path | str,
    *,
    chunk_size: str | int = "19MB",
    out_dir: Path | str | None = None,
) -> SplitResult:
    """Split ``path`` into numbered parts no larger than ``chunk_size``."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    size = parse_size(chunk_size)
    if size <= 0:
        raise ValueError("Chunk size must be greater than zero")

    original_size = path.stat().st_size
    directory = Path(out_dir) if out_dir else path.parent
    directory.mkdir(parents=True, exist_ok=True)
    original_sha = sha256_file(path)

    parts: list[Path] = []
    part_records: list[dict[str, Any]] = []
    with open(path, "rb") as source:
        index = 1
        while True:
            chunk = source.read(size)
            if not chunk:
                break
            part_path = directory / unique_path(directory / _part_name(path.name, index))
            part_path.write_bytes(chunk)
            parts.append(part_path)
            part_records.append(
                {
                    "index": index,
                    "name": part_path.name,
                    "size": len(chunk),
                    "sha256": sha256_file(part_path),
                }
            )
            index += 1
        if not parts:  # empty file still gets one zero-length part
            part_path = directory / unique_path(directory / _part_name(path.name, 1))
            part_path.write_bytes(b"")
            parts.append(part_path)
            part_records.append(
                {"index": 1, "name": part_path.name, "size": 0, "sha256": sha256_file(part_path)}
            )

    manifest = {
        "format": "wksplit",
        "version": MANIFEST_VERSION,
        "name": path.name,
        "original_size": original_size,
        "sha256": original_sha,
        "chunk_size": size,
        "created": int(time.time()),
        "parts": part_records,
    }
    manifest_path = directory / unique_path(directory / (safe_filename(path.name) + MANIFEST_SUFFIX))
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return SplitResult(path, manifest_path, parts, size)


def load_manifest(path: Path | str) -> dict[str, Any]:
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if manifest.get("format") != "wksplit":
        raise ValueError("Not a WicKompress split manifest")
    return manifest


def join_parts(
    manifest_path: Path | str,
    *,
    out_path: Path | str | None = None,
    out_dir: Path | str | None = None,
    overwrite: bool = False,
    verify: bool = True,
) -> Path:
    """Reassemble parts described by a manifest, verifying every hash."""
    manifest_path = Path(manifest_path)
    manifest = load_manifest(manifest_path)
    parts_dir = manifest_path.parent
    ordered = sorted(manifest["parts"], key=lambda part: part["index"])

    if out_path:
        target_dir = Path(out_path).parent
        name = Path(out_path).name
    else:
        target_dir = Path(out_dir) if out_dir else parts_dir
        name = safe_filename(manifest["name"])
        if not overwrite:
            name = unique_path(target_dir / name).name
    destination = safe_destination(target_dir, name, overwrite=overwrite)

    assembled = bytearray()
    for record in ordered:
        part = parts_dir / safe_relative_name(str(record["name"]))
        if not part.is_file():
            raise FileNotFoundError(f"Missing part: {part}")
        if verify and sha256_file(part) != record["sha256"]:
            raise ValueError(f"Checksum mismatch in part: {part.name}")
        with open(part, "rb") as source:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                assembled.extend(chunk)

    safe_write_bytes(destination, bytes(assembled), overwrite=overwrite)
    if verify and sha256_file(destination) != manifest["sha256"]:
        raise ValueError("Reassembled file failed its final checksum")
    return destination


def find_manifests(paths: list[Path]) -> list[Path]:
    """Expand a list of files/dirs into split manifests."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found.extend(sorted(path.glob("*" + MANIFEST_SUFFIX)))
        elif path.name.endswith(MANIFEST_SUFFIX):
            found.append(path)
    return found


def describe(result: SplitResult) -> str:
    return (
        f"Split {result.source.name} ({human_size(result.source.stat().st_size)}) into "
        f"{len(result.parts)} parts of <= {human_size(result.chunk_size)}. "
        f"Manifest: {result.manifest}"
    )
