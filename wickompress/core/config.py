"""Persistent configuration and named compression presets.

Config lives in ``%USERPROFILE%\\.wickompress\\config.json`` by default and can
be relocated with the ``WICKOMPRESS_CONFIG`` environment variable.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .webhook import mask_destination

from .models import MODES, Preset
from .platforms import platform_presets
from .utils import parse_size

BUILTIN_PRESETS: dict[str, Preset] = {
    "discord": Preset(
        name="discord",
        # Discord's free tier is 20 MB (decimal) since August 2026.  We aim a
        # little under it so overhead can never push a file over the edge.
        target=parse_size("19.5MB"),
        mode="auto",
        description="Free Discord account (20 MB per file). Safe margin built in.",
        builtin=True,
    ),
    "discord-lossless": Preset(
        name="discord-lossless",
        target=parse_size("19.5MB"),
        mode="lossless",
        description="Discord free, but never degrade quality - report if it will not fit.",
        builtin=True,
    ),
    "nitro-basic": Preset(
        name="nitro-basic",
        target=parse_size("49MB"),
        mode="auto",
        description="Nitro Basic (50 MB per file).",
        builtin=True,
    ),
    "nitro": Preset(
        name="nitro",
        target=parse_size("980MB"),
        mode="auto",
        description="Full Nitro (1 GB per file).",
        builtin=True,
    ),
    "email": Preset(
        name="email",
        target=parse_size("24MB"),
        mode="auto",
        description="Common 25 MB email attachment limit.",
        builtin=True,
    ),
    "archive": Preset(
        name="archive",
        target=parse_size("0"),
        mode="lossless",
        description="No size target - lossless repack only.",
        builtin=True,
    ),
}

# Platform targets (Telegram, X, Slack, GitHub, ...) become built-in presets too.
# Existing hand-tuned entries above win where names overlap.
for _key, _platform_preset in platform_presets().items():
    BUILTIN_PRESETS.setdefault(_key, _platform_preset)


def config_path() -> Path:
    override = os.environ.get("WICKOMPRESS_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".wickompress" / "config.json"


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "default_preset": "discord",
        "default_mode": "auto",
        "presets": {},
        "ffmpeg_path": "",
        "output_dir": "",
        "webhook_url": "",
        "last_webhook_url": "",
        "theme": "dark",
        "output_template": "",
        "conflict_policy": "unique",
        "minimize_to_tray": False,
        "notifications": True,
        "default_platform": "discord",
        "jobs": 1,
        "destination_kind": "discord",
        "dry_run": False,
    }


# Keys that must never be printed unmasked by `config get`/`config list`.
SECRET_KEYS: set[str] = {
    "webhook_url", "last_webhook_url", "webhook_token", "telegram_token",
}


def load_config(*, path: Path | None = None) -> dict[str, Any]:
    path = path or config_path()
    config = _default_config()
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config.update(loaded)
        except (OSError, json.JSONDecodeError):
            # A broken config should never stop the tool from running.
            pass
    return config


def save_config(config: dict[str, Any], *, path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:  # best effort: restrict access where the OS honours POSIX-style modes
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - Windows/NTFS may ignore this
        pass
    return path


def masked_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return a copy safe to print: secret values are replaced with masks."""
    safe = dict(config)
    for key in SECRET_KEYS:
        value = safe.get(key)
        if value:
            safe[key] = mask_destination(str(value))
    return safe


def mask_value(key: str, value: str) -> str:
    """Mask a value if ``key`` is a known secret key."""
    return mask_destination(value) if key in SECRET_KEYS else value


def all_presets(config: dict[str, Any] | None = None) -> dict[str, Preset]:
    config = config if config is not None else load_config()
    presets = dict(BUILTIN_PRESETS)
    for name, raw in (config.get("presets") or {}).items():
        if not isinstance(raw, dict):
            continue
        try:
            presets[name] = Preset(
                name=name,
                target=parse_size(raw.get("target", 0)),
                mode=str(raw.get("mode", "auto")),
                description=str(raw.get("description", "")),
                strip_metadata=bool(raw.get("strip_metadata", False)),
                split=bool(raw.get("split", False)),
                builtin=False,
            )
        except (ValueError, TypeError):
            continue
    return presets


def get_preset(name: str, config: dict[str, Any] | None = None) -> Preset | None:
    return all_presets(config).get(name)


def resolve_target(
    *,
    target: str | int | None = None,
    preset: str | None = None,
    config: dict[str, Any] | None = None,
) -> int:
    """Resolve a target byte count from an explicit value or a preset name."""
    if target is not None:
        return parse_size(target)
    config = config if config is not None else load_config()
    name = preset or config.get("default_preset", "discord")
    found = get_preset(name, config)
    if found is None:
        raise ValueError(f"Unknown preset {name!r}")
    return found.target


def save_preset(
    name: str,
    *,
    target: str | int,
    mode: str = "auto",
    description: str = "",
    strip_metadata: bool = False,
    split: bool = False,
    config: dict[str, Any] | None = None,
) -> Path:
    if mode not in MODES:
        raise ValueError(f"Invalid mode {mode!r}; choose one of {', '.join(MODES)}")
    config = config if config is not None else load_config()
    config.setdefault("presets", {})[name] = {
        "target": parse_size(target),
        "mode": mode,
        "description": description,
        "strip_metadata": strip_metadata,
        "split": split,
    }
    return save_config(config)


def delete_preset(name: str, config: dict[str, Any] | None = None) -> Path:
    config = config if config is not None else load_config()
    config.get("presets", {}).pop(name, None)
    return save_config(config)
