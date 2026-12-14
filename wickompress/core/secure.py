"""Password-based encryption/decryption for WicKompress files.

Uses ``cryptography`` (AES-256-GCM + PBKDF2-HMAC-SHA256) when available.
The encrypted format is a small self-describing container so archives and any
other file can be protected and restored without external tools.

Format (all integers big-endian)::

    b"WKCSEC1" | uint8 salt_len | uint8 nonce_len | uint32 iterations
    | salt | nonce | ciphertext+tag

Never logs or persists passwords.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAGIC = b"WKCSEC1"
_HEADER = struct.Struct(">BBI")  # salt_len, nonce_len, iterations
DEFAULT_ITERATIONS = 390_000
SALT_LEN = 16
NONCE_LEN = 12
KEY_LEN = 32


class SecureError(RuntimeError):
    """Raised for encryption/decryption failures."""


def available() -> bool:
    try:
        import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401
        import cryptography.hazmat.primitives.kdf.pbkdf2  # noqa: F401
        return True
    except Exception:
        return False


def _require_crypto():
    if not available():
        raise SecureError(
            "Password protection requires the 'cryptography' package. "
            "Install it with: pip install cryptography"
        )


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    _require_crypto()
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    if not isinstance(password, str) or password == "":
        raise SecureError("A non-empty password is required")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(password.encode("utf-8"))


def is_encrypted_blob(data: bytes) -> bool:
    return isinstance(data, (bytes, bytearray)) and bytes(data).startswith(MAGIC)


def is_encrypted_file(path: Path | str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def encrypt_bytes(data: bytes, password: str, *, iterations: int = DEFAULT_ITERATIONS) -> bytes:
    """Encrypt ``data`` with ``password`` and return a WKCSEC1 blob."""
    _require_crypto()
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_key(password, salt, iterations)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, data, None)
    header = MAGIC + _HEADER.pack(len(salt), len(nonce), int(iterations)) + salt + nonce
    return header + ciphertext


def decrypt_bytes(blob: bytes, password: str) -> bytes:
    """Decrypt a WKCSEC1 blob and return plaintext bytes."""
    _require_crypto()
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    data = bytes(blob)
    if not data.startswith(MAGIC):
        raise SecureError("Not a WicKompress encrypted file (missing WKCSEC1 header)")
    offset = len(MAGIC)
    try:
        salt_len, nonce_len, iterations = _HEADER.unpack_from(data, offset)
    except struct.error as exc:
        raise SecureError("Encrypted file header is truncated") from exc
    offset += _HEADER.size
    end = offset + salt_len + nonce_len
    if end > len(data) or salt_len <= 0 or nonce_len <= 0 or iterations <= 0:
        raise SecureError("Encrypted file header is invalid")
    salt = data[offset:offset + salt_len]
    nonce = data[offset + salt_len:end]
    ciphertext = data[end:]
    if not ciphertext:
        raise SecureError("Encrypted file payload is empty")
    key = _derive_key(password, salt, iterations)
    aesgcm = AESGCM(key)
    try:
        return aesgcm.decrypt(nonce, ciphertext, None)
    except Exception as exc:
        raise SecureError("Decryption failed (wrong password or corrupted file)") from exc


def encrypt_file(
    path: Path | str,
    password: str,
    *,
    out_path: Path | str | None = None,
    overwrite: bool = False,
) -> Path:
    """Encrypt a file and write a ``.wkenc`` output. Returns output path."""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    destination = Path(out_path) if out_path else source.with_name(source.name + ".wkenc")
    if destination.exists() and not overwrite:
        raise FileExistsError(str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    blob = encrypt_bytes(source.read_bytes(), password)
    destination.write_bytes(blob)
    return destination


def decrypt_file(
    path: Path | str,
    password: str,
    *,
    out_path: Path | str | None = None,
    overwrite: bool = False,
) -> Path:
    """Decrypt a ``.wkenc``/encrypted file. Returns plaintext output path."""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    data = source.read_bytes()
    plaintext = decrypt_bytes(data, password)
    if out_path:
        destination = Path(out_path)
    else:
        name = source.name
        if name.endswith(".wkenc"):
            name = name[:-6] or (source.stem + ".decrypted")
        else:
            name = source.stem + ".decrypted" + source.suffix
        destination = source.with_name(name)
    if destination.exists() and not overwrite:
        raise FileExistsError(str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(plaintext)
    return destination


@dataclass
class EncryptionInfo:
    encrypted: bool
    format: str = ""
    iterations: int | None = None
    salt_len: int | None = None
    nonce_len: int | None = None
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "encrypted": self.encrypted,
            "format": self.format,
            "iterations": self.iterations,
            "salt_len": self.salt_len,
            "nonce_len": self.nonce_len,
            "error": self.error,
        }


def inspect_encrypted(path: Path | str) -> EncryptionInfo:
    """Return non-sensitive metadata about an encrypted file."""
    source = Path(path)
    try:
        with source.open("rb") as handle:
            head = handle.read(len(MAGIC) + _HEADER.size)
        if not head.startswith(MAGIC):
            return EncryptionInfo(encrypted=False)
        salt_len, nonce_len, iterations = _HEADER.unpack_from(head, len(MAGIC))
        return EncryptionInfo(
            encrypted=True,
            format="WKCSEC1",
            iterations=int(iterations),
            salt_len=int(salt_len),
            nonce_len=int(nonce_len),
        )
    except Exception as exc:
        return EncryptionInfo(encrypted=False, error=f"{type(exc).__name__}: {exc}")


__all__ = [
    "SecureError",
    "available",
    "is_encrypted_blob",
    "is_encrypted_file",
    "encrypt_bytes",
    "decrypt_bytes",
    "encrypt_file",
    "decrypt_file",
    "inspect_encrypted",
    "EncryptionInfo",
    "MAGIC",
]
