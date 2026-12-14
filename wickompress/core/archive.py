"""Build, inspect and extract deduplicated WicKompress archives.

A WicKompress archive is an ordinary ZIP file containing a ``manifest.json``
plus one ``payload/`` entry per *unique* file content.  Identical files share a
single payload, original (sanitised) names are restored from the manifest, and
optional lossless optimisation may store a ``.wkc`` container instead of raw
bytes.

The format is deliberately self-contained: extraction depends only on the std
lib, :mod:`wickompress.core.container` and the manifest itself - no absolute
source paths are ever persisted.

Archives may optionally be password-protected by encrypting the whole archive
file into a WKCSEC1 wrapper (requires ``cryptography``).
"""

from __future__ import annotations

import json
import ntpath
import os
import stat
import tempfile
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import container
from .pipeline import compress_one, expand_paths
from .utils import human_size, safe_filename, sha256_bytes, unique_path

MANIFEST_NAME = "manifest.json"
PAYLOAD_PREFIX = "payload/"
MANIFEST_VERSION = 1
RAW_METHOD = "raw"

#: Extraction hardening limits (zip-bomb / path-traversal protection).
MAX_ENTRIES = 10_000
MAX_TOTAL_UNCOMPRESSED = 2 * 1024**3  # 2 GiB
MAX_COMPRESSION_RATIO = 200
MAX_MANIFEST_BYTES = 8 * 1024 * 1024

_REQUIRED_ENTRY_KEYS = ("name", "sha256", "size", "stored_as", "method")


@dataclass
class ArchiveResult:
    """Summary of a newly created archive."""

    path: Path
    entries: list[dict[str, Any]] = field(default_factory=list)
    files: int = 0
    original_bytes: int = 0
    archive_bytes: int = 0
    deduplicated_bytes: int = 0
    methods: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "entries": [dict(entry) for entry in self.entries],
            "files": self.files,
            "original_bytes": self.original_bytes,
            "archive_bytes": self.archive_bytes,
            "deduplicated_bytes": self.deduplicated_bytes,
            "methods": dict(self.methods),
        }


def _safe_relative(value: str, *, base: Path | None = None) -> str:
    """Validate ``value`` as a benign relative path and return it normalised.

    Rejects NUL bytes, absolute paths, drive letters (including drive-relative
    forms such as ``C:foo``), UNC paths, ``..`` segments and backslash-based
    traversal.  When ``base`` is supplied the resolved destination must stay
    underneath it.
    """
    if not isinstance(value, str) or not value:
        raise ValueError("Empty path in archive")
    if "\x00" in value:
        raise ValueError("NUL byte in archive path")
    if ntpath.splitdrive(value)[0]:
        raise ValueError(f"Drive-qualified path in archive: {value!r}")
    parts = value.replace("\\", "/").split("/")
    if parts and parts[0] == "":
        raise ValueError(f"Absolute path in archive: {value!r}")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe path in archive: {value!r}")
    if base is not None:
        root = Path(base).resolve()
        if not (root / Path(*parts)).resolve().is_relative_to(root):
            raise ValueError(f"Path escapes destination: {value!r}")
    return "/".join(parts)


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    """Raise ``ValueError`` unless ``manifest`` has the expected v1 shape."""
    if not isinstance(manifest, dict):
        raise ValueError("Archive manifest is not a JSON object")
    if manifest.get("version") != MANIFEST_VERSION:
        raise ValueError(f"Unsupported archive manifest version: {manifest.get('version')!r}")
    if not isinstance(manifest.get("name"), str):
        raise ValueError("Archive manifest has no valid name")
    if not isinstance(manifest.get("created"), (int, float)) or isinstance(manifest["created"], bool):
        raise ValueError("Archive manifest has no valid creation time")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise ValueError("Archive manifest has no entries list")
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"Archive entry {index} is not an object")
        for key in _REQUIRED_ENTRY_KEYS:
            if key != "size" and not isinstance(entry.get(key), str):
                raise ValueError(f"Archive entry {index} has an invalid {key!r}")
        size = entry.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"Archive entry {index} has an invalid size")
    stats = manifest.get("stats")
    if stats is not None:
        if not isinstance(stats, dict):
            raise ValueError("Archive manifest stats is not an object")
        for key in ("files", "original_bytes", "deduplicated_bytes", "unique_payloads"):
            if key in stats and (
                not isinstance(stats[key], int) or isinstance(stats[key], bool) or stats[key] < 0
            ):
                raise ValueError(f"Archive manifest stat {key!r} is invalid")
        methods = stats.get("methods")
        if methods is not None and (
            not isinstance(methods, dict)
            or any(not isinstance(k, str) or not isinstance(v, int) for k, v in methods.items())
        ):
            raise ValueError("Archive manifest methods is invalid")
    return manifest


def _manifest_from_zip(archive: zipfile.ZipFile) -> dict[str, Any]:
    try:
        info = archive.getinfo(MANIFEST_NAME)
    except KeyError as exc:
        raise ValueError("Archive is missing manifest.json") from exc
    if info.file_size > MAX_MANIFEST_BYTES:
        raise ValueError("Archive manifest is too large")
    try:
        raw = archive.read(info)
    except (OSError, RuntimeError, EOFError, NotImplementedError, zipfile.BadZipFile) as exc:
        raise ValueError(f"Could not read archive manifest: {exc}") from exc
    try:
        manifest: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed archive manifest: {exc}") from exc
    return _validate_manifest(manifest)


def _is_encrypted_archive(path: Path) -> bool:
    try:
        from . import secure

        return secure.is_encrypted_file(path)
    except Exception:
        return False


@contextmanager
def _readable_archive(path: Path, password: str | None = None) -> Iterator[Path]:
    """Yield a readable ZIP path, decrypting to a temp file if needed."""
    source = Path(path)
    if _is_encrypted_archive(source):
        if password is None:
            raise ValueError("Archive is password-protected; provide --password to access it")
        from . import secure

        try:
            data = secure.decrypt_bytes(source.read_bytes(), password)
        except Exception as exc:
            raise ValueError(f"Could not decrypt archive: {exc}") from exc
        fd, tmp_name = tempfile.mkstemp(prefix="wickompress_arc_", suffix=".zip")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            tmp.write_bytes(data)
            yield tmp
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return
    yield source


def _maybe_encrypt_output(path: Path, password: str | None) -> Path:
    """Encrypt ``path`` in-place to a .wkenc file when password is provided."""
    if not password:
        return path
    from . import secure

    encrypted = path.with_name(path.name + ".wkenc")
    secure.encrypt_file(path, password, out_path=encrypted, overwrite=True)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return encrypted


def _optimized_payload(result: Any, original: bytes, original_sha: str) -> tuple[bytes, str] | None:
    """Return a smaller, bit-exactly restorable payload from ``result``.

    Only ``.wkc`` containers are accepted: those are the only outputs the
    archive can restore without an external decompressor.  Lossless text
    minification, for example, changes the bytes and therefore cannot be used
    here even though the pipeline reports it as lossless.
    """
    if not (result.ok and result.lossless and result.output):
        return None
    output = Path(result.output)
    if not output.is_file():
        return None
    data = output.read_bytes()
    if len(data) >= len(original) or data[:4] != container.MAGIC:
        return None
    try:
        restored, _ = container.unpack_bytes(data)
    except Exception:
        return None
    if sha256_bytes(restored) != original_sha:
        return None
    return data, result.method or "Lossless container"


def _default_output(name: str) -> Path:
    return Path.cwd() / f"{safe_filename(name)}.wkcarchive.zip"


def build_archive(
    paths: Iterable[Path | str],
    *,
    out: Path | str | None = None,
    name: str = "archive",
    dedupe: bool = True,
    optimize: bool = True,
    recursive: bool = False,
    codec: str = "auto",
    password: str | None = None,
) -> ArchiveResult:
    """Create a ZIP archive from files and/or directories.

    Parameters
    ----------
    paths:
        Files, directories or a mixture.  Directories are expanded with
        :func:`wickompress.core.pipeline.expand_paths`.
    out:
        Destination file.  A directory writes ``<name>.wkcarchive.zip`` inside
        it; ``None`` uses that filename in the current directory.
    name:
        Logical archive name recorded in the manifest (never a source path).
    dedupe:
        Store one payload per distinct SHA-256 instead of one per file.
    optimize:
        Try a smaller, bit-exact ``.wkc`` repack via :func:`compress_one`;
        fall back to raw bytes on any failure.
    recursive:
        Descend into subdirectories when expanding directory inputs.
    codec:
        ``"auto"`` lets the pipeline choose, otherwise a container codec name
        (``lzma``, ``bz2``, ``gzip``, ``deflate``, ``stored``) is also tried.
    password:
        When provided, encrypt the resulting archive as a WKCSEC1 ``.wkenc`` file
        (requires ``cryptography``).
    """
    if codec != "auto" and codec not in container.CODECS:
        raise ValueError(f"Unknown codec {codec!r}")

    records: list[dict[str, Any]] = []
    for source in expand_paths(paths, recursive=recursive):
        data = source.read_bytes()
        records.append(
            {
                "source": source,
                "name": safe_filename(source.name),
                "data": data,
                "sha256": sha256_bytes(data),
                "size": len(data),
            }
        )

    # Group identical contents (or one group per file when dedupe is off).
    groups: list[dict[str, Any]] = []
    seen: dict[Any, dict[str, Any]] = {}
    for index, record in enumerate(records):
        key = record["sha256"] if dedupe else index
        group = seen.get(key)
        if group is None:
            group = {
                "record": record,
                "names": [],
                "payload": record["data"],
                "method": RAW_METHOD,
                "container": False,
            }
            seen[key] = group
            groups.append(group)
        group["names"].append(record["name"])

    if optimize:
        with tempfile.TemporaryDirectory(prefix="wickompress_archive_") as tmp:
            workdir = Path(tmp)
            for group in groups:
                record = group["record"]
                original = record["data"]
                payload, method, is_container = original, RAW_METHOD, False
                try:
                    result = compress_one(
                        record["source"],
                        target=0,
                        mode="lossless",
                        out_dir=workdir,
                        dry_run=False,
                    )
                    chosen = _optimized_payload(result, original, record["sha256"])
                    if chosen is not None:
                        payload, method = chosen
                        is_container = True
                    if codec != "auto":
                        blob, _ = container.pack_bytes(original, record["name"], codec=codec)
                        if len(blob) < len(payload):
                            payload = blob
                            method = f"Lossless container ({codec})"
                            is_container = True
                except Exception:
                    # Optimisation is best-effort; never fail the build for it.
                    payload, method, is_container = original, RAW_METHOD, False
                group["payload"] = payload
                group["method"] = method
                group["container"] = is_container

    out_path = Path(out) if out is not None else _default_output(name)
    if out_path.is_dir():
        out_path = out_path / _default_output(name).name
    out_path.parent.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = []
    methods: dict[str, int] = {}
    original_bytes = sum(record["size"] for record in records)
    deduplicated_bytes = original_bytes - sum(group["record"]["size"] for group in groups)

    with zipfile.ZipFile(
        out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for index, group in enumerate(groups):
            stored_as = f"{PAYLOAD_PREFIX}{index:06d}.bin"
            archive.writestr(
                stored_as,
                group["payload"],
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
            for display_name in group["names"]:
                entry = {
                    "name": display_name,
                    "sha256": group["record"]["sha256"],
                    "size": group["record"]["size"],
                    "stored_as": stored_as,
                    "method": group["method"],
                    "container": group["container"],
                }
                entries.append(entry)
                methods[entry["method"]] = methods.get(entry["method"], 0) + 1

        manifest = {
            "format": "wkcarchive",
            "version": MANIFEST_VERSION,
            "name": safe_filename(name),
            "created": int(time.time()),
            "codec": codec,
            "encrypted": bool(password),
            "entries": entries,
            "stats": {
                "files": len(records),
                "original_bytes": original_bytes,
                "deduplicated_bytes": deduplicated_bytes,
                "unique_payloads": len(groups),
                "methods": methods,
            },
        }
        archive.writestr(
            MANIFEST_NAME,
            json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        )

    final_path = _maybe_encrypt_output(out_path, password)
    return ArchiveResult(
        path=final_path,
        entries=entries,
        files=len(records),
        original_bytes=original_bytes,
        archive_bytes=final_path.stat().st_size,
        deduplicated_bytes=deduplicated_bytes,
        methods=methods,
    )


def list_archive(path: Path | str, *, password: str | None = None) -> dict[str, Any]:
    """Return the validated manifest of ``path`` (without extracting payloads)."""
    archive_path = Path(path)
    if not archive_path.is_file():
        raise FileNotFoundError(str(archive_path))
    try:
        with _readable_archive(archive_path, password) as readable:
            with zipfile.ZipFile(readable) as archive:
                return _manifest_from_zip(archive)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Not a WicKompress archive: {exc}") from exc


def extract_archive(
    path: Path | str,
    out_dir: Path | str,
    *,
    overwrite: bool = False,
    password: str | None = None,
) -> list[Path]:
    """Restore every file described by the archive manifest into ``out_dir``.

    Hardened against zip bombs (entry count, total size and compression ratio),
    symlink entries, absolute/traversal paths and checksum mismatches.
    """
    archive_path = Path(path)
    manifest = list_archive(archive_path, password=password)
    destination_root = Path(out_dir)
    written: list[Path] = []

    with _readable_archive(archive_path, password) as readable:
        with zipfile.ZipFile(readable) as archive:
            members: dict[str, zipfile.ZipInfo] = {}
            total_uncompressed = 0
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if len(members) >= MAX_ENTRIES:
                    raise ValueError(f"Archive has more than {MAX_ENTRIES} entries")
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise ValueError(f"Refusing to extract symlink: {info.filename}")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError(f"Unsupported compression method: {info.filename}")
                if info.compress_size > 0 and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                    raise ValueError(f"Refusing suspicious compression ratio: {info.filename}")
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_TOTAL_UNCOMPRESSED:
                    raise ValueError("Archive exceeds the maximum uncompressed size (2 GiB)")
                members[_safe_relative(info.filename)] = info

            for entry in manifest["entries"]:
                relative = _safe_relative(entry["name"], base=destination_root)
                stored_as = _safe_relative(entry["stored_as"])
                if not stored_as.startswith(PAYLOAD_PREFIX):
                    raise ValueError(f"Manifest references a non-payload member: {stored_as}")
                info = members.get(stored_as)
                if info is None:
                    raise ValueError(f"Missing payload in archive: {entry['stored_as']}")
                data = archive.read(info)
                if entry.get("container"):
                    try:
                        data, _ = container.unpack_bytes(data)
                    except Exception as exc:
                        raise ValueError(
                            f"Could not restore payload for {entry['name']}: {exc}"
                        ) from exc
                if len(data) != entry["size"] or sha256_bytes(data) != entry["sha256"]:
                    raise ValueError(f"Checksum mismatch for {entry['name']}")
                destination = destination_root / relative
                if not overwrite:
                    destination = unique_path(destination)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                written.append(destination)

    return written


def describe_archive(path: Path | str, *, password: str | None = None) -> str:
    """Return a short human-readable summary of an archive."""
    manifest = list_archive(path, password=password)
    stats = manifest.get("stats") or {}
    methods = stats.get("methods") or {}
    method_text = ", ".join(f"{key}:{value}" for key, value in sorted(methods.items())) or "none"
    encrypted = " | encrypted" if _is_encrypted_archive(Path(path)) else ""
    return (
        f"{manifest['name']} | {stats.get('files', len(manifest['entries']))} file(s) | "
        f"original {human_size(stats.get('original_bytes', 0))} -> "
        f"archive {human_size(Path(path).stat().st_size)} | "
        f"deduplicated {human_size(stats.get('deduplicated_bytes', 0))} | "
        f"{len(manifest['entries'])} entries | methods {method_text}{encrypted}"
    )


def preview_archive(
    path: Path | str,
    *,
    base: Path | str | None = None,
    password: str | None = None,
) -> list[dict[str, Any]]:
    """Return the files an archive would restore, without writing anything.

    Each entry includes ``name``, ``size``, ``sha256``, ``method`` and the
    resolved ``destination`` under ``base`` (or a relative path when omitted).
    """
    manifest = list_archive(path, password=password)
    root = Path(base) if base else None
    preview: list[dict[str, Any]] = []
    for entry in manifest.get("entries", []):
        relative = _safe_relative(entry["name"], base=root) if root else _safe_relative(entry["name"])
        destination = str((root / relative) if root else Path(relative))
        preview.append({
            "name": entry["name"],
            "size": int(entry["size"]),
            "sha256": entry["sha256"],
            "method": entry.get("method", RAW_METHOD),
            "destination": destination,
        })
    return preview


def update_archive(
    archive_path: Path | str,
    paths: Iterable[Path | str],
    *,
    out: Path | str | None = None,
    dedupe: bool = True,
    optimize: bool = True,
    recursive: bool = False,
    codec: str = "auto",
    password: str | None = None,
    out_password: str | None = None,
) -> ArchiveResult:
    """Add files to an existing archive by rebuilding it.

    Existing entries are preserved (restored from their stored payloads) and
    merged with ``paths``.  When ``dedupe`` is on, identical content is stored
    once.  The result is written to ``out`` or over a new file next to the
    original; the original archive is never modified in place.
    """
    source_archive = Path(archive_path)
    manifest = list_archive(source_archive, password=password)

    # Default: keep protection state if caller didn't specify output password.
    if out_password is None and password and _is_encrypted_archive(source_archive):
        out_password = password

    with tempfile.TemporaryDirectory(prefix="wkc_archive_update_") as tmp:
        staging = Path(tmp) / "existing"
        staging.mkdir()
        # Restore existing logical files to temp paths, then rebuild with new ones.
        restored = extract_archive(source_archive, staging, overwrite=True, password=password)
        merged_inputs: list[Path] = list(restored)
        merged_inputs.extend(expand_paths(paths, recursive=recursive))
        base_out = source_archive
        if base_out.suffix == ".wkenc":
            base_out = base_out.with_suffix("")
        destination = Path(out) if out else base_out.with_name(
            base_out.stem + ".updated" + base_out.suffix
        )
        return build_archive(
            merged_inputs,
            out=destination,
            name=str(manifest.get("name", source_archive.stem)),
            dedupe=dedupe,
            optimize=optimize,
            recursive=False,  # already expanded
            codec=codec if codec != "auto" else str(manifest.get("codec", "auto")),
            password=out_password,
        )


__all__ = [
    "ArchiveResult",
    "build_archive",
    "list_archive",
    "extract_archive",
    "describe_archive",
    "preview_archive",
    "update_archive",
]
