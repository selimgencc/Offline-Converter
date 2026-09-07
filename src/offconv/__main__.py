"""``python -m offconv [files] [--preset X]`` launches the GUI.

The GUI package is imported lazily so that the core can be used (and tested)
in environments where PySide6 or the GUI package itself is not present.
"""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    """Start the GUI; return the process exit code (2 when the GUI package is absent)."""
    try:
        from offconv.gui.app import main as gui_main
    except ImportError:
        from offconv.i18n import t

        print(t("main.no_gui"))
        return 2
    return int(gui_main(argv) or 0)


if __name__ == "__main__":
    sys.exit(main())
