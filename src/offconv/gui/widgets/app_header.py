"""The header bar of the main window (UI_REFRESH 5.1), replacing the v2.0 toolbar.

``[mark] Offline Converter  [Dosya ekle] [Klasör ekle] │ ★ chips … [Ön ayarlar ▾]   ⏱ ⚙ ◐ ?  [▶ 12 dosyayı dönüştür]``

Every button is bound to one of the window's :class:`QAction` objects (``setDefaultAction``), so
shortcuts, enabled states and icons stay in one place; the header only lays them out.  The big
primary button is the one obvious next step: "N dosyayı dönüştür", and "Durdur" while a batch runs.
"""
from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from offconv import APP_NAME
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import set_variant
from offconv.i18n import t

log = logging.getLogger("offconv.gui.app_header")

MARK_SIZE = 30
ICON_SIZE = 18


class AppMark(QWidget):
    """The app's mark: an accent rounded square with the convert glyph."""

    def __init__(self, size: int = MARK_SIZE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        theme.manager().changed.connect(self.update)

    def paintEvent(self, _event: Any) -> None:
        manager = theme.manager()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(0, 0, self._size, self._size)
            gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
            accent = manager.color("accent")
            gradient.setColorAt(0.0, theme.mix(accent, "#ffffff", 0.18))
            gradient.setColorAt(1.0, manager.color("accent_hover") if not manager.dark else accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawRoundedRect(rect, self._size * 0.28, self._size * 0.28)
            glyph = round(self._size * 0.6)
            pixmap = manager.pixmap("convert", "accent_text", glyph, self.devicePixelRatioF())
            painter.drawPixmap(QPointF((self._size - glyph) / 2, (self._size - glyph) / 2), pixmap)
        finally:
            painter.end()


def _divider(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("headerDivider")
    line.setFixedSize(1, 24)
    return line


class AppHeader(QWidget):
    """Brand, add buttons, preset chips, ghost icon buttons and the primary *Dönüştür* button."""

    convertClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("appHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(16, 10, 16, 10)
        self._row.setSpacing(8)

        self.mark = AppMark(MARK_SIZE, self)
        self.name_label = QLabel(APP_NAME, self)
        self.name_label.setObjectName("appName")
        self._row.addWidget(self.mark)
        self._row.addWidget(self.name_label)
        self._row.addSpacing(12)

        self._add_buttons: list[QToolButton] = []
        self._preset_slot = QHBoxLayout()
        self._preset_slot.setContentsMargins(0, 0, 0, 0)
        self._icon_row = QHBoxLayout()
        self._icon_row.setContentsMargins(0, 0, 0, 0)
        self._icon_row.setSpacing(2)
        self._add_row = QHBoxLayout()
        self._add_row.setContentsMargins(0, 0, 0, 0)
        self._add_row.setSpacing(8)
        self._row.addLayout(self._add_row)
        self._divider = _divider(self)
        self._row.addSpacing(4)
        self._row.addWidget(self._divider)
        self._row.addSpacing(4)
        self._row.addLayout(self._preset_slot, 1)
        self._row.addLayout(self._icon_row)
        self._row.addSpacing(8)

        self.convert_button = QPushButton(self)
        self.convert_button.setObjectName("convertButton")
        self.convert_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.convert_button.setAutoDefault(False)
        self.convert_button.setDefault(False)
        self.convert_button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.convert_button.clicked.connect(self.convertClicked)
        set_variant(self.convert_button, "primary", "large")
        theme.set_icon(self.convert_button, "play", "accent_text", ICON_SIZE)
        self._row.addWidget(self.convert_button)
        self._running = False
        self._icon_buttons: list[QToolButton] = []
        self.preset_bar: QWidget | None = None

    # ---------------------------------------------------------------- content
    def add_action_button(self, action: QAction) -> QToolButton:
        """A secondary "Dosya ekle"-style button (icon + the action's icon text)."""
        button = QToolButton(self)
        button.setDefaultAction(action)
        button.setObjectName(f"headerButton_{action.objectName()}")
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        set_variant(button, "secondary")
        self._add_row.addWidget(button)
        self._add_buttons.append(button)
        return button

    def set_preset_bar(self, widget: QWidget) -> None:
        self.preset_bar = widget
        widget.setParent(self)
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._preset_slot.addWidget(widget)

    def add_icon_button(self, action: QAction) -> QToolButton:
        """A square ghost button for a secondary action (history, settings, theme, help)."""
        button = QToolButton(self)
        button.setDefaultAction(action)
        button.setObjectName(f"headerIcon_{action.objectName()}")
        button.setProperty("variant", "icon")
        button.setAutoRaise(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self._icon_row.addWidget(button)
        self._icon_buttons.append(button)
        return button

    def icon_buttons(self) -> list[QToolButton]:
        return list(self._icon_buttons)

    def add_buttons(self) -> list[QToolButton]:
        return list(self._add_buttons)

    # ---------------------------------------------------------------- convert
    def set_convert_state(self, *, running: bool, count: int, enabled: bool, shortcut: str = "") -> None:
        """"12 dosyayı dönüştür" (primary) or "Durdur" (danger) while a batch runs."""
        if running != self._running:
            self._running = running
            set_variant(self.convert_button, "danger" if running else "primary", "large")
            theme.set_icon(self.convert_button, "stop" if running else "play", "accent_text", ICON_SIZE)
        if running:
            text = t("gui.header.stop")
        elif count == 1:
            text = t("gui.header.convert_one")
        elif count > 1:
            text = t("gui.header.convert_n", count=count)
        else:
            text = t("gui.header.convert")
        if self.convert_button.text() != text:
            self.convert_button.setText(text)
        self.convert_button.setEnabled(enabled)
        tip_action = t("gui.action.cancel") if running else t("gui.action.start")
        hint = "Esc" if running else shortcut
        self.convert_button.setToolTip(f"{tip_action}  {hint}".strip())

    def is_running(self) -> bool:
        return self._running

    # ----------------------------------------------------------------- layout
    @staticmethod
    def _full_width(button: QToolButton) -> int:
        """Width of an add button with its caption (stable whether or not it is shown now)."""
        action = button.defaultAction()
        text = action.iconText() if action is not None else button.text()
        return button.fontMetrics().horizontalAdvance(text) + ICON_SIZE + 40

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._fit(event.size().width())

    def _fit(self, width: int) -> None:
        """Narrow windows first drop the app name, then the add buttons' captions."""
        fixed = (MARK_SIZE + 32 + 12 + 24 + 8
                 + sum(b.sizeHint().width() + 2 for b in self._icon_buttons)
                 + self.convert_button.sizeHint().width() + 16)
        preset_floor = 0
        if self.preset_bar is not None:
            preset_floor = self.preset_bar.minimumSizeHint().width() + 160
        name = self.name_label.sizeHint().width() + 8
        texts = sum(self._full_width(b) + 8 for b in self._add_buttons)
        show_name = width >= fixed + name + texts + preset_floor
        self.name_label.setVisible(show_name)
        compact_buttons = width < fixed + texts + preset_floor - 40
        style = (Qt.ToolButtonStyle.ToolButtonIconOnly if compact_buttons
                 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for button in self._add_buttons:
            if button.toolButtonStyle() != style:
                button.setToolButtonStyle(style)
