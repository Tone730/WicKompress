"""Windows integration: PATH shim, Start Menu / Desktop / Send To shortcuts.

Everything this module creates is removed again by ``uninstall()``.  All changes
are opt-in and print a plan first unless ``yes=True``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parents[2]
LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
APPDATA = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
INSTALL_DIR = LOCAL / "WicKompress"
BIN_DIR = INSTALL_DIR / "bin"
CLI_SHIM = BIN_DIR / "wickompress.cmd"
SENDTO_SHIM = BIN_DIR / "wickompress-sendto.cmd"
START_MENU = APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "WicKompress.lnk"
SEND_TO = APPDATA / "Microsoft" / "Windows" / "SendTo" / "Compress with WicKompress.lnk"


def _python() -> Path:
    venv_python = APP_DIR / ".venv" / "Scripts" / "python.exe"
    return venv_python if venv_python.is_file() else Path(sys.executable)


def _pythonw() -> Path:
    candidate = _python().with_name("pythonw.exe")
    return candidate if candidate.is_file() else _python()


def desktop_paths() -> list[Path]:
    candidates = [Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"]
    return [p for p in candidates if p.is_dir()] or [candidates[0]]


def desktop_shortcuts() -> list[Path]:
    return [p / "WicKompress.lnk" for p in desktop_paths()]


def plan() -> dict[str, Any]:
    return {
        "app_dir": str(APP_DIR),
        "install_dir": str(INSTALL_DIR),
        "bin_dir": str(BIN_DIR),
        "cli_shim": str(CLI_SHIM),
        "sendto_shim": str(SENDTO_SHIM),
        "start_menu": str(START_MENU),
        "desktop": [str(p) for p in desktop_shortcuts()],
        "send_to": str(SEND_TO),
        "path_entry": str(BIN_DIR),
        "python": str(_python()),
    }


def is_installed() -> bool:
    return CLI_SHIM.is_file()


def _read_user_path() -> str:
    if sys.platform != "win32":
        return os.environ.get("PATH", "")
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, "Path")
            return str(value)
    except (OSError, FileNotFoundError):
        return os.environ.get("PATH", "")


def _write_user_path(value: str) -> None:
    if sys.platform != "win32":
        return
    import winreg  # type: ignore

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, value)
    # Tell running apps to refresh their environment block.
    try:
        import ctypes

        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", 0x0002, 3000, None
        )
    except Exception:
        pass


def _modify_path(remove: bool) -> str:
    entries = [p for p in _read_user_path().split(os.pathsep) if p]
    normalized = str(BIN_DIR).lower().rstrip("\\/")
    entries = [p for p in entries if p.lower().rstrip("\\/") != normalized]
    if not remove:
        entries.append(str(BIN_DIR))
    value = os.pathsep.join(entries)
    _write_user_path(value)
    return value


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _shortcut(path: Path, target: str, *, args: str = "", workdir: str = "", icon: str = "") -> bool:
    if sys.platform != "win32":
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "$ws = New-Object -ComObject WScript.Shell",
        f"$sc = $ws.CreateShortcut({_ps_quote(str(path))})",
        f"$sc.TargetPath = {_ps_quote(target)}",
        f"$sc.Arguments = {_ps_quote(args)}",
        f"$sc.WorkingDirectory = {_ps_quote(workdir or str(APP_DIR))}",
    ]
    if icon:
        lines.append(f"$sc.IconLocation = {_ps_quote(icon + ',0')}")
    lines.append("$sc.Save()")
    result = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "\n".join(lines)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def _write_shims() -> None:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    python = _python()
    CLI_SHIM.write_text(
        "@echo off\r\n"
        f'"{python}" -m wickompress %*\r\n',
        encoding="utf-8",
    )
    SENDTO_SHIM.write_text(
        "@echo off\r\n"
        f'cd /d "{APP_DIR}"\r\n'
        f'"{python}" -m wickompress compress %* -p discord\r\n'
        "echo.\r\n"
        "pause\r\n",
        encoding="utf-8",
    )


def install(*, yes: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Install PATH shim and shortcuts.  Safe to run twice."""
    actions = [
        f"Create {CLI_SHIM}",
        f"Create {SENDTO_SHIM}",
        f"Add {BIN_DIR} to your user PATH",
        f"Create Start Menu shortcut: {START_MENU}",
        *[f"Create Desktop shortcut: {p}" for p in desktop_shortcuts()],
        f"Create Send To shortcut: {SEND_TO}",
    ]
    report: dict[str, Any] = {"dry_run": dry_run, "actions": actions, "done": []}
    if dry_run:
        return report
    if not yes:
        print("WicKompress will make these changes:")
        for action in actions:
            print(f"  - {action}")
        if input("Proceed? [y/N] ").strip().lower() not in ("y", "yes"):
            report["cancelled"] = True
            return report

    _write_shims()
    report["done"].append("shims")
    _modify_path(remove=False)
    report["done"].append("path")
    gui_target = f'"{_pythonw()}"'
    _shortcut(START_MENU, gui_target, args="-m wickompress gui", icon=str(_python()))
    for path in desktop_shortcuts():
        _shortcut(path, gui_target, args="-m wickompress gui", icon=str(_python()))
    report["done"].append("shortcuts")
    _shortcut(SEND_TO, f'"{SENDTO_SHIM}"', icon=str(_python()))
    report["done"].append("sendto")
    return report


def uninstall(*, yes: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Remove everything :func:`install` created.  Leaves the project intact."""
    targets = [CLI_SHIM, SENDTO_SHIM, START_MENU, SEND_TO, *desktop_shortcuts()]
    report: dict[str, Any] = {"dry_run": dry_run, "actions": [f"Remove {p}" for p in targets], "done": []}
    if dry_run:
        return report
    if not yes:
        print("WicKompress will remove these items:")
        for target in targets:
            print(f"  - {target}")
        if input("Proceed? [y/N] ").strip().lower() not in ("y", "yes"):
            report["cancelled"] = True
            return report

    for target in targets:
        target.unlink(missing_ok=True)
    _modify_path(remove=True)
    report["done"].append("all")
    try:
        if BIN_DIR.is_dir() and not any(BIN_DIR.iterdir()):
            BIN_DIR.rmdir()
    except OSError:
        pass
    return report
