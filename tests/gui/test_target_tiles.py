"""TargetTiles: the options pane's "Neye dönüştürülsün?" tiles and its "Tüm biçimler…" list."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from offconv import i18n
from offconv.core.registry import ConverterRegistry
from offconv.gui.widgets.target_picker import TILE_LIMIT, TargetTiles, tile_caption, tile_keys

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _turkish():
    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


@pytest.fixture
def registry(fake_backends) -> ConverterRegistry:
    reg = ConverterRegistry(fake_backends)
    reg.load()
    return reg


@pytest.fixture
def tiles(qtbot) -> TargetTiles:
    widget = TargetTiles()
    widget.resize(360, 400)
    qtbot.addWidget(widget)
    return widget


def checked(tiles: TargetTiles) -> list[tuple[str, str | None]]:
    return [tile.info.key for tile in tiles.tiles() if tile.isChecked()]


def test_the_suggested_targets_become_tiles(registry):
    keys = tile_keys(registry.targets_for("pptx"))
    assert keys[0] == ("pdf", None)                     # the category default comes first
    assert ("png", None) in keys
    assert 4 <= len(keys) <= TILE_LIMIT


def test_the_current_target_always_has_a_tile(registry):
    targets = registry.targets_for("pptx")
    keys = tile_keys(targets, ("odp", None))
    assert ("odp", None) in keys and len(keys) <= TILE_LIMIT


def test_unavailable_targets_are_not_suggested(registry, fake_backends):
    fake_backends.force("office.powerpoint", False)
    fake_backends.force("libreoffice", False)
    targets = registry.targets_for("pptx")
    available = {info.key for info in targets if info.available}
    assert set(tile_keys(targets)) <= available


def test_set_targets_checks_the_current_tile_without_a_signal(registry, tiles, qtbot):
    with qtbot.assertNotEmitted(tiles.targetChanged):
        tiles.set_targets(registry.targets_for("png"), ("webp", None))
    assert tiles.current() == ("webp", None)
    assert checked(tiles) == [("webp", None)]


def test_clicking_a_tile_emits_target_changed(registry, tiles, qtbot):
    tiles.set_targets(registry.targets_for("pptx"), ("pdf", None))
    png = next(tile for tile in tiles.tiles() if tile.info.key == ("png", None))
    with qtbot.waitSignal(tiles.targetChanged, timeout=1000) as blocker:
        qtbot.mouseClick(png, Qt.MouseButton.LeftButton)
    assert blocker.args == ["png", None]
    assert checked(tiles) == [("png", None)]


def test_clicking_the_current_tile_keeps_it_checked(registry, tiles, qtbot):
    tiles.set_targets(registry.targets_for("pptx"), ("pdf", None))
    pdf = next(tile for tile in tiles.tiles() if tile.info.key == ("pdf", None))
    with qtbot.assertNotEmitted(tiles.targetChanged):
        qtbot.mouseClick(pdf, Qt.MouseButton.LeftButton)
    assert pdf.isChecked()


def test_the_full_list_filters_and_chooses(registry, tiles, qtbot):
    tiles.set_targets(registry.targets_for("pptx"), ("pdf", None))
    tiles.open_all()
    popup = tiles.popup()
    assert popup is not None and popup.isVisible()
    everything = len(popup.entries())
    assert everything == len(registry.targets_for("pptx"))
    popup.search.setText("odp")
    matches = popup.entries()
    assert 0 < len(matches) < everything
    with qtbot.waitSignal(tiles.targetChanged, timeout=1000) as blocker:
        qtbot.keyClick(popup.search, Qt.Key.Key_Return)
    assert blocker.args == ["odp", None]
    assert not popup.isVisible()
    assert ("odp", None) in [tile.info.key for tile in tiles.tiles()]     # the choice got a tile
    assert checked(tiles) == [("odp", None)]


def test_an_unavailable_entry_asks_for_the_backend(registry, tiles, qtbot, fake_backends):
    fake_backends.force("office.word", False)
    fake_backends.force("libreoffice", False)
    targets = registry.targets_for("docx")
    missing = next(info for info in targets if not info.available)
    tiles.set_targets(targets)
    before = tiles.current()
    index = targets.index(missing)
    with qtbot.waitSignal(tiles.unavailableClicked, timeout=1000) as blocker:
        tiles._choose(index)
    assert blocker.args == [missing.target]
    assert tiles.current() == before


def test_an_empty_picker_explains_itself(tiles):
    tiles.set_targets([])
    assert tiles.current() is None
    assert tiles.empty.isVisibleTo(tiles)
    assert not tiles.all_button.isVisibleTo(tiles)


def test_retranslate_updates_the_title_and_captions(registry, tiles):
    tiles.set_targets(registry.targets_for("mp4"), ("mp4", "compress"))
    tile = next(tile for tile in tiles.tiles() if tile.info.key == ("mp4", "compress"))
    turkish = tile.caption
    i18n.set_language("en")
    tiles.retranslate()
    assert tiles.header.title_label.text() == i18n.t("forms.target.title")
    assert tile.caption == tile_caption(tile.info) and tile.caption != turkish
