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

    pasted = window.paste_from_clipboard()
    support.drain(window.bridge)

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
