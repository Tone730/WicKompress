"""File-type detection by extension with magic-byte confirmation."""

from __future__ import annotations

from pathlib import Path

from .models import FileContext
from .utils import human_size

EXTENSION_CATEGORIES: dict[str, str] = {}

for _ext in (
    "png", "jpg", "jpeg", "jpe", "gif", "webp", "bmp", "tif", "tiff", "ico",
    "svg", "heic", "heif", "avif", "psd",
):
    EXTENSION_CATEGORIES[_ext] = "image"
for _ext in (
    "mp4", "m4v", "mkv", "mov", "webm", "avi", "flv", "wmv", "mpg", "mpeg",
    "3gp", "ts", "m2ts", "vob",
):
    EXTENSION_CATEGORIES[_ext] = "video"
for _ext in (
    "mp3", "wav", "flac", "aac", "m4a", "ogg", "oga", "opus", "wma", "aiff",
    "aif", "mid", "midi",
):
    EXTENSION_CATEGORIES[_ext] = "audio"
for _ext in (
    "txt", "text", "md", "markdown", "csv", "tsv", "json", "jsonl", "xml",
    "yaml", "yml", "toml", "ini", "cfg", "conf", "log", "py", "js", "ts",
    "tsx", "jsx", "c", "h", "cpp", "hpp", "cs", "java", "go", "rs", "rb",
    "php", "sh", "ps1", "bat", "css", "html", "htm", "sql", "tex", "rtf",
    "srt", "vtt", "lrc", "properties", "gitignore", "dockerfile",
):
    EXTENSION_CATEGORIES[_ext] = "text"
for _ext in ("zip", "7z", "rar", "tar", "gz", "bz2", "xz", "zst", "iso", "cab"):
    EXTENSION_CATEGORIES[_ext] = "archive"
for _ext in ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
             "odt", "ods", "odp", "epub"):
    EXTENSION_CATEGORIES[_ext] = "document"

# These document formats are ZIP containers.  Their PK magic must not make the
# detector call them plain "archive" - the Office repacker relies on the more
# specific document category for correct reporting/routing.
DOCUMENT_ZIP_EXTENSIONS = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "epub"}

# (magic bytes, offset, category, label)
MAGIC_SIGNATURES: tuple[tuple[bytes, int, str, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", 0, "image", "PNG"),
    (b"\xff\xd8\xff", 0, "image", "JPEG"),
    (b"GIF87a", 0, "image", "GIF87a"),
    (b"GIF89a", 0, "image", "GIF89a"),
    (b"RIFF", 0, "container", "RIFF"),  # refined below for WEBP/WAV/AVI
    (b"BM", 0, "image", "BMP"),
    (b"%PDF-", 0, "document", "PDF"),
    (b"PK\x03\x04", 0, "archive", "ZIP"),
    (b"7z\xbc\xaf\x27\x1c", 0, "archive", "7z"),
    (b"Rar!\x1a\x07", 0, "archive", "RAR"),
    (b"\x1f\x8b", 0, "archive", "gzip"),
    (b"BZh", 0, "archive", "bzip2"),
    (b"\xfd7zXZ\x00", 0, "archive", "xz"),
    (b"OggS", 0, "audio", "Ogg"),
    (b"fLaC", 0, "audio", "FLAC"),
    (b"ID3", 0, "audio", "MP3/ID3"),
    (b"wvPK", 0, "audio", "WavPack"),
)


def _read_head(path: Path, length: int = 64) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read(length)
    except OSError:
        return b""


def _category_from_magic(head: bytes) -> tuple[str, str] | None:
    for magic, offset, category, label in MAGIC_SIGNATURES:
        if head[offset: offset + len(magic)] == magic:
            if magic == b"RIFF" and len(head) >= 12:
                fmt = head[8:12]
                if fmt == b"WEBP":
                    return "image", "WebP"
                if fmt == b"WAVE":
                    return "audio", "WAV"
                if fmt == b"AVI ":
                    return "video", "AVI"
                return "binary", f"RIFF/{fmt.decode('ascii', 'replace')}"
            return category, label
    # ISO BMFF containers (MP4/M4V/MOV/HEIC) carry the format at offset 4.
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12].decode("ascii", "replace")
        return "video", f"ISO-BMFF ({brand})"
    # Matroska / WebM
    if len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3":
        return "video", "Matroska/WebM"
    return None


def _looks_like_text(head: bytes) -> bool:
    if not head:
        return False
    sample = head[:512]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def detect(path: Path | str) -> FileContext:
    """Detect a file's category and return a :class:`FileContext`."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    size = path.stat().st_size
    ext = path.suffix.lower().lstrip(".")
    head = _read_head(path)

    magic = _category_from_magic(head)
    if magic and magic[0] not in ("container", "binary"):
        if magic[0] == "archive" and ext in DOCUMENT_ZIP_EXTENSIONS:
            category, label = "document", ext.upper()
            detected_by = "extension"
        else:
            category, label = magic
            detected_by = "magic"
    elif ext in EXTENSION_CATEGORIES:
        category = EXTENSION_CATEGORIES[ext]
        label = ext.upper()
        detected_by = "extension"
    elif magic and magic[0] == "container":
        category, label = magic
        detected_by = "magic"
    elif _looks_like_text(head):
        category, label = "text", "plain text"
        detected_by = "content"
    else:
        category, label = "binary", "binary"
        detected_by = "fallback"

    return FileContext(
        path=path,
        size=size,
        category=category,
        extension=ext,
        detected_by=detected_by,
    )


def describe(ctx: FileContext) -> str:
    return (
        f"{ctx.path.name}  [{ctx.category}/{ctx.extension or '-'}]  "
        f"{human_size(ctx.size)}  (detected by {ctx.detected_by})"
    )
