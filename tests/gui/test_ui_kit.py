"""The v2.1 building blocks (``gui/widgets/ui_kit.py``)."""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.gui


@pytest.fixture
def manager(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    from offconv.gui import theme

    previous = theme._manager
    theme_manager = theme.ThemeManager(qapp, "light")
    theme.set_manager(theme_manager)
    theme_manager.apply()
    try:
        yield theme_manager
    finally:
        theme.set_manager(previous)
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
        else:  # pragma: no cover - Qt < 6.8
            hints.setColorScheme(Qt.ColorScheme.Unknown)
        qapp.setStyleSheet("")


def test_space_follows_the_4px_grid():
    from offconv.gui.widgets import ui_kit

    assert ui_kit.space() == 4
    assert ui_kit.space(4) == 16


def test_card_has_role_header_and_body(qtbot, manager):
    from PySide6.QtWidgets import QLabel

    from offconv.gui.widgets.ui_kit import Card

    card = Card("Seçenekler", "Bu dönüşümün ayarları")
    qtbot.addWidget(card)
    card.body.addWidget(QLabel("x"))
    assert card.property("role") == "card"
    assert card.header is not None
    assert card.header.title_label.text() == "Seçenekler"
    assert card.header.title_label.property("role") == "title"
    card.set_selected(True)
    assert card.is_selected()
    card.set_interactive(True)
    assert card.property("interactive") is True
    count = card.outer.count()
    card.expand_body()
    assert card.outer.count() == count - 1          # the trailing stretch is gone
    plain = Card()
    qtbot.addWidget(plain)
    assert plain.header is None


def test_section_header_toggles_its_subtitle(qtbot, manager):
    from offconv.gui.widgets.ui_kit import IconButton, SectionHeader

    header = SectionHeader("Çıktı")
    qtbot.addWidget(header)
    header.show()
    assert not header.subtitle_label.isVisible()
    header.set_subtitle("Nereye kaydedilsin?")
    assert header.subtitle_label.isVisible()
    button = header.add_action(IconButton("more", "Daha fazla"))
    assert button.parent() is header


def test_pill_states(qtbot, manager):
    from offconv.gui.widgets.ui_kit import PILL_STATES, Pill

    pill = Pill("Sırada", "queued")
    qtbot.addWidget(pill)
    assert pill.state() == "queued"
    for state in PILL_STATES:
        pill.set_state(state, state.title())
        assert pill.property("pill") == state
        assert pill.text() == state.title()


def test_category_chip_and_file_badge(qtbot, manager):
    from offconv.core.formats import Category
    from offconv.gui.widgets.ui_kit import CategoryChip, FileBadge

    chip = CategoryChip("PDF", "pdf")
    qtbot.addWidget(chip)
    assert chip.property("chip") == "category"
    assert chip.property("category") == Category.PDF.value
    chip.set_category("docx")
    assert chip.property("category") == Category.DOCUMENT.value

    badge = FileBadge("docx", 24)
    qtbot.addWidget(badge)
    assert badge.size().width() == 24
    assert not badge.pixmap().isNull()
    badge.set_format(Category.IMAGE, 32)
    assert badge.value() is Category.IMAGE
    assert badge.size().width() == 32


def test_icon_button_retints_with_the_theme(qtbot, manager):
    from offconv.gui.widgets.ui_kit import IconButton

    button = IconButton("settings", "Ayarlar")
    qtbot.addWidget(button)
    assert button.icon_name() == "settings"
    assert button.toolTip() == "Ayarlar"
    before = button.icon().cacheKey()
    manager.set_mode("dark")
    assert button.icon().cacheKey() != before
    button.set_icon_name("history")
    assert button.icon_name() == "history"


def test_segmented_control_is_exclusive(qtbot, manager):
    from offconv.gui.widgets.ui_kit import SegmentedControl

    control = SegmentedControl()
    qtbot.addWidget(control)
    for text, data in (("Aynı klasör", "same"), ("Klasör seç", "folder"), ("Alt klasör", "sub")):
        control.add_segment(text, data)
    assert control.count() == 3
    assert control.current_index() == 0
    assert [b.property("segment") for b in control.buttons()] == ["first", "middle", "last"]
    with qtbot.waitSignal(control.currentChanged) as blocker:
        control.buttons()[2].click()
    assert blocker.args == [2]
    assert control.current_data() == "sub"
    assert control.set_current_data("folder")
    assert control.current_index() == 1
    assert not control.set_current_data("nope")
    control.set_texts(["A", "B", "C"])
    assert control.buttons()[0].text() == "A"


def test_toggle_switch_toggles_and_repaints_on_theme_change(qtbot, manager):
    from offconv.gui.widgets.ui_kit import ToggleSwitch

    switch = ToggleSwitch("Sağ tık menüsü")
    qtbot.addWidget(switch)
    assert not switch.isChecked()
    assert switch.sizeHint().width() > ToggleSwitch.TRACK_W
    switch.click()                     # hidden -> no animation, jumps to the end state
    assert switch.isChecked()
    assert switch.property("offset") == 1.0
    switch.show()
    qtbot.waitExposed(switch)
    switch.click()
    qtbot.waitUntil(lambda: switch.property("offset") == 0.0, timeout=2000)
    light = switch.grab().toImage()
    manager.set_mode("dark")
    dark = switch.grab().toImage()
    assert light != dark


def test_empty_state_and_divider(qtbot, manager):
    from offconv.gui.widgets.ui_kit import Divider, EmptyState

    empty = EmptyState("sliders", "", "Bu dönüşümün ayarı yok.")
    qtbot.addWidget(empty)
    assert not empty.icon_label.pixmap().isNull()
    empty.set_texts("Başlık", "metin")
    assert empty.title_label.text() == "Başlık"
    divider = Divider()
    qtbot.addWidget(divider)
    assert divider.height() == 1


def test_variants_roles_and_table_style(qtbot, manager):
    from PySide6.QtWidgets import QLabel, QPushButton, QTableWidget, QTreeWidget

    from offconv.gui.widgets import ui_kit

    button = QPushButton("Dönüştür")
    qtbot.addWidget(button)
    ui_kit.set_variant(button, "primary", "large")
    assert (button.property("variant"), button.property("scale")) == ("primary", "large")
    title = QLabel("x")
    qtbot.addWidget(title)
    ui_kit.set_role(title, "title")
    assert title.property("role") == "title"
    caption = ui_kit.label("y", "caption")
    qtbot.addWidget(caption)
    assert caption.property("role") == "caption"

    table = QTableWidget(3, 2)
    qtbot.addWidget(table)
    ui_kit.style_table(table)
    assert not table.showGrid()
    assert table.verticalHeader().defaultSectionSize() == ui_kit.ROW_HEIGHT
    tree = QTreeWidget()
    qtbot.addWidget(tree)
    ui_kit.style_table(tree)
    assert tree.uniformRowHeights()


def test_the_stylesheet_styles_the_building_blocks(manager):
    css = manager.stylesheet()
    for selector in ('QPushButton[variant="primary"]', 'QPushButton[variant="ghost"]',
                     'QPushButton[variant="danger"]', 'QLabel[role="title"]', 'QLabel[pill="running"]',
                     'QFrame[role="card"]', 'QFrame[role="segmented"]', 'QProgressBar[variant="success"]'):
        assert selector in css, selector
