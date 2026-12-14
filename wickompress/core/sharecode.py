"""Turn any file into a paste-able text code for chat, and back again.

Useful for sending text/code/config files inside a Discord message when an
attachment is inconvenient.  The code is a base64url-encoded ``.wkc`` container
with a short ``WKC1:`` prefix.
"""

from __future__ import annotations

import base64
import json
import textwrap
from pathlib import Path
from typing import Any

from .container import pack_bytes, unpack_bytes
from .models import Preset
from .safety import safe_destination, safe_write_bytes
from .utils import safe_filename, unique_path

PREFIX = "WKC1:"
PRESET_PREFIX = "WKC-P1:"
DISCORD_MESSAGE_LIMIT = 1900  # leave headroom under the 2000 character cap


def encode_file(path: Path | str) -> str:
    data = Path(path).read_bytes()
    blob, _ = pack_bytes(data, Path(path).name)
    return PREFIX + base64.urlsafe_b64encode(blob).decode("ascii")


def decode_code(code: str) -> tuple[bytes, dict[str, Any]]:
    code = "".join(code.split())
    if not code.startswith(PREFIX):
        raise ValueError(f"Share codes must start with {PREFIX}")
    blob = base64.urlsafe_b64decode(code[len(PREFIX):].encode("ascii"))
    return unpack_bytes(blob)


def save_code(code: str, *, out_path: Path | str | None = None, out_dir: Path | str | None = None) -> Path:
    """Restore a share code, validating the embedded filename before writing."""
    data, header = decode_code(code)
    if out_path:
        base = Path(out_path).parent
        name = Path(out_path).name
    else:
        base = Path(out_dir) if out_dir else Path.cwd()
        name = unique_path(base / safe_filename(header.get("name", "restored.txt"))).name
    destination = safe_destination(base, name)
    safe_write_bytes(destination, data)
    return destination


def wrap_for_chat(code: str) -> str:
    """Split a long code into fenced blocks that each fit a Discord message."""
    if len(code) <= DISCORD_MESSAGE_LIMIT:
        return f"```{code}```"
    chunks = textwrap.wrap(code, DISCORD_MESSAGE_LIMIT)
    return "\n\n".join(f"```{i}/{len(chunks)}\n{chunk}```" for i, chunk in enumerate(chunks, 1))


def describe_code(code: str) -> str:
    _, header = decode_code(code)
    return (
        f"{header.get('name')} | {header.get('original_size')} bytes | "
        f"codec {header.get('codec')} | code {len(code)} chars"
    )


def encode_preset(preset: Preset) -> str:
    """Encode a preset definition as a short paste-able code."""
    data = preset.as_dict()
    data.pop("builtin", None)
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return PRESET_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii")


def decode_preset(code: str) -> dict[str, Any]:
    """Decode a preset share code into a settings dictionary."""
    code = "".join(code.split())
    if not code.startswith(PRESET_PREFIX):
        raise ValueError(f"Preset codes must start with {PRESET_PREFIX}")
    try:
        raw = base64.urlsafe_b64decode(code[len(PRESET_PREFIX):].encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Invalid preset code") from exc
    if not isinstance(data, dict) or not data.get("name"):
        raise ValueError("Preset code is missing required fields")
    return data


def preset_from_code(code: str) -> Preset:
    """Build a :class:`Preset` from a share code."""
    data = decode_preset(code)
    return Preset(
        name=str(data["name"]),
        target=int(data.get("target", 0)),
        mode=str(data.get("mode", "auto")),
        description=str(data.get("description", "")),
        strip_metadata=bool(data.get("strip_metadata", False)),
        split=bool(data.get("split", False)),
        builtin=False,
    )


__all__ = [
    "encode_file", "decode_code", "save_code", "wrap_for_chat", "describe_code",
    "encode_preset", "decode_preset", "preset_from_code", "PRESET_PREFIX",
]
