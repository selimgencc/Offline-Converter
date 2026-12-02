"""Desktop integration (Section 6.10).

Every test writes into ``tmp_path`` and into a throw-away ``HKCU\\Software\\OfflineConverterTest``
subkey; the real Start Menu, Desktop, Send To and shell keys are never touched, and the shortcut
writer (``IShellLink``) is replaced by a stub so no ``.lnk`` is ever created outside ``tmp_path``.
"""
from __future__ import annotations

import os
import winreg
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

TEST_ROOT = rf"Software\OfflineConverterTest\{os.getpid()}"


@pytest.fixture(autouse=True)
def _not_store_python(monkeypatch):
    """This machine may well run the Store interpreter; pin the default to a normal one.

    The Store-Python behaviour is asserted explicitly by its own tests below.
    """
    from offconv import paths

    monkeypatch.setattr(paths, "writes_are_redirected", lambda: False)


def _delete_tree(subkey: str) -> None:
    from offconv.gui.integration import _delete_tree as delete

    delete(subkey)


@pytest.fixture
def locations(tmp_path):
    """Locations pointing at tmp_path and a throw-away HKCU subtree."""
    from offconv.gui.integration import Locations

    loc = Locations(
        start_menu=tmp_path / "StartMenu",
        desktop=tmp_path / "Desktop",
        send_to=tmp_path / "SendTo",
        classes_key=rf"{TEST_ROOT}\Classes",
        app_paths_key=rf"{TEST_ROOT}\AppPaths",
        record=tmp_path / "integration.json",
    )
    try:
        yield loc
    finally:
        _delete_tree(TEST_ROOT)


@pytest.fixture
def launcher(tmp_path):
    from offconv.gui.integration import Launcher

    exe = tmp_path / "pythonw.exe"
    exe.write_bytes(b"MZ")
    return Launcher(exe=str(exe), args_prefix="-m offconv", icon=str(exe), working_dir=str(tmp_path))


@pytest.fixture
def writer():
    """Stub for ``IShellLink``: records the call and creates an empty file."""
    calls: list[dict] = []

    def write(path: Path, launch, *, arguments: str = "", description: str = "",
              app_id: str = "") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"LNK")
        calls.append({"path": path, "exe": launch.exe, "arguments": arguments,
                      "description": description, "app_id": app_id})
        return path

    write.calls = calls
    return write


class FakePreset:
    def __init__(self, pid: str, name: str) -> None:
        self.id = pid
        self._name = name

    def display_name(self, lang=None) -> str:
        return self._name


# --------------------------------------------------------------------------- #
# Launcher
# --------------------------------------------------------------------------- #

def test_launcher_builds_a_quoted_command(launcher):
    command = launcher.command('--to pdf --start "%1"')
    assert command.startswith(f'"{launcher.exe}"')
    assert "-m offconv" in command
    assert command.endswith('--to pdf --start "%1"')
    assert launcher.arguments("--preset x --start") == "-m offconv --preset x --start"


def test_current_launcher_points_at_something_runnable():
    from offconv.gui.integration import current_launcher

    launcher = current_launcher()
    assert launcher.exe
    assert Path(launcher.exe).name.lower().startswith(("python", "offlineconverter"))


@pytest.mark.parametrize("running", ["offconv.exe", "OfflineConverter.exe"])
def test_frozen_launcher_always_targets_the_gui_executable(tmp_path, monkeypatch, running):
    """``offconv.exe shell install`` must register the windowed exe, not the console CLI."""
    import sys

    from offconv.gui import integration

    for name in ("offconv.exe", "OfflineConverter.exe"):
        (tmp_path / name).write_bytes(b"MZ")
    monkeypatch.setattr(integration.paths, "is_frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / running))
    launcher = integration.current_launcher()
    assert Path(launcher.exe).name == "OfflineConverter.exe"
    assert launcher.args_prefix == ""
    assert Path(launcher.working_dir) == tmp_path.resolve()


# --------------------------------------------------------------------------- #
# Install / remove
# --------------------------------------------------------------------------- #

def test_installing_shortcuts_records_exactly_what_it_created(locations, launcher, writer):
    from offconv.gui import integration

    report = integration.install([integration.ITEM_DESKTOP, integration.ITEM_START_MENU],
                                 locations=locations, launcher=launcher, shortcut_writer=writer)

    assert report.ok
    assert set(report.installed) == {integration.ITEM_DESKTOP, integration.ITEM_START_MENU}
    assert (locations.desktop / integration.SHORTCUT_NAME).is_file()
    assert (locations.start_menu / integration.SHORTCUT_NAME).is_file()

    record = integration.load_record(locations.record)
    assert sorted(record.items) == sorted([integration.ITEM_DESKTOP, integration.ITEM_START_MENU])
    assert len(record.shortcuts) == 2
    assert all(Path(p).is_file() for p in record.shortcuts)


def test_plain_shortcuts_carry_the_launcher_arguments(locations, launcher, writer):
    """From source the launcher is ``pythonw.exe -m offconv``; without the arguments the
    shortcut would open a bare interpreter instead of the app."""
    from offconv.gui import integration

    integration.install([integration.ITEM_DESKTOP, integration.ITEM_START_MENU, integration.ITEM_SEND_TO],
                        locations=locations, launcher=launcher, shortcut_writer=writer)
    assert [call["arguments"] for call in writer.calls] == ["-m offconv"] * 3


def test_preset_send_to_entries_carry_the_preset_arguments(locations, launcher, writer):
    from offconv.gui import integration

    presets = [FakePreset("lecture-pdf", "Ders slaytları"), FakePreset("heic-jpg", "HEIC -> JPG")]
    integration.install([integration.ITEM_PRESET_SEND_TO], presets=presets, locations=locations,
                        launcher=launcher, shortcut_writer=writer)

    args = {call["arguments"] for call in writer.calls}
    assert any("--preset lecture-pdf --start" in a for a in args)
    assert any("--preset heic-jpg --start" in a for a in args)
    names = {call["path"].name for call in writer.calls}
    assert all(name.endswith(".lnk") and "/" not in name for name in names)


def test_the_context_menu_lives_under_hkcu_and_cascades(locations, launcher, writer):
    from offconv.gui import integration

    presets = [FakePreset("lecture-pdf", "Ders slaytları")]
    report = integration.install([integration.ITEM_CONTEXT_MENU], presets=presets,
                                 locations=locations, launcher=launcher, shortcut_writer=writer)

    assert report.ok
    for scope in ("*", "Directory"):
        root = rf"{locations.classes_key}\{scope}\shell\OfflineConverter"
        assert integration.key_exists(root)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as key:
            assert winreg.QueryValueEx(key, "MultiSelectModel")[0] == "Player"
            assert winreg.QueryValueEx(key, "SubCommands")[0] == ""
        assert integration.key_exists(rf"{root}\shell\010open\command")
        assert integration.key_exists(rf"{root}\shell\020pdf\command")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{root}\shell\020pdf\command") as key:
            assert "--to pdf --start" in winreg.QueryValueEx(key, "")[0]
    # one sub-command per pinned preset
    subs = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        rf"{locations.classes_key}\*\shell\OfflineConverter\shell") as key:
        while True:
            try:
                subs.append(winreg.EnumKey(key, len(subs)))
            except OSError:
                break
    assert any("lecture-pdf" in sub for sub in subs)


def test_app_paths_registers_the_run_command(locations, launcher, writer):
    from offconv.gui import integration

    integration.install([integration.ITEM_APP_PATHS], locations=locations, launcher=launcher,
                        shortcut_writer=writer)
    subkey = rf"{locations.app_paths_key}\{integration.EXE_KEY_NAME}"
    assert integration.key_exists(subkey)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
        assert winreg.QueryValueEx(key, "")[0] == launcher.exe


def test_status_reports_what_is_really_there(locations, launcher, writer):
    from offconv.gui import integration

    before = integration.status(locations=locations)
    assert not any(before.values())

    integration.install([integration.ITEM_DESKTOP, integration.ITEM_APP_PATHS],
                        locations=locations, launcher=launcher, shortcut_writer=writer)
    after = integration.status(locations=locations)
    assert after[integration.ITEM_DESKTOP] is True
    assert after[integration.ITEM_APP_PATHS] is True
    assert after[integration.ITEM_SEND_TO] is False


def test_remove_all_undoes_exactly_what_was_added(locations, launcher, writer):
    from offconv.gui import integration

    integration.install([integration.ITEM_DESKTOP, integration.ITEM_SEND_TO,
                         integration.ITEM_CONTEXT_MENU, integration.ITEM_APP_PATHS],
                        locations=locations, launcher=launcher, shortcut_writer=writer)
    # A key that Offline Converter did not create must survive "remove all".
    foreign = rf"{TEST_ROOT}\Foreign"
    winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, foreign).Close()

    removed = integration.remove_all(locations=locations)

    assert removed >= 4
    assert not (locations.desktop / integration.SHORTCUT_NAME).exists()
    assert not (locations.send_to / integration.SHORTCUT_NAME).exists()
    assert not integration.key_exists(rf"{locations.classes_key}\*\shell\OfflineConverter")
    assert not integration.key_exists(rf"{locations.app_paths_key}\{integration.EXE_KEY_NAME}")
    assert integration.key_exists(foreign)
    assert integration.load_record(locations.record).items == []


def test_removing_one_item_leaves_the_others(locations, launcher, writer):
    from offconv.gui import integration

    integration.install([integration.ITEM_DESKTOP, integration.ITEM_APP_PATHS],
                        locations=locations, launcher=launcher, shortcut_writer=writer)

    removed = integration.remove([integration.ITEM_DESKTOP], locations=locations)

    assert removed == [integration.ITEM_DESKTOP]
    assert not (locations.desktop / integration.SHORTCUT_NAME).exists()
    assert integration.key_exists(rf"{locations.app_paths_key}\{integration.EXE_KEY_NAME}")
    assert integration.load_record(locations.record).items == [integration.ITEM_APP_PATHS]


def test_an_unknown_item_is_reported_not_raised(locations, launcher, writer):
    from offconv.gui import integration

    report = integration.install(["nope"], locations=locations, launcher=launcher,
                                 shortcut_writer=writer)
    assert report.installed == []
    assert "nope" in report.failed


# --------------------------------------------------------------------------- #
# Store-Python rule
# --------------------------------------------------------------------------- #

def test_store_python_refuses_appdata_shortcuts_but_keeps_hkcu(locations, launcher, writer,
                                                               monkeypatch):
    from offconv import paths
    from offconv.gui import integration

    monkeypatch.setattr(paths, "writes_are_redirected", lambda: True)
    assert set(integration.blocked_items()) == integration.APPDATA_ITEMS

    report = integration.install(
        [integration.ITEM_START_MENU, integration.ITEM_SEND_TO, integration.ITEM_PRESET_SEND_TO,
         integration.ITEM_DESKTOP, integration.ITEM_CONTEXT_MENU, integration.ITEM_APP_PATHS],
        locations=locations, launcher=launcher, shortcut_writer=writer)

    assert set(report.refused) == integration.APPDATA_ITEMS
    assert all(report.refused[item] == integration.store_python_notice()
               for item in report.refused)
    assert set(report.installed) == {integration.ITEM_DESKTOP, integration.ITEM_CONTEXT_MENU,
                                     integration.ITEM_APP_PATHS}
    assert not (locations.start_menu / integration.SHORTCUT_NAME).exists()
    assert (locations.desktop / integration.SHORTCUT_NAME).is_file()


def test_no_store_python_means_nothing_is_blocked(monkeypatch):
    from offconv import paths
    from offconv.gui import integration

    monkeypatch.setattr(paths, "writes_are_redirected", lambda: False)
    assert integration.blocked_items() == ()


def test_the_notice_is_translated():
    from offconv import i18n
    from offconv.gui import integration

    i18n.set_language("tr")
    assert integration.store_python_notice() == i18n.t("integration.store_python_notice")
    assert integration.store_python_notice() != "integration.store_python_notice"


def test_every_item_has_a_label():
    from offconv.gui import integration

    for item in integration.ITEMS:
        assert integration.item_label(item) not in ("", item)


# --------------------------------------------------------------------------- #
# AppUserModelID and the taskbar
# --------------------------------------------------------------------------- #

def test_app_user_model_id_uses_the_documented_value():
    from offconv import APP_USER_MODEL_ID
    from offconv.gui import integration

    assert APP_USER_MODEL_ID == "SelimGencc.OfflineConverter"
    assert integration.set_app_user_model_id(APP_USER_MODEL_ID) in (True, False)


def test_taskbar_progress_is_inert_without_a_window():
    from offconv.gui.integration import TaskbarProgress

    taskbar = TaskbarProgress()
    taskbar.set_progress(0, 0.5)      # hwnd 0 -> no-op, never raises
    taskbar.set_state(0, 2)
    taskbar.clear(0)
