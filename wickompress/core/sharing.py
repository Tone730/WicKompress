"""Upload/share files to file-hosting services (Gofile-like and alternatives).

Uses only ``urllib`` from the standard library. Network access is best-effort:
providers may change APIs, impose limits, or be unavailable. No secrets are
persisted; returned URLs should be treated as share links.
"""

from __future__ import annotations

import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PROVIDERS = ("gofile", "0x0", "tmpfiles", "fileio", "catbox", "litterbox")


class UploadError(RuntimeError):
    """Raised when an upload/share operation fails."""


@dataclass
class UploadResult:
    provider: str
    ok: bool
    url: str = ""
    message: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "ok": self.ok,
            "url": self.url,
            "message": self.message,
            "files": self.files,
        }


def _read_json(resp) -> Any:
    raw = resp.read()
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except Exception:
        return {"raw": text}


def _request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None,
             method: str | None = None, timeout: int = 120) -> Any:
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "WicKompress/0.1 (+file-upload)", **(headers or {})},
        method=method or ("POST" if data is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _read_json(resp)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        detail = body[:300]
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                detail = str(parsed.get("error") or parsed.get("message") or parsed)[:300]
        except Exception:
            pass
        raise UploadError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise UploadError(f"Network error: {exc.reason}") from exc
    except Exception as exc:
        raise UploadError(f"{type(exc).__name__}: {exc}") from exc


def _multipart_file(field: str, path: Path, extra: dict[str, str] | None = None) -> tuple[bytes, str]:
    boundary = "----WicKompressUpload" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for key, value in (extra or {}).items():
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    data = path.read_bytes()
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8") + data + b"\r\n"
    )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), boundary


def upload_gofile(paths: list[Path], *, timeout: int = 180) -> UploadResult:
    """Upload files to Gofile (anonymous). Returns a download page/link."""
    files = [Path(p) for p in paths]
    for p in files:
        if not p.is_file():
            raise FileNotFoundError(str(p))
    if not files:
        raise UploadError("No files to upload")
    # Get best server (API has changed over time; try a couple of endpoints)
    server = "upload.gofile.io"
    for endpoint in ("https://api.gofile.io/servers", "https://api.gofile.io/getServer"):
        try:
            info = _request(endpoint, timeout=min(30, timeout))
            data = info.get("data") if isinstance(info, dict) else None
            if isinstance(data, dict) and data.get("server"):
                server = f"{data['server']}.gofile.io"
                break
            if isinstance(data, dict) and isinstance(data.get("servers"), list) and data["servers"]:
                s = data["servers"][0]
                name = s.get("name") if isinstance(s, dict) else s
                if name:
                    server = f"{name}.gofile.io"
                    break
            if isinstance(data, str):
                server = f"{data}.gofile.io"
                break
        except Exception:
            continue

    results: list[dict[str, Any]] = []
    folder_link = ""
    folder_id = ""
    for path in files:
        extra: dict[str, str] = {}
        if folder_id:
            extra["folderId"] = folder_id
        body, boundary = _multipart_file("file", path, extra=extra)
        resp = _request(
            f"https://{server}/contents/uploadfile",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=timeout,
        )
        if not isinstance(resp, dict) or resp.get("status") != "ok":
            raise UploadError(f"Gofile upload failed: {resp}")
        data = resp.get("data") or {}
        link = str(data.get("downloadPage") or data.get("directLink") or "")
        if not folder_link and link:
            folder_link = link
        if not folder_id and data.get("parentFolder"):
            folder_id = str(data.get("parentFolder"))
        results.append({"file": path.name, "url": link, "id": data.get("fileId")})
    return UploadResult(
        provider="gofile",
        ok=True,
        url=folder_link or (results[0]["url"] if results else ""),
        message=f"Uploaded {len(results)} file(s) to Gofile.",
        files=results,
        raw={"server": server},
    )


def upload_0x0(paths: list[Path], *, timeout: int = 180) -> UploadResult:
    """Upload to 0x0.st (single-file per request; returns direct links)."""
    files = [Path(p) for p in paths]
    for p in files:
        if not p.is_file():
            raise FileNotFoundError(str(p))
    if not files:
        raise UploadError("No files to upload")
    results: list[dict[str, Any]] = []
    for path in files:
        body, boundary = _multipart_file("file", path)
        req = urllib.request.Request(
            "https://0x0.st",
            data=body,
            headers={
                "User-Agent": "WicKompress/0.1 (+file-upload)",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as exc:
            raise UploadError(f"0x0.st HTTP {exc.code}: {exc.read().decode('utf-8','replace')[:200]}") from exc
        except urllib.error.URLError as exc:
            raise UploadError(f"0x0.st network error: {exc.reason}") from exc
        if not text.startswith("http"):
            raise UploadError(f"0x0.st unexpected response: {text[:200]}")
        results.append({"file": path.name, "url": text})
    return UploadResult(
        provider="0x0",
        ok=True,
        url=results[0]["url"] if results else "",
        message=f"Uploaded {len(results)} file(s) to 0x0.st.",
        files=results,
    )


def upload_tmpfiles(paths: list[Path], *, timeout: int = 180) -> UploadResult:
    """Upload to tmpfiles.org (temporary hosting; links may expire)."""
    files = [Path(p) for p in paths]
    for p in files:
        if not p.is_file():
            raise FileNotFoundError(str(p))
    if not files:
        raise UploadError("No files to upload")
    results: list[dict[str, Any]] = []
    for path in files:
        body, boundary = _multipart_file("file", path)
        resp = _request(
            "https://tmpfiles.org/api/v1/upload",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=timeout,
        )
        if not isinstance(resp, dict) or resp.get("status") != "success":
            raise UploadError(f"tmpfiles upload failed: {resp}")
        data = resp.get("data") or {}
        url = str(data.get("url") or "")
        # tmpfiles returns a page URL; direct download is often /dl/ variant
        direct = url.replace("https://tmpfiles.org/", "https://tmpfiles.org/dl/", 1) if "tmpfiles.org/" in url else url
        results.append({"file": path.name, "url": url, "direct": direct})
    return UploadResult(
        provider="tmpfiles",
        ok=True,
        url=results[0].get("direct") or results[0].get("url", "") if results else "",
        message=f"Uploaded {len(results)} file(s) to tmpfiles.org (temporary).",
        files=results,
    )


def upload_fileio(paths: list[Path], *, timeout: int = 180) -> UploadResult:
    """Upload to file.io (single-use/expiring links by default API behavior)."""
    files = [Path(p) for p in paths]
    for p in files:
        if not p.is_file():
            raise FileNotFoundError(str(p))
    if not files:
        raise UploadError("No files to upload")
    results: list[dict[str, Any]] = []
    for path in files:
        body, boundary = _multipart_file("file", path)
        resp = _request(
            "https://file.io",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=timeout,
        )
        if not isinstance(resp, dict) or not resp.get("success", resp.get("status")):
            # file.io historically returns {"success":true,"link":...}
            if not (isinstance(resp, dict) and resp.get("link")):
                raise UploadError(f"file.io upload failed: {resp}")
        link = str(resp.get("link") or resp.get("url") or "")
        if not link:
            raise UploadError(f"file.io returned no link: {resp}")
        results.append({"file": path.name, "url": link})
    return UploadResult(
        provider="fileio",
        ok=True,
        url=results[0]["url"] if results else "",
        message=f"Uploaded {len(results)} file(s) to file.io (may be single-use/expiring).",
        files=results,
    )


def upload_catbox(paths: list[Path], *, timeout: int = 180) -> UploadResult:
    """Upload to catbox.moe (permanent-ish hosting, subject to service terms)."""
    files = [Path(p) for p in paths]
    for p in files:
        if not p.is_file():
            raise FileNotFoundError(str(p))
    if not files:
        raise UploadError("No files to upload")
    results: list[dict[str, Any]] = []
    for path in files:
        body, boundary = _multipart_file("fileToUpload", path, extra={"reqtype": "fileupload"})
        req = urllib.request.Request(
            "https://catbox.moe/user/api.php",
            data=body,
            headers={
                "User-Agent": "WicKompress/0.1 (+file-upload)",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as exc:
            raise UploadError(f"catbox HTTP {exc.code}: {exc.read().decode('utf-8','replace')[:200]}") from exc
        except urllib.error.URLError as exc:
            raise UploadError(f"catbox network error: {exc.reason}") from exc
        if not text.startswith("http"):
            raise UploadError(f"catbox unexpected response: {text[:200]}")
        results.append({"file": path.name, "url": text})
    return UploadResult(
        provider="catbox",
        ok=True,
        url=results[0]["url"] if results else "",
        message=f"Uploaded {len(results)} file(s) to catbox.moe.",
        files=results,
    )


def upload_litterbox(paths: list[Path], *, timeout: int = 180, duration: str = "24h") -> UploadResult:
    """Upload to litterbox.catbox.moe (temporary hosting). Duration: 1h, 12h, 24h, 72h."""
    files = [Path(p) for p in paths]
    for p in files:
        if not p.is_file():
            raise FileNotFoundError(str(p))
    if not files:
        raise UploadError("No files to upload")
    if duration not in {"1h", "12h", "24h", "72h"}:
        duration = "24h"
    results: list[dict[str, Any]] = []
    for path in files:
        body, boundary = _multipart_file(
            "fileToUpload", path, extra={"reqtype": "fileupload", "time": duration}
        )
        req = urllib.request.Request(
            "https://litterbox.catbox.moe/resources/internals/api.php",
            data=body,
            headers={
                "User-Agent": "WicKompress/0.1 (+file-upload)",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as exc:
            raise UploadError(f"litterbox HTTP {exc.code}: {exc.read().decode('utf-8','replace')[:200]}") from exc
        except urllib.error.URLError as exc:
            raise UploadError(f"litterbox network error: {exc.reason}") from exc
        if not text.startswith("http"):
            raise UploadError(f"litterbox unexpected response: {text[:200]}")
        results.append({"file": path.name, "url": text, "expires_in": duration})
    return UploadResult(
        provider="litterbox",
        ok=True,
        url=results[0]["url"] if results else "",
        message=f"Uploaded {len(results)} file(s) to litterbox (temporary, {duration}).",
        files=results,
    )


_UPLOADERS: dict[str, Callable[[list[Path]], UploadResult]] = {
    "gofile": lambda files: upload_gofile(files),
    "0x0": lambda files: upload_0x0(files),
    "tmpfiles": lambda files: upload_tmpfiles(files),
    "fileio": lambda files: upload_fileio(files),
    "catbox": lambda files: upload_catbox(files),
    "litterbox": lambda files: upload_litterbox(files),
}


def upload(paths: list[Path | str], provider: str = "gofile", **kwargs: Any) -> UploadResult:
    """Upload one or more files using the named provider."""
    provider = (provider or "gofile").lower().strip()
    if provider in {"0x0.st", "nullpointer", "null"}:
        provider = "0x0"
    if provider == "catbox.moe":
        provider = "catbox"
    if provider == "litterbox.catbox.moe":
        provider = "litterbox"
    if provider not in PROVIDERS:
        raise UploadError(f"Unknown provider {provider!r}. Choose from: {', '.join(PROVIDERS)}")
    files = [Path(p) for p in paths]
    timeout = int(kwargs.get("timeout", 180) or 180)
    if provider == "gofile":
        return upload_gofile(files, timeout=timeout)
    if provider == "0x0":
        return upload_0x0(files, timeout=timeout)
    if provider == "tmpfiles":
        return upload_tmpfiles(files, timeout=timeout)
    if provider == "fileio":
        return upload_fileio(files, timeout=timeout)
    if provider == "catbox":
        return upload_catbox(files, timeout=timeout)
    if provider == "litterbox":
        return upload_litterbox(files, timeout=timeout, duration=str(kwargs.get("duration", "24h") or "24h"))
    return _UPLOADERS[provider](files)  # pragma: no cover


__all__ = ["PROVIDERS", "UploadError", "UploadResult", "upload",
           "upload_gofile", "upload_0x0", "upload_tmpfiles", "upload_fileio",
           "upload_catbox", "upload_litterbox"]
