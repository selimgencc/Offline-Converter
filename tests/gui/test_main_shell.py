"""The refreshed main-window shell: header bar, hero tiles, group cards, summary bar (UI_REFRESH §5.1)."""
from __future__ import annotations

import dataclasses
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

_SPEC = importlib.util.spec_from_file_location(
    "offconv_gui_shell_support", Path(__file__).resolve().parent / "shell_support.py")
support = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(support)


@pytest.fixture(autouse=True)
def _turkish():
    from offconv import i18n

    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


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
# Header bar
# --------------------------------------------------------------------------- #

def test_the_convert_button_counts_the_pending_files(qtbot):
    from offconv.gui.widgets.app_header import AppHeader
    from offconv.i18n import t

    header = AppHeader()
    qtbot.addWidget(header)
    button = header.convert_button

    header.set_convert_state(running=False, count=0, enabled=False)
    assert button.text() == t("gui.header.convert")
    assert not button.isEnabled()

    header.set_convert_state(running=False, count=1, enabled=True)
    assert button.text() == t("gui.header.convert_one")

    header.set_convert_state(running=False, count=12, enabled=True, shortcut="Ctrl+Return")
    assert "12" in button.text()
    assert button.isEnabled()
    assert "Ctrl+Return" in button.toolTip()
    assert button.property("variant") == "primary"


def test_the_convert_button_turns_into_stop_while_running(qtbot):
    from offconv.gui.widgets.app_header import AppHeader
    from offconv.i18n import t

    header = AppHeader()
    qtbot.addWidget(header)
    header.set_convert_state(running=True, count=3, enabled=True)

    assert header.is_running()
    assert header.convert_button.text() == t("gui.header.stop")
    assert header.convert_button.property("variant") == "danger"
    assert "Esc" in header.convert_button.toolTip()
    with qtbot.waitSignal(header.convertClicked):
        header.convert_button.click()


# --------------------------------------------------------------------------- #
# Hero tiles
# --------------------------------------------------------------------------- #

def test_the_tile_grid_reflows_to_the_available_width(qtbot):
    from offconv.gui.widgets.drop_zone import Tile, TileGrid

    grid = TileGrid(max_columns=4)
    qtbot.addWidget(grid)
    grid.set_tiles([Tile() for _ in range(6)])

    gap = grid._grid.spacing()
    assert grid.columns_for(Tile.MIN_WIDTH) == 1
    assert grid.columns_for(2 * Tile.MIN_WIDTH + gap) == 2
    assert grid.columns_for(10_000) == 4                  # capped by max_columns
    grid.set_tiles([Tile() for _ in range(2)])
    assert grid.columns_for(10_000) == 2                  # never more columns than tiles


def test_the_hero_lists_category_chips(qtbot):
    from offconv.gui.widgets.drop_zone import HERO_CATEGORIES, DropZone

    zone = DropZone()
    qtbot.addWidget(zone)
    assert len(zone.category_chips()) == len(HERO_CATEGORIES)


# --------------------------------------------------------------------------- #
# Model helpers
# --------------------------------------------------------------------------- #

def test_group_counts_and_pending_count_follow_the_job_states(stack, tmp_path):
    from offconv.core.jobs import JobState

    session, bridge, model = stack
    session.engine.submit(support.make_files(tmp_path / "in", ["a.pptx", "b.pptx", "c.pptx"]), "pdf")
    support.drain(bridge)
    assert model.pending_count() == 3

    snaps = model.snapshots()
    model.update_job(dataclasses.replace(snaps[0], state=JobState.DONE, progress=1.0))
    model.update_job(dataclasses.replace(snaps[1], state=JobState.FAILED))

    node = model.groups()[0]
    counts = model.group_counts(node)
    assert counts["total"] == 3
    assert (counts["done"], counts["failed"], counts["queued"]) == (1, 1, 1)
    assert model.pending_count() == 1


# --------------------------------------------------------------------------- #
# Group card
# --------------------------------------------------------------------------- #

def test_the_group_card_summarises_its_counts(qtbot):
    from offconv.core.formats import Category
    from offconv.gui.widgets.group_header import GroupHeader

    header = GroupHeader()
    qtbot.addWidget(header)
    header.set_group(Category.DOCUMENT, 2)
    header.set_counts({"total": 2, "done": 2, "failed": 0, "running": 0, "queued": 0,
                       "cancelled": 0, "skipped": 0, "size": 0, "fraction": 1.0})
    finished = header.status_text()
    header.set_counts({"total": 2, "done": 1, "failed": 1, "running": 0, "queued": 0,
                       "cancelled": 0, "skipped": 0, "size": 0, "fraction": 1.0})
    assert header.status_text() != finished
    assert "1" in header.status_text()

    header.set_selected(True)
    assert header.is_selected()


def test_the_target_pill_switches_and_reports_unavailable_targets(qtbot, stack):
    from offconv.gui.widgets.group_header import TargetPill

    session, _bridge, _model = stack
    targets = session.registry.targets_for("png")
    available = [info for info in targets if info.available]
    assert len(available) >= 2
    blocked = dataclasses.replace(available[-1], target="zzz", op=None, available=False,
                                  missing_backends=("office.word",))
    pill = TargetPill()
    qtbot.addWidget(pill)
    pill.set_targets([*targets, blocked], available[0].key)

    assert pill.objectName() == "targetPill"
    assert pill.current() == available[0].key
    assert len(pill.menu_actions()) == len(targets) + 1

    with qtbot.waitSignal(pill.targetChanged) as changed:
        assert pill.choose(available[1].key)
    assert changed.args[0] == available[1].target
    assert pill.current() == available[1].key

    with qtbot.waitSignal(pill.unavailableClicked) as refused:
        pill.choose(("zzz", None))
    assert refused.args == ["zzz"]
    assert pill.current() == available[1].key            # the working target stays
    assert pill.choose(("nope", None)) is False


# --------------------------------------------------------------------------- #
# Summary bar
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("payload", "state"), [
    ({}, "idle"),
    ({"total": 4, "queued": 4}, "ready"),
    ({"total": 4, "done": 1, "running": 1, "queued": 2, "fraction": 0.4}, "running"),
    ({"total": 4, "done": 4, "fraction": 1.0}, "finished"),
    ({"total": 4, "done": 3, "failed": 1, "fraction": 1.0}, "failed"),
])
def test_the_summary_bar_names_the_batch_state(qtbot, payload, state):
    from offconv.gui.widgets.status_bar import StatusBar

    bar = StatusBar()
    qtbot.addWidget(bar)
    bar.set_progress(payload)
    assert bar.state() == state
    # The idle/ready bar hides the progress bar instead of showing an empty grey box.
    assert bar._progress.isHidden() is (state in ("idle", "ready"))


def test_the_summary_bar_has_no_convert_or_cancel_buttons(qtbot):
    from PySide6.QtGui import QAction

    from offconv.gui.widgets.status_bar import StatusBar

    bar = StatusBar()
    qtbot.addWidget(bar)
    bar.bind_actions(log=QAction("Günlük"))
    assert bar.button("log") is not None
    assert bar.button("start") is None and bar.button("cancel") is None


# --------------------------------------------------------------------------- #
# Preset bar in the header
# --------------------------------------------------------------------------- #

def test_the_compact_preset_bar_offers_every_preset_in_its_menu(qtbot, tmp_path):
    from offconv.core.presets import PresetStore
    from offconv.gui.widgets.preset_bar import PresetBar

    presets = PresetStore(None, tmp_path / "presets").all()
    bar = PresetBar()
    qtbot.addWidget(bar)
    bar.set_presets(presets, [presets[0].id, presets[1].id])
    bar.set_compact(True)

    assert bar.is_compact()
    assert not bar.menu_button.isHidden()
    ids = [action.property("preset_id") for action in bar.menu_actions()]
    assert ids[:2] == [presets[0].id, presets[1].id]           # pinned first
    assert sorted(ids) == sorted(p.id for p in presets)

    with qtbot.waitSignal(bar.presetChosen) as chosen:
        bar.menu_actions()[0].trigger()
    assert chosen.args == [presets[0].id]


def test_the_compact_preset_bar_hides_chips_that_do_not_fit(qtbot, tmp_path):
    from offconv.core.presets import PresetStore
    from offconv.gui.widgets.preset_bar import PresetBar

    presets = PresetStore(None, tmp_path / "presets").all()
    bar = PresetBar()
    qtbot.addWidget(bar)
    bar.set_presets(presets, [p.id for p in presets[:4]])
    bar.set_compact(True)
    bar._fit_chips(bar.menu_button.sizeHint().width() + 10)
    assert bar.visible_chips() == []
    bar._fit_chips(10_000)
    assert len(bar.visible_chips()) == 4


# --------------------------------------------------------------------------- #
# The window wiring
# --------------------------------------------------------------------------- #

@pytest.fixture
def window(qtbot, qapp, tmp_path, settings_path, app_settings, fake_backends, fake_converters):
    from offconv.gui import theme
    from offconv.gui.bridge import EngineBridge
    from offconv.gui.main_window import MainWindow

    bridge = EngineBridge()
    session = support.build_session(fake_converters, fake_backends, app_settings, bridge.sink,
                                    tmp_path, settings_path)
    previous_theme = theme._manager
    theme_manager = theme.ThemeManager(qapp, "system")
    theme.set_manager(theme_manager)
    win = MainWindow(session, bridge, theme_manager)
    qtbot.addWidget(win)
    win._refresh_timer.stop()
    try:
        yield win
    finally:
        win._refresh_timer.stop()
        theme.set_manager(previous_theme)
        support.close_session(session)


def test_the_header_convert_button_follows_the_queue(window, tmp_path):
    button = window.header.convert_button
    assert not button.isEnabled()

    window.add_paths(support.make_files(tmp_path / "in", ["a.pptx", "b.pptx"]))
    support.drain(window.bridge)
    window._refresh_status()

    assert button.isEnabled()
    assert "2" in button.text()


def test_the_queue_header_only_shows_with_jobs(window, tmp_path):
    assert window.queue_header.isHidden()
    window.add_paths(support.make_files(tmp_path / "in", ["a.pptx"]))
    support.drain(window.bridge)
    window._refresh_status()
    assert not window.queue_header.isHidden()


def test_adding_files_selects_the_first_group_so_the_pane_is_never_empty(window, tmp_path):
    assert window._current_group is None
    assert window.options_card.isHidden()   # no "this conversion has no options" before any file
    window.add_paths(support.make_files(tmp_path / "in", ["a.pptx", "b.pptx"]))
    support.drain(window.bridge)
    window.ensure_group_selected()          # what the queued single-shot does

    groups = window.model.groups()
    assert groups and window._current_group == groups[0]

    assert not window.options_card.isHidden()

    window.ensure_group_selected()          # a chosen group stays chosen
    assert window._current_group == groups[0]

    window.select_group(None)               # queue emptied: the card goes away again
    assert window.options_card.isHidden()
