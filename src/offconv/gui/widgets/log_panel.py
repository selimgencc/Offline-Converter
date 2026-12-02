"""Ring-buffer log viewer with a level filter and "Open log file" (Section 6.1)."""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from offconv import log as applog
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import set_variant
from offconv.i18n import t

log = logging.getLogger("offconv.gui.log_panel")

LEVELS: tuple[tuple[str, int], ...] = (
    ("DEBUG", logging.DEBUG), ("INFO", logging.INFO), ("WARNING", logging.WARNING),
    ("ERROR", logging.ERROR),
)
MAX_LINES = 2000


class LogPanel(QWidget):
    """Shows the in-memory ring buffer; new lines arrive through ``EngineBridge.logLine``."""

    openLogFolderRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("logPanel")
        self._min_level = logging.INFO
        self._lines: deque[tuple[int, str]] = deque(maxlen=MAX_LINES)

        unit = self.fontMetrics().height()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(unit // 2, unit // 4, unit // 2, unit // 4)
        outer.setSpacing(unit // 4)

        row = QHBoxLayout()
        row.setSpacing(unit // 2)
        self._level_label = QLabel(self)
        self._level_combo = QComboBox(self)
        for name, value in LEVELS:
            self._level_combo.addItem(name, value)
        self._level_combo.setCurrentIndex(1)
        self._level_combo.currentIndexChanged.connect(self._on_level_changed)
        self._open_button = QPushButton(self)
        self._open_button.clicked.connect(self.open_log_file)
        set_variant(self._open_button, "ghost", "small")
        theme.set_icon(self._open_button, "external", "muted", 14)
        self._clear_button = QPushButton(self)
        self._clear_button.clicked.connect(self.clear)
        set_variant(self._clear_button, "ghost", "small")
        theme.set_icon(self._clear_button, "trash", "muted", 14)
        self._level_label.setProperty("role", "caption")
        row.addWidget(self._level_label)
        row.addWidget(self._level_combo)
        row.addStretch(1)
        row.addWidget(self._open_button)
        row.addWidget(self._clear_button)
        outer.addLayout(row)

        self._view = QPlainTextEdit(self)
        self._view.setObjectName("logView")
        self._view.setReadOnly(True)
        self._view.setMaximumBlockCount(MAX_LINES)
        self._view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._view.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                           | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        outer.addWidget(self._view, 1)
        self.retranslate()

    def sizeHint(self) -> QSize:
        """A compact dock: about ten log lines, not half the window."""
        hint = super().sizeHint()
        return QSize(hint.width(), self.fontMetrics().height() * 14)

    # ------------------------------------------------------------------ lines
    def load_ring(self, ring: Any | None = None) -> None:
        """Seed the view with what the ring buffer already holds."""
        buffer = ring if ring is not None else applog.ring_buffer()
        self._lines.clear()
        for line in buffer.lines():
            self._lines.append((logging.INFO, line))
        self._repaint()

    def append(self, level: str | int, line: str) -> None:
        """Add one formatted line (level may be a name or a numeric value)."""
        numeric = level if isinstance(level, int) else logging.getLevelName(str(level).upper())
        if not isinstance(numeric, int):
            numeric = logging.INFO
        self._lines.append((numeric, line))
        if numeric >= self._min_level:
            self._view.appendPlainText(line)

    def clear(self) -> None:
        self._lines.clear()
        self._view.clear()

    def lines(self) -> list[str]:
        """Visible lines (respecting the level filter)."""
        return [line for level, line in self._lines if level >= self._min_level]

    # ------------------------------------------------------------------ level
    def set_level(self, level: int) -> None:
        self._min_level = int(level)
        index = self._level_combo.findData(self._min_level)
        if index >= 0 and index != self._level_combo.currentIndex():
            self._level_combo.blockSignals(True)
            self._level_combo.setCurrentIndex(index)
            self._level_combo.blockSignals(False)
        self._repaint()

    def level(self) -> int:
        return self._min_level

    def _on_level_changed(self, index: int) -> None:
        value = self._level_combo.itemData(index)
        self._min_level = int(value) if value is not None else logging.INFO
        self._repaint()

    def _repaint(self) -> None:
        self._view.setPlainText("\n".join(self.lines()))
        self._view.moveCursor(self._view.textCursor().MoveOperation.End)

    # ------------------------------------------------------------------- file
    def open_log_file(self) -> bool:
        """Open ``offconv.log`` with the shell; falls back to the folder signal when there is none."""
        path = applog.log_file_path()
        if path is None or not path.is_file():
            self.openLogFolderRequested.emit()
            return False
        from PySide6.QtCore import QUrl

        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))

    # ------------------------------------------------------------------- i18n
    def retranslate(self) -> None:
        self._level_label.setText(t("gui.log.level"))
        self._open_button.setText(t("gui.log.open_file"))
        self._clear_button.setText(t("gui.log.clear"))
