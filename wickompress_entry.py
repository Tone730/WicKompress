"""Portable entry point used by the PyInstaller build.

No arguments -> launch the desktop GUI.  With arguments -> run the CLI, which
makes the single executable useful for both mouse and script users.
"""

from __future__ import annotations

import sys


def main() -> int:
    from wickompress.cli import main as cli_main

    if len(sys.argv) > 1:
        return cli_main()
    from wickompress.gui.app import launch

    launch()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
