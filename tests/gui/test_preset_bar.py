"""PresetBar: the 26 built-ins in the combo, the pinned ones as chips."""
from __future__ import annotations

import pytest

from offconv import i18n
from offconv.core.presets import PresetStore, load_builtin
from offconv.core.settings import DEFAULT_PINNED
from offconv.gui.widgets.preset_bar import CHIP_PREFIX, PresetBar

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _turkish():
    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


@pytest.fixture
def store(tmp_path) -> PresetStore:
    """The built-in presets with an empty user folder."""
    return PresetStore(None, tmp_path / "presets")


@pytest.fixture
def bar(qtbot) -> PresetBar:
    widget = PresetBar()
    qtbot.addWidget(widget)
    return widget


def combo_ids(bar: PresetBar) -> list[str]:
    return [bar.combo.itemData(row) for row in range(bar.combo.count())]


# --------------------------------------------------------------------------- #
# Listing
# --------------------------------------------------------------------------- #

def test_the_builtins_are_listed_in_order(bar, store):
    presets = store.all()
    bar.set_presets(presets, DEFAULT_PINNED)
    assert len(presets) == 26
    assert combo_ids(bar) == ["", *[preset.id for preset in presets]]
    assert bar.combo.itemText(0) == i18n.t("forms.preset.none")
    assert bar.combo.itemText(1) == presets[0].display_name()


def test_the_display_names_come_from_the_json(bar, store):
    bar.set_presets(store.all(), [])
    builtin = {preset.id: preset for preset in load_builtin()}
    assert builtin["lecture-pdf"].display_name("tr") == "Ders slaytları → PDF"
    assert bar.combo.itemText(combo_ids(bar).index("lecture-pdf")) == builtin["lecture-pdf"].display_name()


def test_an_empty_list_leaves_only_the_placeholder(bar):
    bar.set_presets([], [])
    assert combo_ids(bar) == [""]
    assert bar.chips() == []


# --------------------------------------------------------------------------- #
# Pinned chips
# --------------------------------------------------------------------------- #

def test_the_settings_pin_list_becomes_the_chips(bar, store):
    bar.set_presets(store.all(), DEFAULT_PINNED)
    assert bar.pinned() == DEFAULT_PINNED
    assert [chip.text() for chip in bar.chips()] == [
        CHIP_PREFIX + store.get(pid).display_name() for pid in DEFAULT_PINNED]


def test_without_a_pin_list_the_preset_flags_decide(bar, store):
    bar.set_presets(store.all(), None)
    assert bar.pinned() == [preset.id for preset in store.all() if preset.pinned]


def test_an_unknown_pinned_id_is_dropped(bar, store):
    bar.set_presets(store.all(), ["heic-jpg", "does-not-exist"])
    assert bar.pinned() == ["heic-jpg"]
    assert len(bar.chips()) == 1


def test_a_hotkey_is_shown_in_the_chip_tooltip(bar, store):
    bar.set_presets(store.all(), ["lecture-pdf"])
    assert "Ctrl+1" in bar.chips()[0].toolTip()


# --------------------------------------------------------------------------- #
# Choosing
# --------------------------------------------------------------------------- #

def test_clicking_a_chip_emits_the_preset_id(bar, store, qtbot):
    bar.set_presets(store.all(), DEFAULT_PINNED)
    with qtbot.waitSignal(bar.presetChosen, timeout=1000) as blocker:
        bar.chips()[0].click()
    assert blocker.args[0] == DEFAULT_PINNED[0]


def test_choosing_from_the_combo_emits_the_preset_id(bar, store, qtbot):
    bar.set_presets(store.all(), [])
    row = combo_ids(bar).index("heic-jpg")
    with qtbot.waitSignal(bar.presetChosen, timeout=1000) as blocker:
        bar._combo_activated(row)
    assert blocker.args[0] == "heic-jpg"


def test_the_placeholder_row_chooses_nothing(bar, store, qtbot):
    bar.set_presets(store.all(), [])
    with qtbot.assertNotEmitted(bar.presetChosen):
        bar._combo_activated(0)


def test_select_does_not_emit(bar, store, qtbot):
    bar.set_presets(store.all(), [])
    with qtbot.assertNotEmitted(bar.presetChosen):
        bar.select("web-image")
    assert bar.combo.currentData() == "web-image"


def test_the_two_buttons_only_ask_the_shell(bar, store, qtbot):
    bar.set_presets(store.all(), [])
    with qtbot.waitSignal(bar.saveAsRequested, timeout=1000):
        bar._save_button.click()
    with qtbot.waitSignal(bar.manageRequested, timeout=1000):
        bar._manage_button.click()


# --------------------------------------------------------------------------- #
# i18n
# --------------------------------------------------------------------------- #

def test_retranslate_switches_the_names_and_keeps_the_selection(bar, store):
    bar.set_presets(store.all(), DEFAULT_PINNED)
    bar.select("lecture-pdf")
    turkish = bar.chips()[0].text()
    i18n.set_language("en")
    bar.retranslate()
    assert bar.chips()[0].text() != turkish
    assert bar.chips()[0].text() == CHIP_PREFIX + "Lecture slides → PDF"
    assert bar.combo.currentData() == "lecture-pdf"
    assert bar._manage_button.text() == i18n.t("forms.preset.manage")
