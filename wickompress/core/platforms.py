"""Real-world upload limits for popular platforms.

Each platform exposes a *safe* default target (a little under the advertised
limit) plus optional per-category limits, so an image sent to X/Twitter is held
to the photo limit while a video gets the much larger video allowance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Preset
from .utils import human_size, parse_size


@dataclass(frozen=True)
class Platform:
    key: str
    label: str
    limit: int
    target: int
    group: str
    note: str
    media_limits: dict[str, int] = field(default_factory=dict)

    def safe_target(self, category: str | None = None) -> int:
        """Return the target for a given file category, if one is defined."""
        if category and category in self.media_limits:
            return self.media_limits[category]
        return self.target

    def limit_for(self, category: str | None = None) -> int:
        return self.media_limits.get(category or "", self.limit)

    def as_preset(self) -> Preset:
        return Preset(
            name=self.key,
            target=self.target,
            mode="auto",
            description=f"{self.label}: {self.note}",
            builtin=True,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "limit": self.limit,
            "target": self.target,
            "group": self.group,
            "note": self.note,
            "media_limits": dict(self.media_limits),
        }


def _p(
    key: str,
    label: str,
    advertised: str,
    safe: str,
    group: str,
    note: str,
    media: dict[str, str] | None = None,
) -> Platform:
    return Platform(
        key=key,
        label=label,
        limit=parse_size(advertised),
        target=parse_size(safe),
        group=group,
        note=note,
        media_limits={k: parse_size(v) for k, v in (media or {}).items()},
    )


PLATFORMS: dict[str, Platform] = {
    p.key: p
    for p in (
        _p("discord", "Discord (free)", "20MB", "19.5MB", "chat",
           "20 MB per file. Safe margin for form-data overhead."),
        _p("nitro-basic", "Discord Nitro Basic", "50MB", "49MB", "chat",
           "50 MB per file on Nitro Basic."),
        _p("nitro", "Discord Nitro", "1GB", "980MB", "chat",
           "1 GB per file with full Nitro."),
        _p("telegram", "Telegram", "2GB", "1.9GB", "chat",
           "2 GB per file; 4 GB with Premium."),
        _p("telegram-premium", "Telegram Premium", "4GB", "3.8GB", "chat",
           "4 GB per file for Premium accounts."),
        _p("whatsapp", "WhatsApp", "2GB", "1.9GB", "chat",
           "2 GB per attachment on current clients."),
        _p("signal", "Signal", "100MB", "95MB", "chat",
           "100 MB per attachment."),
        _p("slack", "Slack", "1GB", "980MB", "work",
           "1 GB per file upload."),
        _p("teams", "Microsoft Teams", "1GB", "980MB", "work",
           "1 GB per file in a chat or channel."),
        _p("x-image", "X / Twitter (image)", "5MB", "4.8MB", "social",
           "5 MB image limit.", {"image": "4.8MB"}),
        _p("x-gif", "X / Twitter (GIF)", "15MB", "14MB", "social",
           "15 MB animated GIF limit.", {"image": "14MB"}),
        _p("x-video", "X / Twitter (video)", "512MB", "500MB", "social",
           "512 MB video limit.", {"video": "500MB"}),
        _p("instagram", "Instagram", "100MB", "95MB", "social",
           "100 MB feed video limit.",
           {"video": "95MB", "image": "8MB"}),
        _p("mastodon", "Mastodon", "40MB", "38MB", "social",
           "Common 40 MB media limit (instances vary)."),
        _p("linkedin", "LinkedIn", "100MB", "95MB", "work",
           "100 MB per document or media upload."),
        _p("email", "Email attachment", "25MB", "24MB", "email",
           "Common 25 MB mailbox attachment limit."),
        _p("gmail", "Gmail", "25MB", "24MB", "email",
           "25 MB inline attachment limit; larger files use Drive links."),
        _p("outlook", "Outlook / Microsoft 365", "20MB", "19MB", "email",
           "20 MB message size allowance."),
        _p("github", "GitHub", "100MB", "95MB", "dev",
           "100 MB hard repository file limit."),
        _p("imessage", "iMessage", "100MB", "95MB", "chat",
           "Conservative limit for reliable delivery."),
    )
}


def all_platforms() -> dict[str, Platform]:
    return dict(PLATFORMS)


def get_platform(key: str) -> Platform | None:
    return PLATFORMS.get(key)


def platform_presets() -> dict[str, Preset]:
    return {key: platform.as_preset() for key, platform in PLATFORMS.items()}


def check_file(path: Path | str, platform: Platform, category: str | None = None) -> tuple[bool, str]:
    """Check whether a file fits a platform.  Returns ``(ok, message)``."""
    path = Path(path)
    if not path.is_file():
        return False, f"Not a file: {path}"
    size = path.stat().st_size
    category = category or ""
    limit = platform.limit_for(category or None)
    target = platform.safe_target(category or None)
    if size <= target:
        return True, f"Fits {platform.label} with {human_size(target - size)} to spare."
    if size <= limit:
        return False, (
            f"Under the {human_size(limit)} hard limit, but above the "
            f"{human_size(target)} safe target - compress for headroom."
        )
    return False, f"Too large for {platform.label}: {human_size(size)} > {human_size(limit)} limit."


__all__ = [
    "Platform", "PLATFORMS", "all_platforms", "get_platform",
    "platform_presets", "check_file",
]
