"""Send compressed files to a chat destination via ``urllib.request`` only.

Discord is the primary target, but the same low-level multipart code powers
Slack incoming webhooks and Telegram bot uploads.  URLs and tokens are secrets:
:func:`mask_destination` masks every supported form and nothing here writes a
credential to reports or history.
"""

from __future__ import annotations

import json
import mimetypes
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

MAX_DISCORD_FILES = 10
DESTINATION_KINDS = ("discord", "slack", "telegram")


class WebhookError(RuntimeError):
    """Raised when a webhook request fails."""


def mask_webhook(url: str) -> str:
    """Return a log-safe version of a Discord webhook URL."""
    return re.sub(r"(/webhooks/[^/]+/)([^/?]+)", r"\1***", str(url))


def mask_destination(url: str) -> str:
    """Mask a Discord / Slack / Telegram credential in any string."""
    value = str(url)
    if "discord" in value and "/webhooks/" in value:
        return mask_webhook(value)
    # Slack incoming webhook: .../services/T.../B.../<secret>
    value = re.sub(r"(hooks\.slack\.com/services/[^/]+/[^/]+/)([^/?]+)", r"\1***", value)
    # Telegram bot token: bot<digits>:<secret>
    value = re.sub(r"(telegram\.org/bot)([^/:]+:)([^/?]+)", r"\1\2***", value)
    # A bare Telegram token (digits:secret)
    value = re.sub(r"(?<![\w/])(\d{6,}:)([A-Za-z0-9_-]{20,})", r"\1***", value)
    return value


def is_webhook_url(value: str) -> bool:
    return bool(re.search(r"discord(?:app)?\.com/api/webhooks/\d+/[^/]+", value or ""))


def destination_kind(value: str) -> str:
    """Best-effort detection of a destination type from a URL/token."""
    value = value or ""
    if is_webhook_url(value):
        return "discord"
    if "hooks.slack.com" in value:
        return "slack"
    if "api.telegram.org" in value or re.match(r"^\d{6,}:[A-Za-z0-9_-]{20,}$", value.strip()):
        return "telegram"
    return "discord"


def _build_multipart(
    files: list[Path],
    *,
    content: str | None = None,
    username: str | None = None,
    avatar_url: str | None = None,
    field_name: str = "files[{index}]",
    extra_fields: dict[str, str] | None = None,
    use_filenames: bool = False,
) -> tuple[bytes, str]:
    boundary = "----WicKompress" + uuid.uuid4().hex
    payload: dict[str, Any] = {}
    if content:
        payload["content"] = content
        payload["text"] = content
    if username:
        payload["username"] = username
    if avatar_url:
        payload["avatar_url"] = avatar_url
    for key, value in (extra_fields or {}).items():
        payload[key] = value

    attachments = []
    file_parts: list[bytes] = []
    for index, path in enumerate(files):
        token = f"wk_{index}_{uuid.uuid4().hex[:8]}"
        filename = path.name if use_filenames else token
        attachments.append({"id": index, "filename": filename})
        data = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        name = field_name.format(index=index)
        file_parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {mime}\r\n\r\n"
            ).encode("utf-8")
            + data
            + b"\r\n"
        )
    payload["attachments"] = attachments

    chunks: list[bytes] = []
    chunks.append(
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="payload_json"\r\n'
            "Content-Type: application/json\r\n\r\n"
            + json.dumps(payload, ensure_ascii=False)
            + "\r\n"
        ).encode("utf-8")
    )
    chunks.extend(file_parts)
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), boundary


def _post(url: str, body: bytes, boundary: str, *, timeout: int, max_retries: int) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "WicKompress/0.1",
        },
    )
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                if not raw:
                    return {"ok": True, "status": response.status}
                parsed = json.loads(raw.decode("utf-8", "replace"))
                parsed["ok"] = True
                return parsed
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            if exc.code == 429 and attempt < max_retries:
                try:
                    delay = float(json.loads(raw).get("retry_after", 1))
                except (ValueError, AttributeError):
                    delay = 1.0
                time.sleep(min(delay, 30) + 0.2)
                continue
            try:
                detail = json.loads(raw)
                message = detail.get("message", raw[:200])
            except (ValueError, AttributeError):
                message = raw[:200]
            raise WebhookError(f"Webhook failed ({exc.code}): {message}") from exc
        except urllib.error.URLError as exc:
            if attempt < max_retries:
                time.sleep(1 + attempt)
                continue
            raise WebhookError(f"Webhook request failed: {exc.reason}") from exc
    raise WebhookError("Webhook request exhausted retries")  # pragma: no cover


def send_webhook(
    url: str,
    files: list[Path | str],
    *,
    content: str | None = None,
    username: str | None = None,
    avatar_url: str | None = None,
    timeout: int = 60,
    max_retries: int = 3,
) -> dict[str, Any]:
    """POST files to a Discord webhook and return the parsed response."""
    paths = [Path(p) for p in files]
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(str(path))
    if len(paths) > MAX_DISCORD_FILES:
        raise WebhookError(f"Discord allows at most {MAX_DISCORD_FILES} files per message")
    body, boundary = _build_multipart(
        paths, content=content, username=username, avatar_url=avatar_url
    )
    return _post(url, body, boundary, timeout=timeout, max_retries=max_retries)


def send_slack(
    url: str,
    files: list[Path | str],
    *,
    content: str | None = None,
    username: str | None = None,
    timeout: int = 60,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Send files/message to a Slack incoming webhook (best effort)."""
    paths = [Path(p) for p in files]
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(str(path))
    if not paths:
        payload = json.dumps({"text": content or ""}).encode("utf-8")
        request = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "WicKompress/0.1"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return {"ok": True, "status": response.status}
        except urllib.error.HTTPError as exc:  # pragma: no cover - network
            raise WebhookError(f"Slack failed ({exc.code})") from exc
        except urllib.error.URLError as exc:  # pragma: no cover - network
            raise WebhookError(f"Slack request failed: {exc.reason}") from exc

    last: dict[str, Any] = {}
    for path in paths:  # Slack accepts one file per incoming-webhook request
        body, boundary = _build_multipart(
            [path], content=content, username=username,
            extra_fields={"title": path.name}, use_filenames=True,
        )
        last = _post(url, body, boundary, timeout=timeout, max_retries=max_retries)
    return last


def send_telegram(
    token: str,
    chat_id: str,
    files: list[Path | str],
    *,
    content: str | None = None,
    timeout: int = 60,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Send documents (or a text message) through a Telegram bot."""
    base = f"https://api.telegram.org/bot{token.strip()}"
    paths = [Path(p) for p in files]
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(str(path))
    if not paths:
        url = f"{base}/sendMessage?" + urllib.parse.urlencode(
            {"chat_id": chat_id, "text": content or "(WicKompress)"}
        )
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except urllib.error.URLError as exc:  # pragma: no cover - network
            raise WebhookError(f"Telegram request failed: {exc.reason}") from exc

    last: dict[str, Any] = {}
    for path in paths:
        body, boundary = _build_multipart(
            [path], content=None, use_filenames=True,
            extra_fields={"chat_id": chat_id, "caption": content or path.name},
        )
        last = _post(f"{base}/sendDocument", body, boundary,
                     timeout=timeout, max_retries=max_retries)
    return last


def send_to_destination(
    kind: str,
    target: str,
    files: list[Path | str],
    *,
    content: str | None = None,
    username: str | None = None,
    chat_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch to a Discord, Slack or Telegram destination."""
    kind = (kind or "discord").lower()
    if kind == "discord":
        return send_webhook(target, files, content=content, username=username)
    if kind == "slack":
        return send_slack(target, files, content=content, username=username)
    if kind == "telegram":
        if not chat_id:
            raise WebhookError("Telegram needs --chat-id")
        return send_telegram(target, chat_id, files, content=content)
    raise WebhookError(f"Unknown destination kind {kind!r}; choose from {', '.join(DESTINATION_KINDS)}")


__all__ = [
    "WebhookError", "DESTINATION_KINDS", "mask_webhook", "mask_destination",
    "is_webhook_url", "destination_kind", "send_webhook", "send_slack",
    "send_telegram", "send_to_destination",
]
