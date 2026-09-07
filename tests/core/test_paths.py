"""Application directories, and the Store-Python write redirection they must survive.

The redirection is not academic: under the Microsoft Store interpreter every write below
``%APPDATA%`` or ``%LOCALAPPDATA%\\OfflineConverter`` lands in the package's private
``LocalCache`` and is invisible to every other process.  The Office COM servers are started by
the COM service, outside our process tree, so a scratch file written to the redirected temp
folder made PowerPoint fail with "Sorry, we couldn't find ...".  ``temp_dir()`` therefore moves
to ``%TEMP%`` whenever the interpreter is redirected.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from offconv import paths

# --------------------------------------------------------------------------- #
# is_store_python()
# --------------------------------------------------------------------------- #

def test_store_python_detected_from_the_executable() -> None:
    store = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"
    assert paths.is_store_python(store)
    assert not paths.is_store_python(r"C:\Python311\python.exe")


def test_store_python_detected_through_a_venv(tmp_path: Path) -> None:
    """A venv built from the Store interpreter is redirected exactly like its base."""
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    exe = scripts / "python.exe"
    exe.write_bytes(b"")
    (tmp_path / "pyvenv.cfg").write_text(
        "home = C:\\Program Files\\WindowsApps\\PythonSoftwareFoundation.Python.3.11_x64\n"
        "include-system-site-packages = false\n",
        encoding="utf-8",
    )
    assert paths.is_store_python(str(exe))

    (tmp_path / "pyvenv.cfg").write_text("home = C:\\Python311\n", encoding="utf-8")
    assert not paths.is_store_python(str(exe))


# --------------------------------------------------------------------------- #
# writes_are_redirected()
# --------------------------------------------------------------------------- #

def test_a_frozen_build_is_never_redirected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "is_store_python", lambda *a, **k: True)
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    assert not paths.writes_are_redirected()


def test_redirection_follows_the_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(paths.sys, "frozen", raising=False)
    monkeypatch.setattr(paths, "is_store_python", lambda *a, **k: True)
    assert paths.writes_are_redirected()
    monkeypatch.setattr(paths, "is_store_python", lambda *a, **k: False)
    assert not paths.writes_are_redirected()


# --------------------------------------------------------------------------- #
# temp_dir()
# --------------------------------------------------------------------------- #

@pytest.fixture
def _plain_dirs(monkeypatch: pytest.MonkeyPatch):
    """No override root and no portable mode, so the real branch of temp_dir() is exercised."""
    monkeypatch.setattr(paths, "_override_root", None, raising=False)
    monkeypatch.setattr(paths, "is_portable", lambda: False)
    return monkeypatch


def test_temp_dir_leaves_appdata_when_writes_are_redirected(_plain_dirs) -> None:
    _plain_dirs.setattr(paths, "writes_are_redirected", lambda: True)
    temp = paths.temp_dir()
    local = Path(os.environ["LOCALAPPDATA"]) / paths.APP_DIR_NAME
    assert not temp.is_relative_to(local), f"{temp} is inside the redirected {local}"
    assert temp.is_relative_to(Path(tempfile.gettempdir()))
    assert temp.name == "tmp" and temp.parent.name == paths.APP_DIR_NAME


def test_temp_dir_uses_localappdata_when_writes_are_not_redirected(_plain_dirs) -> None:
    _plain_dirs.setattr(paths, "writes_are_redirected", lambda: False)
    temp = paths.temp_dir()
    assert temp.is_relative_to(Path(os.environ["LOCALAPPDATA"]) / paths.APP_DIR_NAME)
    assert temp.name == "tmp"


def test_an_override_root_wins_over_the_redirection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests' own override (and portable mode) must not be pushed into %TEMP%."""
    monkeypatch.setattr(paths, "writes_are_redirected", lambda: True)
    paths.set_override_root(tmp_path)
    try:
        assert paths.temp_dir() == tmp_path / "tmp"
        assert paths.config_dir() == tmp_path / "config"
    finally:
        paths.set_override_root(None)


def test_portable_mode_wins_over_the_redirection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "_override_root", None, raising=False)
    monkeypatch.setattr(paths, "is_portable", lambda: True)
    monkeypatch.setattr(paths, "writes_are_redirected", lambda: True)
    assert paths.temp_dir() == paths.exe_dir() / "data" / "tmp"


def test_logs_and_cache_stay_in_localappdata(_plain_dirs) -> None:
    """Only the temp folder moves: logs and cache are read by this process alone."""
    _plain_dirs.setattr(paths, "writes_are_redirected", lambda: True)
    local = Path(os.environ["LOCALAPPDATA"]) / paths.APP_DIR_NAME
    assert paths.logs_dir().is_relative_to(local)
    assert paths.cache_dir().is_relative_to(local)
