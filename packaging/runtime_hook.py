"""PyInstaller runtime hook - runs inside the frozen process before any user code.

Three jobs (Section 8.3):

1. ``OFFCONV_FROZEN=1`` so that :func:`offconv.paths.is_frozen` is true even for a
   child process that inherits the environment but is not itself frozen.
2. Point ``comtypes`` at a writable cache directory.  ``_internal`` is read-only
   in a normal installation (``%LOCALAPPDATA%\\Programs\\OfflineConverter``), and
   comtypes writes generated interface modules next to its own package unless it
   is told otherwise.  ``offconv.backends.office`` uses late binding, so nothing
   should be generated at all - this only guarantees that an accidental
   ``GetModule`` call cannot crash on a read-only folder.
3. ``QT_ENABLE_HIGHDPI_SCALING=1``, matching the manifest's PerMonitorV2 setting.

Everything here is defensive: a failure must never stop the application from
starting, so each step is wrapped and swallowed.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "OfflineConverter"


def _cache_root() -> Path:
    """``%LOCALAPPDATA%\\OfflineConverter\\cache`` - or the portable folder next to the exe."""
    exe_dir = Path(sys.executable).resolve().parent
    if (exe_dir / "portable.txt").is_file():
        return exe_dir / "data" / "cache"
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / APP_DIR_NAME / "cache"


def _configure_comtypes(cache_root: Path) -> None:
    gen_dir = cache_root / "comtypes_gen"
    gen_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("COMTYPES_GEN_DIR", str(gen_dir))
    import comtypes.client

    comtypes.client.gen_dir = str(gen_dir)
    if str(gen_dir) not in sys.path:
        sys.path.insert(0, str(gen_dir))


def main() -> None:
    os.environ["OFFCONV_FROZEN"] = "1"
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

    try:
        cache_root = _cache_root()
    except Exception:
        return
    try:
        _configure_comtypes(cache_root)
    except Exception:
        pass


main()
