"""The main window: layout, drops, targets, batch lifecycle, shortcuts, theme and language."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

_SPEC = importlib.util.spec_from_file_location(
    "offconv_gui_shell_support", Path(__file__).resolve().parent / "shell_support.py")
support = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(support)


@pytest.fixture
def window(qtbot, qapp, tmp_path, settings_path, app_settings, fake_backends, fake_converters):
    """A real :class:`MainWindow` over the fake converter stack (never shown on screen)."""
    from offconv import i18n
    from offconv.gui import theme
    from offconv.gui.bridge import EngineBridge
    from offconv.gui.main_window import MainWindow

    i18n.set_language("tr")
    bridge = EngineBridge()
    session = support.build_session(fake_converters, fake_backends, app_settings, bridge.sink,
                                    tmp_path, settings_path)
    previous_theme = theme._manager
    theme_manager = theme.ThemeManager(qapp, "system")
    theme.set_manager(theme_manager)
    win = MainWindow(session, bridge, theme_manager)
    qtbot.addWidget(win)
    win._refresh_timer.stop()          # tests drive the refresh explicitly
    try:
        yield win
    finally:
        win._refresh_timer.stop()
        theme.set_manager(previous_theme)
        support.close_session(session)
        i18n.set_language("tr")


def drop(window, paths):
    """Synthesise a ``text/uri-list`` drop on the window."""
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.dropEvent(event)
    support.drain(window.bridge)
    return event


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #

def test_the_minimum_size_fits_1536x864_at_125_percent(window):
    """1536x864 physical / 1.25 = 1228x691 logical - the minimum must stay below that."""
    minimum = window.minimumSize()
    assert minimum.width() <= 1228
    assert minimum.height() <= 691
    assert (minimum.width(), minimum.height()) == (940, 600)


def test_the_default_size_is_clamped_to_the_screen(window):
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QGuiApplication

    from offconv.gui.main_window import DEFAULT_SIZE, MINIMUM_SIZE, fit_to_screen

    # 1536x864 at 125 % leaves 1228x691 logical pixels: the design size must be clamped into it.
    fitted = fit_to_screen(DEFAULT_SIZE, QSize(1228, 691))
    assert (fitted.width(), fitted.height()) == (1180, 691)
    assert fit_to_screen(DEFAULT_SIZE, QSize(400, 300)) == MINIMUM_SIZE

    area = QGuiApplication.primaryScreen().availableGeometry()
    assert window.width() <= max(MINIMUM_SIZE.width(), area.width())
    assert window.height() <= max(MINIMUM_SIZE.height(), area.height())


def test_the_layout_has_a_splitter_a_queue_an_options_pane_and_a_log_dock(window):
    from PySide6.QtCore import Qt

    assert window.splitter.count() == 2
    assert window.stack.count() == 2                    # drop zone + queue view
    assert window.log_dock.isHidden()
    assert window.dockWidgetArea(window.log_dock) == Qt.DockWidgetArea.BottomDockWidgetArea
    assert window.menuBar().actions()                     # File / Edit / Convert / Tools / View / Help
    assert len(window.menuBar().actions()) == 6


def test_the_empty_queue_shows_the_drop_zone(window, tmp_path):
    assert window.stack.currentWidget() is window.drop_zone
    drop(window, support.make_files(tmp_path / "in", ["a.pptx"]))
    assert window.stack.currentWidget() is window.view


def test_the_options_pane_can_be_collapsed(window):
    window.act_options_pane.setChecked(False)
    assert window.options_pane.isVisibleTo(window) is False
    window.act_options_pane.setChecked(True)
    assert window.options_pane.isHidden() is False


# --------------------------------------------------------------------------- #
# Drops
# --------------------------------------------------------------------------- #

def test_a_drop_of_a_file_and_a_folder_creates_groups_with_default_targets(window, tmp_path):
    support.make_files(tmp_path / "album", ["one.png", "two.png"])
    deck = support.make_files(tmp_path / "loose", ["ders.pptx"])[0]

    drop(window, [deck, tmp_path / "album"])

    keys = {group.key for group in window.model.groups()}
    assert keys == {("presentation", "pdf", None), ("image", "jpg", None)}
    assert window.model.counts()["files"] == 3
    # the folder drop reveals the "include sub-folders" toggle of Section 6.2
    assert window.status.recurse_visible() is True


def test_each_format_keeps_its_own_default_target(window, tmp_path):
    files = support.make_files(tmp_path / "mixed", ["a.pptx", "b.png", "c.mp4"])
    drop(window, files)

    targets = {s.source_format: (s.target, s.op) for s in window.model.snapshots()}
    assert targets["pptx"] == ("pdf", None)
    assert targets["png"] == ("jpg", None)       # Category.IMAGE default
    assert targets["mp4"] == ("mp3", None)       # only reachable suggestion of the fake stack


def test_a_remembered_target_wins_over_the_category_default(window, tmp_path):
    window.session.settings.remember_target("png", "pdf", None)
    drop(window, support.make_files(tmp_path / "in", ["a.png"]))
    assert window.model.snapshots()[0].target == "pdf"


def test_a_uniform_folder_is_submitted_as_a_folder(window, tmp_path):
    """Mirror-tree needs the dropped root, so a folder whose files share a target stays a folder."""
    folder = tmp_path / "album"
    support.make_files(folder, ["a.png", "b.png"])
    calls: list[tuple] = []
    original = window.session.engine.submit

    def spy(inputs, target, **kw):
        calls.append((list(inputs), target, kw.get("recurse")))
        return original(inputs, target, **kw)

    window.session.engine.submit = spy
    drop(window, [folder])
    assert calls == [([folder], "jpg", True)]


def test_dragging_over_the_window_shows_the_overlay(window, tmp_path):
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(tmp_path / "a.pptx"))])
    event = QDragEnterEvent(QPointF(5, 5).toPoint(), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.dragEnterEvent(event)
    assert not window.overlay.isHidden()
    window.dragLeaveEvent(QDragLeaveEvent())
    assert window.overlay.isHidden()


def test_paste_adds_file_urls_from_the_clipboard(window, tmp_path):
    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtGui import QGuiApplication

    files = support.make_files(tmp_path / "clip", ["pasted.pptx"])
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(files[0]))])
    QGuiApplication.clipboard().setMimeData(mime)

    try:
        pasted = window.paste_from_clipboard()
        support.drain(window.bridge)
    finally:
        # The clipboard owns the QMimeData now; left there it outlives the test's Python wrapper
        # and the next application-wide restyle (a theme switch in a later test) crashed on it.
        QGuiApplication.clipboard().clear()

    assert pasted == files
    assert [s.display_name for s in window.model.snapshots()] == ["pasted.pptx"]


def test_paste_saves_a_clipboard_image_as_png(window):
    from PySide6.QtGui import QGuiApplication, QImage

    image = QImage(4, 4, QImage.Format.Format_RGB32)
    image.fill(0x336699)
    QGuiApplication.clipboard().setImage(image)

    pasted = window.paste_from_clipboard()
    support.drain(window.bridge)

    assert len(pasted) == 1
    assert pasted[0].name.startswith("clipboard-")
    assert pasted[0].suffix == ".png"
    assert pasted[0].is_file()


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #

def test_everything_to_pdf_retargets_every_group_that_can_reach_pdf(window, tmp_path):
    drop(window, support.make_files(tmp_path / "in", ["a.pptx", "b.png", "c.mp4"]))
    assert {g.key[1] for g in window.model.groups()} == {"pdf", "jpg", "mp3"}

    changed = window.everything_to_pdf()

    targets = {s.source_format: s.target for s in window.model.snapshots()}
    assert changed == 1                     # only the image group could switch
    assert targets["png"] == "pdf"
    assert targets["pptx"] == "pdf"
    assert targets["mp4"] == "mp3"          # no route to pdf in the fake stack: left alone


def test_a_group_header_offers_the_common_targets(window, tmp_path):
    drop(window, support.make_files(tmp_path / "in", ["a.png", "b.png"]))
    headers = window.view.group_headers()
    assert len(headers) == 1
    assert headers[0].current_target() == ("jpg", None)


def test_changing_a_group_target_moves_every_job(window, tmp_path):
    drop(window, support.make_files(tmp_path / "in", ["a.png", "b.png"]))
    group = window.model.group_at(0)

    window.model.set_group_target(group.key, "pdf", None)

    assert [g.key for g in window.model.groups()] == [("image", "pdf", None)]
    assert {s.target for s in window.model.snapshots()} == {"pdf"}


# --------------------------------------------------------------------------- #
# Batch lifecycle
# --------------------------------------------------------------------------- #

def test_convert_runs_the_batch_and_shows_the_completion_banner(window, tmp_path, qtbot):
    from offconv.core.jobs import JobState

    files = support.make_files(tmp_path / "in", ["a.txt", "b.txt"])
    window.add_paths(files, target="md")       # the fake stack converts txt -> md for real
    support.drain(window.bridge)
    assert window.act_start.isEnabled()

    with qtbot.waitSignal(window.bridge.batchDone, timeout=10000):
        window.bridge.start()
        window.start_batch()

    support.drain(window.bridge)
    assert {s.state for s in window.model.snapshots()} == {JobState.DONE}
    assert not window.banner.isHidden()          # the completion banner of Section 6.4
    assert "2" in window.banner._label.text()
    assert window.windowTitle() == "Offline Converter"


def test_start_is_disabled_while_the_queue_is_empty(window):
    assert window.act_start.isEnabled() is False
    assert window.act_retry_failed.isEnabled() is False


def test_pause_and_resume_reach_the_engine(window, tmp_path):
    drop(window, support.make_files(tmp_path / "in", ["a.pptx"]))
    window.act_pause.setChecked(True)
    assert window.session.engine.paused is True
    window.act_pause.setChecked(False)
    assert window.session.engine.paused is False


def test_removing_selected_jobs_empties_the_queue(window, tmp_path):
    drop(window, support.make_files(tmp_path / "in", ["a.pptx", "b.pptx"]))
    window.remove_jobs(window.model.job_ids())
    support.drain(window.bridge)
    assert window.model.is_empty()
    assert window.stack.currentWidget() is window.drop_zone


def test_copying_an_output_path_fills_the_clipboard(window, tmp_path):
    from PySide6.QtGui import QGuiApplication

    drop(window, support.make_files(tmp_path / "in", ["a.pptx"]))
    job_id = window.model.job_ids()[0]

    text = window.copy_output_paths([job_id])

    assert text.endswith("a.pdf")
    assert QGuiApplication.clipboard().text() == text


# --------------------------------------------------------------------------- #
# Shortcuts, theme, language
# --------------------------------------------------------------------------- #

EXPECTED_SHORTCUTS = {
    "act_add_files": "Ctrl+O", "act_add_folder": "Ctrl+Shift+O", "act_paste": "Ctrl+V",
    "act_remove": "Del", "act_select_all": "Ctrl+A", "act_rename": "F2",
    "act_start": "Ctrl+Return", "act_cancel": "Esc", "act_retry_failed": "Ctrl+R",
    "act_open_output": "Ctrl+Shift+E", "act_history": "Ctrl+H", "act_settings": "Ctrl+,",
    "act_log": "Ctrl+`", "act_options_pane": "Ctrl+Shift+P", "act_copy_error": "Ctrl+Shift+C",
    "act_clear_finished": "Ctrl+Shift+Del", "act_formats": "F1", "act_everything_pdf": "Alt+P",
}


@pytest.mark.parametrize(("attribute", "sequence"), sorted(EXPECTED_SHORTCUTS.items()))
def test_every_section_6_8_shortcut_is_bound(window, attribute, sequence):
    from PySide6.QtGui import QKeySequence

    action = getattr(window, attribute)
    assert action.shortcut() == QKeySequence(sequence), action.shortcut().toString()


def test_the_nine_preset_hotkeys_exist(window):
    from PySide6.QtGui import QKeySequence

    shortcuts = {action.shortcut().toString() for action in window.preset_actions}
    assert shortcuts == {QKeySequence(f"Ctrl+{n}").toString() for n in range(1, 10)}


def test_switching_the_theme_updates_the_tokens_and_the_settings(window):
    from offconv.gui.theme import DARK, LIGHT

    window.set_theme("dark")
    assert window.theme.tokens() is DARK
    assert window.session.settings.theme == "dark"
    assert window.theme_actions["dark"].isChecked()

    window.set_theme("light")
    assert window.theme.tokens() is LIGHT
    assert window.session.settings.theme == "light"

    assert window.cycle_theme() == "dark"


def test_toolbar_icons_are_retinted_for_the_dark_theme(window):
    """v2.0 bug: the toolbar icons stayed black on the dark toolbar."""
    from offconv.gui import theme

    def opaque_colours(action):
        image = action.icon().pixmap(18, 18).toImage()
        return {image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())
                if image.pixelColor(x, y).alpha() == 255}

    window.set_theme("light")
    assert theme.LIGHT.text in opaque_colours(window.act_settings)
    window.set_theme("dark")
    dark = opaque_colours(window.act_settings)
    assert theme.DARK.text in dark and theme.LIGHT.text not in dark
    assert theme.DARK.text in opaque_colours(window.act_add_files)
    # The theme action shows the mode it is in.
    assert window.act_theme.property(theme.ICON_PROPERTY).startswith("moon|")
    window.set_theme("light")
    assert window.act_theme.property(theme.ICON_PROPERTY).startswith("sun|")


def _header(window, section: int = 0) -> str:
    from PySide6.QtCore import Qt

    return window.model.headerData(section, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)


def test_switching_the_language_retranslates_the_window(window, tmp_path):
    from offconv import i18n

    drop(window, support.make_files(tmp_path / "in", ["a.pptx"]))
    turkish_menu = window.menu_file.title()
    turkish_queue = window.queue_title.text()
    turkish_header = _header(window)

    window.set_language("en")

    assert i18n.get_language() == "en"
    assert window.session.settings.language == "en"
    assert window.menu_file.title() == "File"
    assert window.queue_title.text() == "QUEUE"
    assert _header(window) == "Name"
    assert window.act_start.text() == "Convert"
    assert window.lang_actions["en"].isChecked()

    window.set_language("tr")
    assert window.menu_file.title() == turkish_menu
    assert window.queue_title.text() == turkish_queue
    assert _header(window) == turkish_header
    assert window.act_start.text() == "Dönüştür"


def test_an_unknown_language_is_ignored(window):
    from offconv import i18n

    window.set_language("de")
    assert i18n.get_language() == "tr"


# --------------------------------------------------------------------------- #
# Status bar, log and dialogs
# --------------------------------------------------------------------------- #

def test_sorting_reorders_the_rows_inside_every_group(window, tmp_path):
    import os
    import time

    folder = tmp_path / "in"
    files = support.make_files(folder, ["c.png", "a.png", "b.png"])
    for offset, path in enumerate(files):
        path.write_bytes(bytes(10 * (offset + 1)))
        os.utime(path, (time.time() - 100 * offset, time.time() - 100 * offset))
    drop(window, files)
    group = window.model.group_at(0)

    window.sort_actions["name"].trigger()
    names = [window.model.job(j).display_name for j in window.model.group_at(0).job_ids]
    assert names == ["a.png", "b.png", "c.png"]

    window.sort_actions["size"].trigger()
    sizes = [window.model.job(j).size_in for j in window.model.group_at(0).job_ids]
    assert sizes == sorted(sizes)
    assert len(window.model.group_at(0).job_ids) == len(group.job_ids)


def test_pause_swaps_its_own_label(window):
    from offconv.i18n import t

    assert window.act_pause.text() == t("gui.action.pause")
    window.act_pause.setChecked(True)
    assert window.act_pause.text() == t("gui.action.resume")
    window.act_pause.setChecked(False)
    assert window.act_pause.text() == t("gui.action.pause")


def test_selecting_a_group_names_it_in_the_options_pane(window, tmp_path):
    from offconv.i18n import t

    drop(window, support.make_files(tmp_path / "in", ["a.pptx", "b.pptx"]))
    assert window.options_title.text() == t("gui.pane.options")

    window.select_group(window.model.group_at(0))

    assert t("cat.presentation") in window.options_title.text()
    assert "(2)" in window.options_title.text()


def test_the_status_bar_shows_the_backend_badges(window):
    badges = window.status.badges()
    assert "ffmpeg" in badges
    assert any(bid.startswith("office.") for bid in badges)


def test_the_status_bar_summarises_the_queue(window, tmp_path):
    drop(window, support.make_files(tmp_path / "in", ["a.pptx", "b.png"]))
    window._refresh_status()
    assert "2" in window.queue_summary.text()


def test_the_log_dock_follows_its_action(window):
    window.act_log.setChecked(True)
    assert window.log_dock.isVisibleTo(window)
    window.act_log.setChecked(False)
    assert window.log_dock.isHidden()


def test_log_lines_from_the_bridge_reach_the_panel(window):
    window.log_panel.set_level(10)
    window.bridge.logLine.emit("", "INFO", "hello from the engine")
    assert "hello from the engine" in window.log_panel.lines()


def test_a_missing_dialog_never_crashes_the_window(window, monkeypatch):
    from offconv.gui import main_window as mw

    monkeypatch.setattr(mw, "load_widget_class", lambda *_a: None)
    assert window.open_dialog("history") is None
    assert window.open_dialog("does-not-exist") is None


# --------------------------------------------------------------------------- #
# Windows integration: first run and the Settings tab (Section 6.10)
# --------------------------------------------------------------------------- #

@pytest.fixture
def fake_integration(monkeypatch):
    """Replace install/remove/remove_all/status of ``gui.integration`` with an in-memory state.

    Nothing is written to the registry or to any shortcut folder.
    """
    from types import SimpleNamespace

    from offconv import paths
    from offconv.gui import integration

    monkeypatch.setattr(paths, "is_store_python", lambda *a, **k: False)
    state = dict.fromkeys(integration.ITEMS, False)
    calls: dict[str, list] = {"install": [], "remove": [], "remove_all": []}
    fake = SimpleNamespace(state=state, calls=calls, fail=None, raises=None)

    def install(items, *, presets=(), **kw):
        items = list(items)
        calls["install"].append((items, [p.id for p in presets]))
        if fake.raises is not None:
            raise fake.raises
        report = integration.InstallReport()
        for item in items:
            if fake.fail and item in fake.fail:
                report.failed[item] = fake.fail[item]
            else:
                state[item] = True
                report.installed.append(item)
        return report

    def remove(items, **kw):
        items = list(items)
        calls["remove"].append(items)
        removed = [item for item in items if state.get(item)]
        for item in removed:
            state[item] = False
        return removed

    def remove_all(**kw):
        calls["remove_all"].append(True)
        count = sum(state.values())
        for item in state:
            state[item] = False
        return count

    monkeypatch.setattr(integration, "install", install)
    monkeypatch.setattr(integration, "remove", remove)
    monkeypatch.setattr(integration, "remove_all", remove_all)
    monkeypatch.setattr(integration, "status", lambda **kw: dict(state))
    return fake


def _run_first_run(window, monkeypatch, *, accept: bool, language: str = "en",
                   checks: dict | None = None):
    """Drive the real FirstRunDialog through ``window.run_first_run`` without a modal loop."""
    from PySide6.QtWidgets import QDialog

    from offconv.gui.dialogs.first_run_dialog import FirstRunDialog

    def fake_exec(dialog):
        dialog._language.setCurrentIndex(dialog._language.findData(language))
        for key, on in (checks or {}).items():
            dialog._checks[key].setChecked(on)
        return QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected

    monkeypatch.setattr(FirstRunDialog, "exec", fake_exec)
    return window.run_first_run()


NONE_CHECKED = {"start_menu": False, "desktop": False, "send_to": False, "context_menu": False}


def test_first_run_installs_the_checked_items_with_the_pinned_presets(window, monkeypatch,
                                                                      fake_integration, settings_path):
    from offconv import i18n

    pinned = [p.id for p in window.session.presets.pinned(window.session.settings.pinned_presets)]
    result = _run_first_run(window, monkeypatch, accept=True, language="en",
                            checks={**NONE_CHECKED, "start_menu": True, "send_to": True,
                                    "context_menu": True})
    assert result["language"] == "en"
    assert fake_integration.calls["install"] == [(["start_menu", "send_to", "context_menu"], pinned)]
    assert window.session.settings.language == "en" and i18n.get_language() == "en"
    assert '"language": "en"' in settings_path.read_text(encoding="utf-8")
    assert not window.banner.isHidden()
    assert i18n.t("gui.integration.start_menu") in window.banner._label.text()


def test_first_run_with_nothing_checked_installs_nothing(window, monkeypatch, fake_integration):
    _run_first_run(window, monkeypatch, accept=True, language="tr", checks=NONE_CHECKED)
    assert fake_integration.calls["install"] == []
    assert window.session.settings.language == "tr"


def test_cancelling_the_first_run_keeps_the_language_and_installs_nothing(window, monkeypatch,
                                                                          fake_integration):
    from offconv import i18n

    previous = window.session.settings.language
    other = "tr" if previous == "en" else "en"
    assert _run_first_run(window, monkeypatch, accept=False, language=other,
                          checks={"desktop": True}) is None
    assert fake_integration.calls["install"] == []
    assert window.session.settings.language == previous and i18n.get_language() == previous


def test_integration_failures_show_a_warning_banner(window, monkeypatch, fake_integration):
    fake_integration.fail = {"desktop": "the desktop is read-only"}
    _run_first_run(window, monkeypatch, accept=True, checks={**NONE_CHECKED, "desktop": True})
    assert not window.banner.isHidden()
    assert window.banner.objectName() == "bannerWarning"
    assert "the desktop is read-only" in window.banner._label.text()


def test_an_integration_that_raises_never_crashes_the_window(window, monkeypatch, fake_integration):
    from offconv.gui import integration

    fake_integration.raises = OSError("registry is locked")
    assert window.install_integration(["desktop"]) is None
    assert "registry is locked" in window.banner._label.text()

    def broken(**kw):
        raise OSError("record unreadable")

    monkeypatch.setattr(integration, "status", broken)
    monkeypatch.setattr(integration, "remove_all", broken)
    monkeypatch.setattr(integration, "remove", lambda items, **kw: broken())
    assert window.integration_status() == {}
    assert window.remove_integration(["desktop"]) == []
    assert window.remove_all_integration() == 0
    assert "record unreadable" in window.banner._label.text()


def _settings_dialog(window, qtbot):
    from offconv.gui.dialogs.settings_dialog import SettingsDialog

    dialog = SettingsDialog(window, window.session)
    qtbot.addWidget(dialog)
    window.wire_settings_dialog(dialog)
    return dialog


def test_the_settings_tab_is_prefilled_from_the_integration_status(window, qtbot, fake_integration):
    fake_integration.state.update(start_menu=True, context_menu=True)
    dialog = _settings_dialog(window, qtbot)
    checked = {key for key, on in dialog.integration().items() if on}
    assert checked == {"start_menu", "context_menu"}


def test_settings_toggles_take_effect_on_apply(window, qtbot, fake_integration):
    fake_integration.state.update(start_menu=True, context_menu=True)
    dialog = _settings_dialog(window, qtbot)
    dialog.integration_checks["start_menu"].setChecked(False)
    dialog.integration_checks["desktop"].setChecked(True)
    dialog.integration_checks["preset_send_to"].setChecked(True)
    assert fake_integration.calls == {"install": [], "remove": [], "remove_all": []}

    dialog.apply()
    pinned = [p.id for p in window.session.presets.pinned(window.session.settings.pinned_presets)]
    assert fake_integration.calls["remove"] == [["start_menu"]]
    assert fake_integration.calls["install"] == [(["desktop", "preset_send_to"], pinned)]
    assert dialog.integration() == fake_integration.state

    dialog.apply()                         # nothing toggled since: nothing to do
    assert len(fake_integration.calls["install"]) == 1 and len(fake_integration.calls["remove"]) == 1


def test_settings_without_integration_changes_leave_the_integration_alone(window, qtbot,
                                                                          fake_integration):
    dialog = _settings_dialog(window, qtbot)
    dialog.media_workers.setValue(3)
    dialog.apply()
    assert fake_integration.calls == {"install": [], "remove": [], "remove_all": []}


def test_settings_remove_all_removes_everything_and_refreshes_the_tab(window, qtbot, fake_integration):
    fake_integration.state.update(desktop=True, app_paths=True)
    dialog = _settings_dialog(window, qtbot)
    dialog.remove_all.setEnabled(True)
    dialog.remove_all.click()
    assert fake_integration.calls["remove_all"] == [True]
    assert not any(dialog.integration().values())
    assert "2" in window.banner._label.text()


def test_open_settings_wires_the_dialog(window, monkeypatch, fake_integration):
    from offconv.gui.dialogs.settings_dialog import SettingsDialog

    fake_integration.state.update(desktop=True)
    seen = {}

    def fake_exec(dialog):
        seen["prefilled"] = dialog.integration()["desktop"]
        dialog.integration_checks["app_paths"].setChecked(True)
        dialog.accept()
        return 1

    monkeypatch.setattr(SettingsDialog, "exec", fake_exec)
    window.open_settings()
    assert seen["prefilled"] is True
    assert [items for items, _presets in fake_integration.calls["install"]] == [["app_paths"]]
