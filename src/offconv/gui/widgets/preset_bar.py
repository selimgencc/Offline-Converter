"""Preset bar: the toolbar combo plus the pinned chips (Sections 6.1 and 6.7).

The combo lists every preset in ``builtin.json`` order followed by the user's own; the pinned ones
also appear as star chips.  Choosing either emits :attr:`PresetBar.presetChosen` with the preset id;
"Ön ayar kaydet…" and "Yönet…" hand the work to the shell, which opens the preset editor.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QToolButton, QWidget

from offconv.core.presets import Preset
from offconv.i18n import t

log = logging.getLogger("offconv.gui.preset_bar")

CHIP_PREFIX = "★ "          # the star of the "[* Ders -> PDF]" chips


class PresetBar(QWidget):
    """Preset combo, pinned chips, "save as" and "manage"."""

    presetChosen = Signal(str)               # preset id
    manageRequested = Signal()
    saveAsRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._presets: list[Preset] = []
        self._pinned: list[str] = []
        self._chips: list[QToolButton] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._label = QLabel(self)
        layout.addWidget(self._label)

        self._combo = QComboBox(self)
        self._combo.setMinimumContentsLength(16)
        self._combo.activated.connect(self._combo_activated)
        layout.addWidget(self._combo)

        self._chip_row = QHBoxLayout()
        self._chip_row.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self._chip_row)
        layout.addStretch(1)

        self._save_button = QPushButton(self)
        self._save_button.clicked.connect(self.saveAsRequested)
        layout.addWidget(self._save_button)

        self._manage_button = QPushButton(self)
        self._manage_button.clicked.connect(self.manageRequested)
        layout.addWidget(self._manage_button)

        self.retranslate()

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
            chip = QToolButton(self)
            chip.setText(CHIP_PREFIX + preset.display_name())
            chip.setToolTip(self._tooltip(preset))
            chip.setAutoRaise(True)
            chip.setProperty("preset_id", preset.id)
            chip.clicked.connect(lambda _checked=False, pid=preset.id: self.presetChosen.emit(pid))
            self._chip_row.addWidget(chip)
            self._chips.append(chip)

    @staticmethod
    def _tooltip(preset: Preset) -> str:
        if preset.hotkey:
            return t("forms.preset.pinned_tip", name=preset.display_name(), hotkey=preset.hotkey)
        return preset.display_name()

    # ---------------------------------------------------------------- chips
    def chips(self) -> list[QToolButton]:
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
        self._save_button.setText(t("forms.save_preset"))
        self._save_button.setToolTip(t("forms.save_preset_tip"))
        self._manage_button.setText(t("forms.preset.manage"))
        current = self._combo.currentData()
        self._rebuild()
        self.select(str(current) if current else None)
