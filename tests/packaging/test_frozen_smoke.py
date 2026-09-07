"""Smoke tests for the frozen build produced by ``packaging/build.ps1``.

The whole module is skipped unless ``OFFCONV_FROZEN_DIST`` points at a
``dist/OfflineConverter`` folder that actually holds the two executables, so a
normal ``pytest tests`` run on a checkout without a build stays green::

    $env:OFFCONV_FROZEN_DIST = "C:\\...\\Offline-Converter\\dist\\OfflineConverter"
    .venv\\Scripts\\python -m pytest tests/packaging -q

What is asserted:

* ``offconv.exe doctor`` exits 0 and reports a frozen, non-portable interpreter;
* ``offconv.exe self-test --quick`` exits 0 and leaves converted files behind;
* the frozen process is *not* subject to the Store-Python AppData redirection -
  it reads and writes ``%APPDATA%\\OfflineConverter`` at the real path, where
  another process can see the result (Section 4.8);
* ``OfflineConverter.exe`` opens its window and exits cleanly when it is closed.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import pytest

DIST_ENV = "OFFCONV_FROZEN_DIST"
#: How long the GUI may take to put its main window on screen.
WINDOW_TIMEOUT_S = 40.0
#: How long the GUI may take to shut down after WM_CLOSE.
CLOSE_TIMEOUT_S = 40.0


def _dist_dir() -> Path | None:
    raw = os.environ.get(DIST_ENV, "").strip('"')
    if not raw:
        return None
    path = Path(raw)
    if not (path / "offconv.exe").is_file() or not (path / "OfflineConverter.exe").is_file():
        return None
    return path


pytestmark = [
    pytest.mark.timeout(600),
    pytest.mark.skipif(sys.platform != "win32", reason="the frozen build is Windows-only"),
    pytest.mark.skipif(
        _dist_dir() is None,
        reason=f"set {DIST_ENV} to a dist/OfflineConverter folder built by packaging/build.ps1",
    ),
]


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def dist_dir() -> Path:
    """The ``dist/OfflineConverter`` folder under test."""
    path = _dist_dir()
    assert path is not None
    return path


@pytest.fixture(scope="module")
def cli_exe(dist_dir: Path) -> Path:
    return dist_dir / "offconv.exe"


@pytest.fixture(scope="module")
def gui_exe(dist_dir: Path) -> Path:
    return dist_dir / "OfflineConverter.exe"


def _profile_env(root: Path, *, settings: dict | None = None) -> dict[str, str]:
    """A child environment whose ``%APPDATA%``/``%LOCALAPPDATA%`` live under *root*.

    ``QT_QPA_PLATFORM`` is removed on purpose: ``tests/conftest.py`` sets it to
    ``offscreen`` for the pytest process, and an offscreen frozen GUI would never
    create the window this module waits for.
    """
    roaming = root / "Roaming"
    local = root / "Local"
    temp = root / "Temp"
    (roaming / "OfflineConverter").mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    temp.mkdir(parents=True, exist_ok=True)
    if settings is not None:
        (roaming / "OfflineConverter" / "settings.json").write_text(
            json.dumps(settings), encoding="utf-8")
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    env["APPDATA"] = str(roaming)
    env["LOCALAPPDATA"] = str(local)
    env["TEMP"] = str(temp)
    env["TMP"] = str(temp)
    return env


def _run(exe: Path, *args: str, env: dict[str, str] | None = None,
         timeout: float = 300.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(exe), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        cwd=str(exe.parent),
        check=False,
    )


# --------------------------------------------------------------------------- #
# Win32 window helpers (the test environment need not have pywin32)
# --------------------------------------------------------------------------- #

WM_CLOSE = 0x0010

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
else:                                               # pragma: no cover - module is skipped there
    _user32 = None
    _ENUM_PROC = None


def _top_level_windows(pid: int) -> list[int]:
    """Handles of the visible top-level windows owned by *pid*."""
    found: list[int] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    _user32.EnumWindows(_ENUM_PROC(callback), 0)
    return found


def _wait_for_window(process: subprocess.Popen, timeout: float) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return []
        windows = _top_level_windows(process.pid)
        if windows:
            return windows
        time.sleep(0.2)
    return []


# --------------------------------------------------------------------------- #
# offconv.exe
# --------------------------------------------------------------------------- #

def test_doctor_succeeds(cli_exe: Path) -> None:
    """``offconv.exe doctor`` exits 0 and prints the report."""
    result = _run(cli_exe, "doctor")
    assert result.returncode == 0, f"doctor failed:\n{result.stdout}\n{result.stderr}"
    assert "Offline Converter" in result.stdout


def test_doctor_json_reports_a_frozen_app(cli_exe: Path) -> None:
    """The frozen report says frozen, not portable, and lists converters and backends."""
    result = _run(cli_exe, "doctor", "--json")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["python"]["frozen"] is True
    assert data["python"]["portable"] is False
    assert data["app"]["version"]
    assert len(data["converters"]) >= 10, data["converters"]
    assert data["backends"]["pymupdf"]["available"] is True
    assert data["backends"]["pillow"]["available"] is True
    assert not data["warnings"], data["warnings"]


def test_self_test_quick_succeeds(cli_exe: Path, tmp_path: Path) -> None:
    """``offconv.exe self-test --quick`` exits 0 and produces real output files."""
    out = tmp_path / "selftest"
    result = _run(cli_exe, "self-test", "--quick", "--out", str(out))
    assert result.returncode == 0, f"self-test failed:\n{result.stdout}\n{result.stderr}"
    produced = sorted(p.name for p in (out / "output").iterdir())
    assert produced, f"self-test produced no output:\n{result.stdout}"


# --------------------------------------------------------------------------- #
# Store-Python redirection (Section 4.8)
# --------------------------------------------------------------------------- #

def test_frozen_app_uses_the_real_appdata(cli_exe: Path, tmp_path: Path) -> None:
    """A frozen run is never redirected: %APPDATA%\\OfflineConverter is a real, shared folder.

    The frozen executable carries its own Python, so ``paths.writes_are_redirected()``
    is False even on a machine whose only interpreter is the Microsoft Store one.
    The proof is two-way: this process pre-writes ``settings.json`` and the frozen
    app reports the value it contains, and a file the frozen app writes
    (``history.db``) becomes visible to this process at the very path it reported.
    """
    root = tmp_path / "profile"
    env = _profile_env(root, settings={"schema_version": 2, "first_run_done": True, "language": "en"})
    config_dir = root / "Roaming" / "OfflineConverter"

    result = _run(cli_exe, "doctor", "--json", env=env)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert Path(data["paths"]["settings"]) == config_dir / "settings.json"
    assert Path(data["paths"]["history"]) == config_dir / "history.db"
    assert data["python"]["frozen"] is True
    # The frozen app read the settings file this process wrote a moment ago.
    assert data["language"] == "en"

    # ... and now the other direction: a real conversion, whose history row the
    # frozen app must write into that same folder.
    source = tmp_path / "sample.json"
    source.write_text('{"app": "offconv", "frozen": true}\n', encoding="utf-8")
    out_dir = tmp_path / "out"
    convert = _run(cli_exe, "convert", str(source), "--to", "yaml", "--out-dir", str(out_dir), env=env)
    assert convert.returncode == 0, f"{convert.stdout}\n{convert.stderr}"
    assert (out_dir / "sample.yaml").is_file()

    history = config_dir / "history.db"
    assert history.is_file(), f"{history} was not created by the frozen app"
    assert history.stat().st_size > 0

    # Nothing landed in the package-private LocalCache a Store interpreter would use.
    assert not (root / "Local" / "Packages").exists()


# --------------------------------------------------------------------------- #
# OfflineConverter.exe
# --------------------------------------------------------------------------- #

def test_gui_starts_and_exits_cleanly(gui_exe: Path, tmp_path: Path) -> None:
    """The windowed build opens a window and returns 0 when that window is closed."""
    env = _profile_env(tmp_path / "gui-profile",
                       settings={"schema_version": 2, "first_run_done": True, "language": "en"})
    process = subprocess.Popen(
        [str(gui_exe), "--no-single-instance"],
        env=env,
        cwd=str(gui_exe.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        windows = _wait_for_window(process, WINDOW_TIMEOUT_S)
        assert process.poll() is None, f"the GUI exited on its own with code {process.returncode}"
        assert windows, f"no window appeared within {WINDOW_TIMEOUT_S:.0f} s"

        for hwnd in windows:
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            code = process.wait(timeout=CLOSE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            pytest.fail(f"the GUI did not exit within {CLOSE_TIMEOUT_S:.0f} s of WM_CLOSE")
        assert code == 0, f"the GUI exited with code {code}"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)
