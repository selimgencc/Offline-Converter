"""The shell widgets: drop zone, group header, queue view, status bar and log panel."""
from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

_SPEC = importlib.util.spec_from_file_location(
    "offconv_gui_shell_support", Path(__file__).resolve().parent / "shell_support.py")
support = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(support)


@pytest.fixture
def stack(qapp, tmp_path, settings_path, app_settings, fake_backends, fake_converters):
    """``(session, bridge, model)`` on the fake converter stack."""
    from offconv.gui.bridge import EngineBridge
    from offconv.gui.models.queue_model import QueueModel

    bridge = EngineBridge()
    session = support.build_session(fake_converters, fake_backends, app_settings, bridge.sink,
                                    tmp_path, settings_path)
    model = QueueModel(session)
    bridge.jobAdded.connect(model.add_job)
    bridge.jobChanged.connect(model.update_job)
    try:
        yield session, bridge, model
    finally:
        support.close_session(session)


# --------------------------------------------------------------------------- #
# Drop zone
# --------------------------------------------------------------------------- #

def test_the_drop_zone_lists_the_quick_tools(qtbot):
    from offconv.gui.widgets.drop_zone import QUICK_TOOLS, DropZone

    zone = DropZone()
    qtbot.addWidget(zone)
    buttons = zone.quick_tool_buttons()
    assert set(buttons) == {tool.key for tool in QUICK_TOOLS}
    assert all(button.text() for button in buttons.values())


def test_a_quick_tool_emits_its_key(qtbot):
    from offconv.gui.widgets.drop_zone import DropZone

    zone = DropZone()
    qtbot.addWidget(zone)
    with qtbot.waitSignal(zone.quickToolTriggered) as blocker:
        zone.quick_tool_buttons()["merge_pdf"].click()
    assert blocker.args == ["merge_pdf"]


def test_every_quick_tool_names_a_known_format():
    from offconv.core import formats as F
    from offconv.core.formats import FOLDER
    from offconv.gui.widgets.drop_zone import QUICK_TOOLS

    for tool in QUICK_TOOLS:
        assert tool.target == FOLDER or F.is_known(tool.target), tool.key


def test_preset_tiles_are_built_from_the_pinned_presets(qtbot, stack):
    from offconv.gui.widgets.drop_zone import DropZone

    session, _bridge, _model = stack
    zone = DropZone()
    qtbot.addWidget(zone)
    pinned = session.presets.pinned(["lecture-pdf", "heic-jpg"])

    zone.set_presets(pinned)

    tiles = zone.preset_tiles()
    assert [tile.preset_id for tile in tiles] == ["lecture-pdf", "heic-jpg"]
    with qtbot.waitSignal(zone.presetChosen) as blocker:
        tiles[0].click()
    assert blocker.args == ["lecture-pdf"]


def test_dropping_files_on_the_zone_emits_the_paths(qtbot, tmp_path):
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent

    from offconv.gui.widgets.drop_zone import DropZone

    zone = DropZone()
    qtbot.addWidget(zone)
    files = support.make_files(tmp_path, ["a.pptx"])
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(files[0]))])
    event = QDropEvent(QPointF(1, 1), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)

    with qtbot.waitSignal(zone.filesDropped) as blocker:
        zone.dropEvent(event)

    assert blocker.args[0] == files


def test_the_drop_zone_retranslates(qtbot):
    from offconv import i18n
    from offconv.gui.widgets.drop_zone import DropZone

    zone = DropZone()
    qtbot.addWidget(zone)
    i18n.set_language("en")
    zone.retranslate()
    english = zone.quick_tool_buttons()["merge_pdf"].text()
    i18n.set_language("tr")
    zone.retranslate()
    assert english == "Merge PDFs"
    assert zone.quick_tool_buttons()["merge_pdf"].text() != english


# --------------------------------------------------------------------------- #
# Group header
# --------------------------------------------------------------------------- #

def test_the_group_header_shows_label_count_and_route(qtbot, stack):
    from offconv.core.converter import Fidelity
    from offconv.core.formats import Category
    from offconv.gui.widgets.group_header import GroupHeader

    session, _bridge, _model = stack
    header = GroupHeader()
    qtbot.addWidget(header)
    header.set_group(Category.PRESENTATION, 2)
    header.set_targets(session.registry.targets_for("pptx"), ("pdf", None))
    header.set_route("PowerPoint", Fidelity.NATIVE)

    assert "(2)" in header._title.text()
    assert header.current_target() == ("pdf", None)
    assert "PowerPoint" in header._route.text()


def test_a_missing_backend_turns_the_route_badge_red(qtbot):
    from offconv.core.converter import Fidelity
    from offconv.core.formats import Category
    from offconv.gui.widgets.group_header import GroupHeader

    header = GroupHeader()
    qtbot.addWidget(header)
    header.set_group(Category.DOCUMENT, 1)
    header.set_route("Word", Fidelity.NATIVE, ("office.word",))

    assert header._route.objectName() == "badgeDanger"
    assert "office.word" in header._route.text()
    assert header._route.toolTip()


def test_the_fallback_picker_speaks_the_target_picker_contract(qtbot, stack):
    from offconv.gui.widgets.group_header import GroupHeader, SimpleTargetPicker

    session, _bridge, _model = stack
    header = GroupHeader(picker_factory=SimpleTargetPicker)
    qtbot.addWidget(header)
    header.set_targets(session.registry.targets_for("png"), ("jpg", None))

    assert header.current_target() == ("jpg", None)
    combo = header.picker._combo
    other = next(i for i in range(combo.count()) if i != combo.currentIndex())
    with qtbot.waitSignal(header.targetChanged) as blocker:
        combo.setCurrentIndex(other)
    assert blocker.args[0] == combo.itemData(other)[0]


# --------------------------------------------------------------------------- #
# Queue view
# --------------------------------------------------------------------------- #

def test_the_view_spans_group_rows_and_installs_a_header(qtbot, stack, tmp_path):
    from offconv.core.formats import Category
    from offconv.gui.widgets.group_header import GroupHeader
    from offconv.gui.widgets.queue_view import QueueView

    session, bridge, model = stack
    view = QueueView()
    qtbot.addWidget(view)
    view.setModel(model)
    view.set_header_factory(lambda node: _configured_header(node, session))

    session.engine.submit(support.make_files(tmp_path / "in", ["a.pptx", "b.pptx"]), "pdf")
    support.drain(bridge)

    headers = view.group_headers()
    assert len(headers) == 1
    assert isinstance(headers[0], GroupHeader)
    assert view.isFirstColumnSpanned(0, view.rootIndex())
    assert headers[0]._category is Category.PRESENTATION


def _configured_header(node, session):
    from offconv.gui.widgets.group_header import GroupHeader

    header = GroupHeader()
    header.set_group(node.category, len(node.job_ids))
    header.set_targets(session.registry.common_targets(["pptx"]), (node.target, node.op))
    return header


def test_the_context_menu_offers_the_section_6_2_actions(qtbot, stack, tmp_path):
    from offconv.gui.widgets.queue_view import QueueView

    session, bridge, model = stack
    view = QueueView()
    qtbot.addWidget(view)
    view.setModel(model)
    session.engine.submit(support.make_files(tmp_path / "in", ["a.pptx"]), "pdf")
    support.drain(bridge)

    index = model.job_index(model.job_ids()[0])
    menu = view.build_context_menu(index)

    labels = [action.text() for action in menu.actions() if action.text()]
    # Open output, Show in Explorer, Retry, Remove, Change target, Copy error, Copy path, Details
    assert len(labels) == 8
    # Open output / Show in Explorer are disabled while the job has produced nothing.
    assert [a.isEnabled() for a in menu.actions()[:2]] == [False, False]
    menu.deleteLater()


def test_the_context_menu_is_empty_without_a_row(qtbot, stack):
    from PySide6.QtCore import QModelIndex

    from offconv.gui.widgets.queue_view import QueueView

    _session, _bridge, model = stack
    view = QueueView()
    qtbot.addWidget(view)
    view.setModel(model)
    assert view.build_context_menu(QModelIndex()) is None


def test_delete_asks_the_shell_to_remove_the_selected_rows(qtbot, stack, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    from offconv.gui.widgets.queue_view import QueueView

    session, bridge, model = stack
    view = QueueView()
    qtbot.addWidget(view)
    view.setModel(model)
    session.engine.submit(support.make_files(tmp_path / "in", ["a.pptx"]), "pdf")
    support.drain(bridge)
    view.selectAll()

    event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
    with qtbot.waitSignal(view.removeRequested) as blocker:
        view.keyPressEvent(event)

    assert blocker.args[0] == model.job_ids()


# --------------------------------------------------------------------------- #
# Status bar
# --------------------------------------------------------------------------- #

def test_the_status_bar_renders_a_batch_progress_payload(qtbot):
    from offconv.gui.widgets.status_bar import StatusBar

    bar = StatusBar()
    qtbot.addWidget(bar)
    bar.set_progress({"total": 6, "fraction": 0.5, "done": 2, "failed": 1, "running": 1,
                      "queued": 2, "skipped": 0, "cancelled": 0, "eta_s": 41})

    assert bar.percent() == 50
    text = bar._counts.text()
    assert "2/6" in text and "1" in text
    assert "00:41" in text


def test_an_empty_queue_shows_the_idle_label(qtbot):
    from offconv.gui.widgets.status_bar import StatusBar
    from offconv.i18n import t

    bar = StatusBar()
    qtbot.addWidget(bar)
    bar.set_progress({})
    assert bar._counts.text() == t("gui.status.idle")


def test_backend_badges_are_clickable(qtbot):
    from offconv.gui.widgets.status_bar import BackendBadge, StatusBar

    bar = StatusBar()
    qtbot.addWidget(bar)
    bar.set_backends([BackendBadge("ffmpeg", "ffmpeg", True, "ffmpeg 9.0"),
                      BackendBadge("office.word", "Word", False, "install Word")])

    badges = bar.badges()
    assert set(badges) == {"ffmpeg", "office.word"}
    assert badges["office.word"].property("available") == "false"
    with qtbot.waitSignal(bar.backendClicked) as blocker:
        badges["ffmpeg"].click()
    assert blocker.args == ["ffmpeg"]


def test_the_recurse_toggle_appears_after_a_folder_drop(qtbot):
    from offconv.gui.widgets.status_bar import StatusBar

    bar = StatusBar()
    qtbot.addWidget(bar)
    assert bar.recurse_visible() is False

    bar.show_recurse_toggle(True, checked=True)
    assert bar.recurse_visible() is True
    with qtbot.waitSignal(bar.recurseToggled) as blocker:
        bar._recurse.setChecked(False)
    assert blocker.args == [False]


def test_eta_formatting():
    from offconv.gui.widgets.status_bar import format_eta

    assert format_eta(41) == "00:41"
    assert format_eta(3723) == "1:02:03"
    assert format_eta(None) == "—"


# --------------------------------------------------------------------------- #
# Log panel
# --------------------------------------------------------------------------- #

def test_the_log_panel_filters_by_level(qtbot):
    from offconv.gui.widgets.log_panel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.set_level(logging.INFO)
    panel.append("DEBUG", "chatty detail")
    panel.append("INFO", "converting")
    panel.append("ERROR", "boom")

    assert panel.lines() == ["converting", "boom"]
    panel.set_level(logging.DEBUG)
    assert panel.lines() == ["chatty detail", "converting", "boom"]
    panel.set_level(logging.ERROR)
    assert panel.lines() == ["boom"]


def test_the_log_panel_seeds_itself_from_the_ring_buffer(qtbot):
    from offconv.gui.widgets.log_panel import LogPanel
    from offconv.log import RingBufferHandler

    ring = RingBufferHandler(10)
    ring.emit(logging.LogRecord("offconv", logging.INFO, __file__, 1, "earlier line", None, None))
    panel = LogPanel()
    qtbot.addWidget(panel)

    panel.load_ring(ring)

    assert any("earlier line" in line for line in panel.lines())
    panel.clear()
    assert panel.lines() == []


def test_an_unknown_level_name_is_treated_as_info(qtbot):
    from offconv.gui.widgets.log_panel import LogPanel

    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.set_level(logging.INFO)
    panel.append("NOT-A-LEVEL", "still shown")
    assert panel.lines() == ["still shown"]
