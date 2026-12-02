"""Preset bar: the toolbar combo plus the pinned chips (Sections 6.1 and 6.7).

The bar lives in the *top toolbar* (Section 6.1: ``[+ Dosya] [+ Klasör]  Ön ayarlar: [▾]
[★ Ders → PDF] …``) where it has the whole window width; the combo lists every preset in
``builtin.json`` order followed by the user's own, and the pinned ones also appear as star chips.
Choosing either emits :attr:`PresetBar.presetChosen` with the preset id; "Ön ayar kaydet…" and
"Yönet…" hand the work to the shell, which opens the preset editor.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from offconv.core.presets import Preset
from offconv.gui import theme
from offconv.i18n import t

log = logging.getLogger("offconv.gui.preset_bar")

#: Text in front of a chip's name.  v2.1 draws the star as a themed icon instead of a "★ " glyph,
#: so the caption is the bare name (the constant stays for callers that compose chip texts).
CHIP_PREFIX = ""
CHIP_ICON = "star"
ELLIPSIS = "…"


class PresetChip(QToolButton):
    """One pinned preset.

    A plain ``QToolButton`` reports ``sizeHint == minimumSizeHint``, so a row of them in a pane
    that is too narrow gets squeezed uniformly and every chip degrades to "★ ...F" - the star, an
    ellipsis and one meaningless trailing letter.  This chip instead

    * keeps a floor of :attr:`MIN_CHARS` characters of the preset name in ``minimumSizeHint``, so
      the layout shrinks it only as far as a still-recognisable prefix, and
    * elides its own label from the right (never the star, never below
      :attr:`HARD_MIN_CHARS` characters) while :meth:`full_text` and the tooltip keep the whole
      name.

    ``sizeHint``/``minimumSizeHint`` are derived from the *full* name, not from what is currently
    painted, so setting the elided text cannot feed back into the layout.
    """

    MIN_CHARS = 10          # what minimumSizeHint asks the layout for
    HARD_MIN_CHARS = 3      # never show less of the name than this, whatever the width

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._name = name
        self._full = CHIP_PREFIX + name
        self.setObjectName("presetChip")
        self.setProperty("chip", "true")
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(14, 14))
        theme.set_icon(self, CHIP_ICON, "warning", 14)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        super().setText(self._full)

    # ------------------------------------------------------------------ text
    def full_text(self) -> str:
        """The chip caption with nothing elided (``"★ Ders slaytları → PDF"``)."""
        return self._full

    def preset_name(self) -> str:
        return self._name

    def _chrome(self) -> int:
        """Width the style adds around the caption (margins, frame, menu arrow)."""
        painted = QToolButton.sizeHint(self).width()
        return max(0, painted - self.fontMetrics().horizontalAdvance(self.text()))

    def elided_text(self, width: int | None = None) -> str:
        """The caption that fits into *width* (default: the chip's current width)."""
        metrics = self.fontMetrics()
        room = max(0, (self.width() if width is None else width) - self._chrome())
        if metrics.horizontalAdvance(self._full) <= room:
            return self._full
        body = metrics.elidedText(self._name, Qt.TextElideMode.ElideRight,
                                  max(0, room - metrics.horizontalAdvance(CHIP_PREFIX)))
        if len(body.rstrip(ELLIPSIS)) < self.HARD_MIN_CHARS:
            body = self._name[:self.HARD_MIN_CHARS] + ELLIPSIS
        return CHIP_PREFIX + body

    def _apply_elide(self) -> None:
        text = self.elided_text()
        if text != self.text():
            super().setText(text)

    # ------------------------------------------------------------- geometry
    def sizeHint(self) -> QSize:
        hint = QToolButton.sizeHint(self)
        return QSize(self._chrome() + self.fontMetrics().horizontalAdvance(self._full),
                     hint.height())

    def minimumSizeHint(self) -> QSize:
        hint = QToolButton.minimumSizeHint(self)
        floor = self._chrome() + self.fontMetrics().horizontalAdvance(
            CHIP_PREFIX + self._name[:self.MIN_CHARS] + ELLIPSIS)
        return QSize(min(self.sizeHint().width(), floor), hint.height())

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._apply_elide()


class PresetBar(QWidget):
    """Preset combo, pinned chips, "save as" and "manage"."""

    presetChosen = Signal(str)               # preset id
    manageRequested = Signal()
    saveAsRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._presets: list[Preset] = []
        self._pinned: list[str] = []
        self._chips: list[PresetChip] = []
        self._compact = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._label = QLabel(self)
        layout.addWidget(self._label)

        self._combo = QComboBox(self)
        self._combo.setMinimumContentsLength(12)
        self._combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo.activated.connect(self._combo_activated)
        layout.addWidget(self._combo)

        self._chip_row = QHBoxLayout()
        self._chip_row.setContentsMargins(0, 0, 0, 0)
        self._chip_row.setSpacing(6)
        layout.addLayout(self._chip_row)

        # Compact (header) mode: one "Ön ayarlar" chip whose menu lists every preset, save-as and
        # manage; the pinned chips that do not fit the header are hidden (the menu still has them).
        self._menu_button = QToolButton(self)
        self._menu_button.setObjectName("presetMenuButton")
        self._menu_button.setProperty("chip", "true")
        self._menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        theme.set_icon(self._menu_button, "layers", "muted", 14)
        self._menu = QMenu(self._menu_button)
        self._menu.aboutToShow.connect(self._fill_menu)
        self._menu_button.setMenu(self._menu)
        self._menu_button.hide()
        layout.addWidget(self._menu_button)
        layout.addStretch(1)

        self._save_button = QPushButton(self)
        self._save_button.clicked.connect(self.saveAsRequested)
        layout.addWidget(self._save_button)

        self._manage_button = QPushButton(self)
        self._manage_button.clicked.connect(self.manageRequested)
        layout.addWidget(self._manage_button)

        self.retranslate()

    # --------------------------------------------------------------- compact
    def set_compact(self, compact: bool) -> None:
        """Toolbar mode: only "Ön ayarlar: [▾]" and the chips, as drawn in Section 6.1.

        The two push buttons duplicate what the options pane ("Ön ayar kaydet…") and
        Araçlar ▸ Ön ayarlar… already offer, and they are exactly the ~190 px the chips need to
        stay readable at the 940 px minimum window width.
        """
        self._compact = bool(compact)
        self._save_button.setVisible(not self._compact)
        self._manage_button.setVisible(not self._compact)
        self._label.setVisible(not self._compact)
        self._combo.setVisible(not self._compact)
        self._menu_button.setVisible(self._compact)
        self._fit_chips(self.width())
        self.updateGeometry()

    def is_compact(self) -> bool:
        return self._compact

    @property
    def menu_button(self) -> QToolButton:
        """The compact mode's "Ön ayarlar" button (its menu lists every preset)."""
        return self._menu_button

    def _fill_menu(self) -> None:
        """(Re)build the compact menu: pinned first, then the rest, then save-as / manage."""
        self._menu.clear()
        pinned = [p for p in (self.preset(pid) for pid in self._pinned) if p is not None]
        others = [p for p in self._presets if p.id not in self._pinned]
        if pinned:
            self._menu.addSection(t("gui.header.pinned"))
            for preset in pinned:
                self._add_menu_entry(preset)
        if others:
            self._menu.addSection(t("gui.header.all_presets"))
            for preset in others:
                self._add_menu_entry(preset)
        self._menu.addSeparator()
        save = self._menu.addAction(theme.icon("save", "muted", 16), t("gui.header.save_preset"))
        save.triggered.connect(self.saveAsRequested)
        manage = self._menu.addAction(theme.icon("settings", "muted", 16), t("gui.header.manage_presets"))
        manage.triggered.connect(self.manageRequested)

    def _add_menu_entry(self, preset: Preset) -> None:
        target = str(preset.target or "")
        icon = theme.file_badge_icon(target, 16) if target else theme.icon(CHIP_ICON, "warning", 16)
        text = preset.display_name()
        if preset.hotkey:
            text = f"{text}\tCtrl+{preset.hotkey}"
        action = self._menu.addAction(icon, text)
        action.setToolTip(self._tooltip(preset))
        action.setProperty("preset_id", preset.id)
        action.triggered.connect(lambda _checked=False, pid=preset.id: self.presetChosen.emit(pid))

    def menu_actions(self) -> list:
        """The compact menu's preset entries, freshly built (tests)."""
        self._fill_menu()
        return [a for a in self._menu.actions() if a.property("preset_id")]

    # ------------------------------------------------------------ overflow
    def _fit_chips(self, width: int) -> None:
        """Compact mode: show the chips that fit whole, in order; hide the rest."""
        if not self._compact:
            for chip in self._chips:
                chip.setVisible(True)
            return
        spacing = self._chip_row.spacing()
        room = width - self._menu_button.sizeHint().width() - spacing
        used = 0
        overflow = False
        for chip in self._chips:
            need = chip.sizeHint().width() + (spacing if used else 0)
            if overflow or used + need > room:
                overflow = True
                chip.setVisible(False)
                continue
            chip.setVisible(True)
            used += need

    def visible_chips(self) -> list[PresetChip]:
        return [chip for chip in self._chips if not chip.isHidden()]

    def minimumSizeHint(self) -> QSize:
        if self._compact:
            return self._menu_button.sizeHint()
        return super().minimumSizeHint()

    def sizeHint(self) -> QSize:
        if not self._compact:
            return super().sizeHint()
        spacing = self._chip_row.spacing()
        width = self._menu_button.sizeHint().width() + sum(
            chip.sizeHint().width() + spacing for chip in self._chips)
        return QSize(width + spacing, self._menu_button.sizeHint().height())

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._fit_chips(event.size().width())

    # ----------------------------------------------------------------- model
    def set_presets(self, presets: Sequence[Preset], pinned: Iterable[str] | None = None) -> None:
        """Fill the combo and rebuild the chips (*pinned* wins over each preset's own flag)."""
        self._presets = list(presets)
        known = {preset.id for preset in self._presets}
        if pinned is None:
            self._pinned = [preset.id for preset in self._presets if preset.pinned]
        else:
            self._pinned = [pid for pid in pinned if pid in known]
        self._rebuild()

    def presets(self) -> list[Preset]:
        return list(self._presets)

    def pinned(self) -> list[str]:
        return list(self._pinned)

    def preset(self, preset_id: str) -> Preset | None:
        for preset in self._presets:
            if preset.id == preset_id:
                return preset
        return None

    def _rebuild(self) -> None:
        self._combo.blockSignals(True)
        try:
            self._combo.clear()
            self._combo.addItem(t("forms.preset.none"), userData="")
            for preset in self._presets:
                self._combo.addItem(preset.display_name(), userData=preset.id)
                index = self._combo.count() - 1
                self._combo.setItemData(index, self._tooltip(preset), Qt.ItemDataRole.ToolTipRole)
            self._combo.setCurrentIndex(0)
        finally:
            self._combo.blockSignals(False)

        while self._chip_row.count():
            item = self._chip_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._chips.clear()
        for preset_id in self._pinned:
            preset = self.preset(preset_id)
            if preset is None:
                continue
            chip = PresetChip(preset.display_name(), self)
            chip.setToolTip(self._tooltip(preset))
            chip.setProperty("preset_id", preset.id)
            chip.clicked.connect(lambda _checked=False, pid=preset.id: self.presetChosen.emit(pid))
            self._chip_row.addWidget(chip)
            self._chips.append(chip)
        self._fit_chips(self.width())
        self.updateGeometry()

    @staticmethod
    def _tooltip(preset: Preset) -> str:
        if preset.hotkey:
            return t("forms.preset.pinned_tip", name=preset.display_name(), hotkey=preset.hotkey)
        return preset.display_name()

    # ---------------------------------------------------------------- chips
    def chips(self) -> list[PresetChip]:
        """The pinned chip buttons, in display order."""
        return list(self._chips)

    @property
    def combo(self) -> QComboBox:
        return self._combo

    def select(self, preset_id: str | None) -> None:
        """Select *preset_id* in the combo without emitting ``presetChosen``."""
        index = self._combo.findData(preset_id or "")
        self._combo.blockSignals(True)
        try:
            self._combo.setCurrentIndex(max(index, 0))
        finally:
            self._combo.blockSignals(False)

    def _combo_activated(self, index: int) -> None:
        preset_id = self._combo.itemData(index) or ""
        if preset_id:
            self.presetChosen.emit(str(preset_id))

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self._label.setText(t("forms.preset.label"))
        self._label.setToolTip(t("forms.preset.label"))
        self._save_button.setText(t("forms.save_preset"))
        self._save_button.setToolTip(t("forms.save_preset_tip"))
        self._manage_button.setText(t("forms.preset.manage"))
        self._combo.setToolTip(t("forms.preset.label"))
        self._menu_button.setText(t("gui.header.presets_menu"))
        self._menu_button.setToolTip(t("forms.preset.label"))
        current = self._combo.currentData()
        self._rebuild()
        self.select(str(current) if current else None)
        self.set_compact(self._compact)
