"""Application directories, portable mode and Store-Python detection.

Layout (Section 4.8 of the design):

* config (settings.json, presets/*.json, history.db, integration.json):
  ``%APPDATA%\\OfflineConverter\\``
* logs, cache: ``%LOCALAPPDATA%\\OfflineConverter\\{logs,cache}\\``
* temp: ``%LOCALAPPDATA%\\OfflineConverter\\tmp\\``, but ``%TEMP%\\OfflineConverter\\tmp\\``
  under the Store interpreter, whose AppData writes other processes cannot see
  (see :func:`temp_dir`)
* portable mode: everything under ``<exe dir>\\data\\{config,logs,cache,tmp}``
  when ``portable.txt`` sits next to the executable (frozen) or next to
  ``pyproject.toml`` while ``OFFCONV_PORTABLE=1``.

Tests (and the ``settings_path`` fixture) call :func:`set_override_root` so
that every directory lives under a temporary folder.
"""
from __future__ import annotations

import os
import random
import shutil
import string
import sys
import tempfile
import time
from pathlib import Path

APP_DIR_NAME = "OfflineConverter"
SESSION_PREFIX = "session-"

_override_root: Path | None = None


# --------------------------------------------------------------------------- #
# Overrides and environment
# --------------------------------------------------------------------------- #

def set_override_root(root: Path | None) -> None:
    """Route every directory under *root* (``None`` restores the defaults)."""
    global _override_root
    _override_root = Path(root).resolve() if root is not None else None


def override_root() -> Path | None:
    """The active override root, if any."""
    return _override_root


def is_frozen() -> bool:
    """True when running from a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False)) or os.environ.get("OFFCONV_FROZEN") == "1"


def exe_dir() -> Path:
    """Directory of the executable (frozen) or of the repository checkout (source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    root = repo_root()
    return root if root is not None else Path(sys.executable).resolve().parent


def repo_root() -> Path | None:
    """The source checkout root (the folder holding ``pyproject.toml``), or ``None`` when frozen/installed."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return None


def is_portable() -> bool:
    """Portable mode: ``portable.txt`` next to the exe (frozen), or next to ``pyproject.toml``
    when ``OFFCONV_PORTABLE=1``.
    """
    if getattr(sys, "frozen", False):
        return (Path(sys.executable).resolve().parent / "portable.txt").is_file()
    if os.environ.get("OFFCONV_PORTABLE") == "1":
        root = repo_root()
        return root is not None and (root / "portable.txt").is_file()
    return False


def is_store_python(executable: str | None = None) -> bool:
    """True when the interpreter (or the venv's base interpreter) is the Microsoft Store Python."""
    exe = executable if executable is not None else sys.executable
    if "WindowsApps" in exe:
        return True
    cfg = Path(exe).resolve().parent.parent / "pyvenv.cfg"
    if not cfg.is_file():
        cfg = Path(exe).resolve().parent / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "home" and "WindowsApps" in value:
                return True
    except OSError:
        pass
    return False


def _env_dir(name: str, fallback: str) -> Path:
    value = os.environ.get(name)
    if value:
        return Path(value)
    return Path.home() / fallback


# --------------------------------------------------------------------------- #
# Directories
# --------------------------------------------------------------------------- #

def config_dir() -> Path:
    """``%APPDATA%\\OfflineConverter`` (or the portable/override equivalent)."""
    if _override_root is not None:
        return _override_root / "config"
    if is_portable():
        return exe_dir() / "data" / "config"
    return _env_dir("APPDATA", "AppData/Roaming") / APP_DIR_NAME


def _local_dir(sub: str) -> Path:
    if _override_root is not None:
        return _override_root / sub
    if is_portable():
        return exe_dir() / "data" / sub
    return _env_dir("LOCALAPPDATA", "AppData/Local") / APP_DIR_NAME / sub


def logs_dir() -> Path:
    """Directory for ``offconv.log`` and its rotations."""
    return _local_dir("logs")


def cache_dir() -> Path:
    """Probe cache, comtypes generated files, orphan Office PID records."""
    return _local_dir("cache")


def temp_dir() -> Path:
    """Parent of the per-session temp directories.

    Scratch files here are handed to *other* processes - most importantly the Office COM servers,
    which the COM service starts outside our process tree.  Under the Microsoft Store interpreter
    every write below ``%APPDATA%`` / ``%LOCALAPPDATA%\\<app>`` is redirected into the package's
    private ``LocalCache``, so Office looks at the real path, finds nothing and fails with
    "Sorry, we couldn't find ...".  ``%TEMP%`` is *not* redirected (verified), so the session
    scratch moves there whenever the interpreter is redirected.  An explicit override and portable
    mode always win, and the frozen application is never redirected.
    """
    if _override_root is not None or is_portable():
        return _local_dir("tmp")
    if writes_are_redirected():
        return Path(tempfile.gettempdir()) / APP_DIR_NAME / "tmp"
    return _local_dir("tmp")


def writes_are_redirected() -> bool:
    """True when this interpreter's ``%APPDATA%``/``%LOCALAPPDATA%`` writes are virtualized.

    That is the case for the Microsoft Store Python (and venvs built from it) unless the
    application is frozen, which is when the redirection stops applying.
    """
    if getattr(sys, "frozen", False):
        return False
    return is_store_python()


def settings_file() -> Path:
    """``settings.json``."""
    return config_dir() / "settings.json"


def presets_dir() -> Path:
    """User presets ``presets/<id>.json``."""
    return config_dir() / "presets"


def history_db() -> Path:
    """``history.db`` (sqlite)."""
    return config_dir() / "history.db"


def integration_file() -> Path:
    """Record of the shell integrations installed by this user."""
    return config_dir() / "integration.json"


def legacy_settings_file() -> Path:
    """The v1 settings file (``~/.converter_settings.json``) imported on first run."""
    return Path.home() / ".converter_settings.json"


def ensure_dirs() -> None:
    """Create config/logs/cache/temp directories (idempotent)."""
    for d in (config_dir(), logs_dir(), cache_dir(), temp_dir(), presets_dir()):
        d.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- #
# Session temp
# --------------------------------------------------------------------------- #

def new_session_temp() -> Path:
    """Create ``<tmp>/session-<pid>-<rand>/`` and return it."""
    temp_dir().mkdir(parents=True, exist_ok=True)
    rand = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    path = temp_dir() / f"{SESSION_PREFIX}{os.getpid()}-{rand}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def sweep_stale_sessions(max_age_s: float = 24 * 3600) -> int:
    """Delete ``session-*`` folders whose process is gone or which are older than *max_age_s*."""
    root = temp_dir()
    if not root.is_dir():
        return 0
    removed = 0
    now = time.time()
    for entry in root.iterdir():
        if not entry.is_dir() or not entry.name.startswith(SESSION_PREFIX):
            continue
        try:
            pid = int(entry.name[len(SESSION_PREFIX):].split("-", 1)[0])
        except ValueError:
            pid = -1
        if pid == os.getpid():
            continue
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        alive = _pid_alive(pid) if pid > 0 else False
        if age > max_age_s or not alive:
            shutil.rmtree(long_path(entry), ignore_errors=True)
            removed += 1
    return removed


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# Path helpers
# --------------------------------------------------------------------------- #

LONG_PATH_PREFIX = "\\\\?\\"


def long_path(path: os.PathLike[str] | str) -> str:
    """Return *path* as an absolute string with the ``\\\\?\\`` prefix on Windows (for > 260-char paths)."""
    text = os.fspath(path)
    if os.name != "nt" or text.startswith(LONG_PATH_PREFIX):
        return text
    # os.path.abspath, not Path.resolve: this must stay purely lexical (no symlink resolution,
    # no filesystem access) so it can be applied to paths that do not exist yet.
    text = os.path.abspath(text)  # noqa: PTH100
    if text.startswith("\\\\"):
        return LONG_PATH_PREFIX + "UNC\\" + text[2:]
    return LONG_PATH_PREFIX + text


def strip_long_prefix(path: os.PathLike[str] | str) -> str:
    """Inverse of :func:`long_path` for display purposes."""
    text = os.fspath(path)
    if text.startswith(LONG_PATH_PREFIX + "UNC\\"):
        return "\\\\" + text[len(LONG_PATH_PREFIX) + 4:]
    if text.startswith(LONG_PATH_PREFIX):
        return text[len(LONG_PATH_PREFIX):]
    return text


def fs_path(path: os.PathLike[str] | str) -> str:
    """A string safe for ``os``/``shutil`` calls: prefixed only when the path is long."""
    text = os.fspath(path)
    if os.name == "nt" and len(text) >= 248 and not text.startswith(LONG_PATH_PREFIX):
        return long_path(text)
    return text


def is_ascii(path: os.PathLike[str] | str) -> bool:
    """True when the path contains only ASCII characters."""
    return os.fspath(path).isascii()
