"""Optional strategy plugins.

WicKompress discovers extra compression strategies from two places:

1. ``~/.wickompress/plugins/*.py`` (override with ``WICKOMPRESS_PLUGINS``), and
2. installed Python packages advertising the ``wickompress.strategies`` entry
   point group.

A plugin module may expose any of:

* ``STRATEGIES`` - an iterable of :class:`~wickompress.core.strategies.base.Strategy`
  instances or classes;
* ``register()`` - a callable returning the same;
* module-level ``Strategy`` subclasses (auto-detected).

Loading is best-effort: a broken plugin is skipped and reported via
:mod:`wickompress.core.diagnostics`, never crashing the tool.
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from . import diagnostics
from .strategies.base import Strategy

_ENTRY_GROUP = "wickompress.strategies"
_CACHE: list[Strategy] | None = None
_REPORT: list["PluginInfo"] | None = None


@dataclass
class PluginInfo:
    """A discovery attempt, successful or not."""

    source: str
    name: str
    status: str  # "loaded", "no strategies", "error"
    strategies: list[str]
    error: str = ""
    description: str = ""
    version: str = ""
    author: str = ""
    settings: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        data = {
            "source": self.source,
            "name": self.name,
            "status": self.status,
            "strategies": self.strategies,
            "error": self.error,
            "description": self.description,
            "version": self.version,
            "author": self.author,
        }
        if self.settings is not None:
            data["settings"] = self.settings
        return data


def plugin_dir() -> Path:
    override = os.environ.get("WICKOMPRESS_PLUGINS")
    return Path(override).expanduser() if override else Path.home() / ".wickompress" / "plugins"


def _coerce(items: Any, source: str) -> list[Strategy]:
    result: list[Strategy] = []
    for item in items or ():
        try:
            if inspect.isclass(item) and issubclass(item, Strategy):
                instance = item()
            elif isinstance(item, Strategy):
                instance = item
            else:
                continue
            result.append(instance)
        except Exception as exc:  # pragma: no cover - defensive
            diagnostics.warning(f"plugin {source}: cannot instantiate {item!r}: {exc}")
    return result


def _from_module(module: ModuleType, source: str) -> list[Strategy]:
    found: list[Strategy] = []
    explicit = getattr(module, "STRATEGIES", None)
    if explicit is not None:
        found.extend(_coerce(explicit, source))
    register = getattr(module, "register", None)
    if callable(register):
        try:
            found.extend(_coerce(register(), source))
        except Exception as exc:
            diagnostics.warning(f"plugin {source}: register() failed: {exc}")
    if not found:
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if obj is not Strategy and issubclass(obj, Strategy) and obj.__module__ == module.__name__:
                found.extend(_coerce([obj], source))
    return found


def _module_metadata(module: ModuleType) -> dict[str, Any]:
    settings = getattr(module, "SETTINGS", None)
    if settings is not None and not isinstance(settings, dict):
        settings = None
    return {
        "description": str(getattr(module, "DESCRIPTION", getattr(module, "__doc__", "") or "")).strip(),
        "version": str(getattr(module, "VERSION", getattr(module, "__version__", "") or "")).strip(),
        "author": str(getattr(module, "AUTHOR", "") or "").strip(),
        "settings": settings,
    }


def _load_file(path: Path) -> tuple[list[Strategy], str, dict[str, Any]]:
    name = path.stem
    spec = importlib.util.spec_from_file_location(f"wickompress_plugin_{name}", path)
    if spec is None or spec.loader is None:
        return [], "error: cannot create import spec", {}
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        return [], f"error: {type(exc).__name__}: {exc}", {}
    return _from_module(module, str(path)), "ok", _module_metadata(module)


def _load_entry_points() -> list[tuple[str, list[Strategy], str, dict[str, Any]]]:
    loaded: list[tuple[str, list[Strategy], str, dict[str, Any]]] = []
    try:
        from importlib.metadata import entry_points  # type: ignore

        try:
            eps = entry_points(group=_ENTRY_GROUP)  # type: ignore[call-arg]
        except TypeError:  # pragma: no cover - older Python
            eps = entry_points().get(_ENTRY_GROUP, [])  # type: ignore[union-attr]
        for ep in eps:
            try:
                module = ep.load()
            except Exception as exc:
                loaded.append((ep.name, [], f"error: {type(exc).__name__}: {exc}", {}))
                continue
            if inspect.ismodule(module):
                strategies = _from_module(module, ep.name)
                meta = _module_metadata(module)
            else:
                strategies = _coerce([module], ep.name)
                meta = {}
            loaded.append((ep.name, strategies, "ok", meta))
    except Exception as exc:  # pragma: no cover
        diagnostics.debug(f"entry point discovery failed: {exc}")
    return loaded


def discover(*, refresh: bool = False) -> list[Strategy]:
    """Return all discovered plugin strategies (cached unless ``refresh``)."""
    global _CACHE, _REPORT
    if _CACHE is not None and not refresh:
        return list(_CACHE)

    strategies: list[Strategy] = []
    report: list[PluginInfo] = []

    directory = plugin_dir()
    if directory.is_dir():
        for path in sorted(directory.glob("*.py")):
            found, status, meta = _load_file(path)
            strategies.extend(found)
            report.append(PluginInfo(
                source=str(path), name=path.stem,
                status="loaded" if found else ("error" if status.startswith("error") else "no strategies"),
                strategies=[s.name for s in found],
                error="" if status == "ok" else status,
                description=str(meta.get("description", "")),
                version=str(meta.get("version", "")),
                author=str(meta.get("author", "")),
                settings=meta.get("settings"),
            ))

    for name, found, status, meta in _load_entry_points():
        strategies.extend(found)
        report.append(PluginInfo(
            source=f"entry point: {name}", name=name,
            status="loaded" if found else ("error" if status.startswith("error") else "no strategies"),
            strategies=[s.name for s in found],
            error="" if status == "ok" else status,
            description=str(meta.get("description", "")),
            version=str(meta.get("version", "")),
            author=str(meta.get("author", "")),
            settings=meta.get("settings"),
        ))

    _CACHE = strategies
    _REPORT = report
    for item in report:
        if item.status == "error":
            diagnostics.warning(f"plugin {item.name}: {item.error}", event="plugin", path=item.source)
        else:
            diagnostics.info(f"plugin {item.name}: {item.status}", event="plugin", path=item.source)
    return list(strategies)


def plugin_report() -> list[PluginInfo]:
    """Return the last discovery report (triggers discovery if needed)."""
    if _REPORT is None:
        discover()
    return list(_REPORT or [])


def render_report(report: list[PluginInfo] | None = None, *, verbose: bool = False) -> str:
    """Human-readable plugin listing."""
    report = report if report is not None else plugin_report()
    if not report:
        return "No plugins found. Drop a .py file in " + str(plugin_dir())
    lines = [f"Plugin directory: {plugin_dir()}", ""]
    for item in report:
        status = item.status.upper()
        meta = []
        if item.version:
            meta.append(f"v{item.version}")
        if item.author:
            meta.append(f"by {item.author}")
        suffix = f"  [{' | '.join(meta)}]" if meta else ""
        lines.append(f"{status:13} {item.name}{suffix}  ({item.source})")
        if item.description:
            first = item.description.splitlines()[0].strip()
            if first:
                lines.append(f"              {first}")
        if item.strategies:
            lines.append(f"              strategies: {', '.join(item.strategies)}")
        if verbose and item.settings:
            lines.append(f"              settings: {', '.join(sorted(item.settings))}")
        if item.error:
            lines.append(f"              {item.error}")
    return "\n".join(lines)


def scaffold_plugin(name: str, *, directory: Path | None = None, force: bool = False) -> Path:
    """Create a starter plugin module in the plugin directory."""
    safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name.strip()).strip("_")
    if not safe:
        raise ValueError("Plugin name must contain letters or digits")
    dest_dir = directory or plugin_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"{safe}.py"
    if path.exists() and not force:
        raise FileExistsError(str(path))
    class_name = "".join(part.capitalize() for part in safe.split("_") if part) + "Strategy"
    # Use a forward-slashed path in the docstring so Windows paths never create
    # invalid escape sequences like "\U" inside the generated Python source.
    plugin_location = dest_dir.as_posix()
    template = f'''"""WicKompress strategy plugin: {safe}.

Drop this file in {plugin_location} and run `wickompress plugins` to verify it loads.
"""

from __future__ import annotations

from pathlib import Path

from wickompress.core.models import Candidate, FileContext
from wickompress.core.strategies.base import Strategy

DESCRIPTION = "Example {safe} strategy plugin"
VERSION = "0.1.0"
AUTHOR = ""
# Optional: declare configurable settings your plugin understands.
SETTINGS = {{
    "enabled": True,
}}


class {class_name}(Strategy):
    name = "{safe}"
    categories = ("text", "binary")  # adjust to the file categories you support

    def run(self, ctx: FileContext, *, target: int, mode: str, workdir: Path,
            strip_metadata: bool = False) -> list[Candidate]:
        # Return a list of Candidate outputs, or [] if nothing applies.
        # Example (no-op): read the file and emit nothing.
        return []


STRATEGIES = [{class_name}()]
'''
    path.write_text(template, encoding="utf-8")
    return path


def read_plugin_settings(name: str) -> dict[str, Any]:
    """Return saved settings for a plugin from config storage."""
    settings_dir = plugin_dir().parent / "plugin-settings"
    path = settings_dir / f"{name}.json"
    if not path.exists():
        return {}
    try:
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_plugin_settings(name: str, settings: dict[str, Any]) -> Path:
    settings_dir = plugin_dir().parent / "plugin-settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    path = settings_dir / f"{name}.json"
    import json

    path.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def clear_cache() -> None:
    global _CACHE, _REPORT
    _CACHE = None
    _REPORT = None


__all__ = [
    "Strategy", "PluginInfo", "plugin_dir", "discover", "plugin_report",
    "render_report", "scaffold_plugin", "read_plugin_settings", "write_plugin_settings",
    "clear_cache",
]
