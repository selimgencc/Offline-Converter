"""The widget shown on a group row: icon, label + count, target picker and route badge (Section 6.2).

The target combo is *injected*: :class:`~offconv.gui.widgets.target_picker.TargetPicker` belongs to
the forms half of the GUI, so the header only speaks its contract
(``set_targets(targets, current)``, ``current()``, ``targetChanged(str, object)``, ``retranslate()``)
and falls back to :class:`SimpleTargetPicker` when the real one is not importable.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QSizePolicy, QWidget

from offconv.core.converter import Fidelity
from offconv.core.formats import Category
from offconv.gui import theme
from offconv.i18n import t

log = logging.getLogger("offconv.gui.group_header")

try:  # the forms half owns the real picker; the shell has to run without it
    from offconv.gui.widgets.target_picker import entry_text as _entry_text
    from offconv.gui.widgets.target_picker import short_text as _short_text
except ImportError:  # pragma: no cover - only while the forms half is not on disk
    def _short_text(info: Any) -> str:
        return str(info.target).upper()

    def _entry_text(info: Any) -> str:
        return str(info.label)


class SimpleTargetPicker(QWidget):
    """Minimal stand-in for ``TargetPicker`` (same signals and methods, no sections)."""

    targetChanged = Signal(str, object)
    unavailableClicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._combo = QComboBox(self)
        self._combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        layout.addWidget(self._combo)
        self._targets: list[Any] = []
        self._combo.currentIndexChanged.connect(self._on_index_changed)

    def set_targets(self, targets: list[Any], current: tuple[str, str | None] | None = None) -> None:
        self._targets = list(targets)
        self._combo.blockSignals(True)
        self._combo.clear()
        for info in self._targets:
            # Short in the closed combo, the full label in the tooltip: ``info.label`` can be
            # "PDF - slayt, dinleyici notu veya not sayfası", which no group header can show.
            self._combo.addItem(theme.file_badge_icon(info.target, 16), _short_text(info), (info.target, info.op))
            row = self._combo.count() - 1
            tip = _entry_text(info)
            if not info.available:
                tip = f"{tip}\n" + t("gui.group.needs", backend=", ".join(info.missing_backends))
            self._combo.setItemData(row, tip, Qt.ItemDataRole.ToolTipRole)
        if current is not None:
            index = self._combo.findData(current)
            if index < 0:
                self._combo.addItem(self._fallback_label(current), current)
                index = self._combo.count() - 1
            self._combo.setCurrentIndex(index)
        self._combo.blockSignals(False)
        self._sync_tooltip()

    def _sync_tooltip(self) -> None:
        tip = self._combo.itemData(self._combo.currentIndex(), Qt.ItemDataRole.ToolTipRole)
        self._combo.setToolTip(str(tip) if tip else self._combo.currentText())

    @staticmethod
    def _fallback_label(current: tuple[str, str | None]) -> str:
        from offconv.gui.models.queue_model import target_label

        return target_label(current[0], current[1])

    def current(self) -> tuple[str, str | None] | None:
        data = self._combo.currentData()
        return (str(data[0]), data[1]) if data else None

    def _on_index_changed(self, _index: int) -> None:
        self._sync_tooltip()
        data = self._combo.currentData()
        if data:
            self.targetChanged.emit(str(data[0]), data[1])

    def retranslate(self) -> None:
        self.set_targets(self._targets, self.current())


def make_picker(parent: QWidget | None = None) -> QWidget:
    """The real :class:`TargetPicker` when the forms half is on disk, else the simple fallback."""
    try:
        from offconv.gui.widgets.target_picker import TargetPicker
    except ImportError:
        return SimpleTargetPicker(parent)
    return TargetPicker(parent)


class GroupHeader(QFrame):
    """``▣ Sunumlar (2)  →  [PDF ▾]  PowerPoint · native``."""

    targetChanged = Signal(str, object)     # target id, op or None
    unavailableClicked = Signal(str)        # backend id (the shell opens the Backends dialog)
    routeClicked = Signal()                 # the red "needs Microsoft Word" badge was clicked

    def __init__(self, parent: QWidget | None = None, *,
                 picker_factory: Callable[[QWidget | None], QWidget] | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("groupHeader")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._category: Category | None = None
        self._count = 0
        self._route_text = ""
        self._fidelity: Fidelity | None = None
        self._missing: tuple[str, ...] = ()

        gap = max(4, self.fontMetrics().height() // 2)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(gap, gap // 2, gap, gap // 2)
        layout.setSpacing(gap)

        self._icon = QLabel(self)
        self._icon.setObjectName("groupIcon")
        self._title = QLabel(self)
        self._title.setObjectName("groupTitle")
        self._arrow = QLabel("→", self)
        self._arrow.setObjectName("groupArrow")
        factory = picker_factory or make_picker
        self.picker = factory(self)
        self.picker.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._route = QLabel(self)
        self._route.setObjectName("groupRoute")
        self._route.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        layout.addWidget(self._icon)
        layout.addWidget(self._title)
        layout.addWidget(self._arrow)
        layout.addWidget(self.picker)
        layout.addWidget(self._route)
        layout.addStretch(1)

        signal = getattr(self.picker, "targetChanged", None)
        if signal is not None:
            signal.connect(self.targetChanged)
        unavailable = getattr(self.picker, "unavailableClicked", None)
        if unavailable is not None:
            unavailable.connect(self.unavailableClicked)

    # ------------------------------------------------------------------ data
    def set_group(self, category: Category, count: int) -> None:
        """Category icon and ``Sunumlar (2)`` label."""
        self._category = category
        self._count = count
        self._apply_title()

    def set_targets(self, targets: list[Any], current: tuple[str, str | None] | None) -> None:
        setter = getattr(self.picker, "set_targets", None)
        if setter is not None:
            setter(targets, current)

    def current_target(self) -> tuple[str, str | None] | None:
        getter = getattr(self.picker, "current", None)
        return getter() if getter is not None else None

    def set_route(self, route_text: str, fidelity: Fidelity | None, missing: tuple[str, ...] = ()) -> None:
        """Route badge: green/plain when native, amber for a basic route, red when a backend is missing."""
        self._route_text = route_text
        self._fidelity = fidelity
        self._missing = tuple(missing)
        self._apply_route()

    # --------------------------------------------------------------- painting
    def _apply_title(self) -> None:
        if self._category is None:
            self._title.setText("")
            return
        self._title.setText(t("gui.group.label", label=t(self._category.label_key), count=self._count))
        self._icon.setPixmap(theme.file_badge(self._category, self._icon_size()))

    def _icon_size(self) -> int:
        return max(12, self.fontMetrics().height())

    def _apply_route(self) -> None:
        if self._missing:
            backends = ", ".join(self._missing)
            self._route.setText(t("gui.group.needs", backend=backends))
            self._route.setObjectName("badgeDanger")
            self._route.setToolTip(t("gui.group.needs_tip", backend=backends))
        else:
            text = self._route_text
            if self._fidelity is not None:
                text = f"{text} · {t(self._fidelity.label_key)}" if text else t(self._fidelity.label_key)
            self._route.setText(text)
            self._route.setObjectName("badgeWarning" if self._fidelity is Fidelity.BASIC else "chip")
            self._route.setToolTip(text)
        self._route.setVisible(bool(self._route.text()))
        self._restyle(self._route)

    @staticmethod
    def _restyle(widget: QWidget) -> None:
        """Re-evaluate the QSS for a widget whose objectName just changed."""
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        if self._missing and self._route.geometry().contains(event.position().toPoint()):
            self.routeClicked.emit()
            return
        super().mouseDoubleClickEvent(event)

    def retranslate(self) -> None:
        self._apply_title()
        self._apply_route()
        retranslate = getattr(self.picker, "retranslate", None)
        if retranslate is not None:
            retranslate()
