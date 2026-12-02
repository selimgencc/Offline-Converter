"""Empty-state drop zone: dashed area, preset tiles and the quick-tools row (Section 6.2)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv.gui import theme
from offconv.i18n import pick, t

log = logging.getLogger("offconv.gui.drop_zone")


@dataclass(frozen=True)
class QuickTool:
    """One entry of the quick-tools row; ``combine`` means "one job out of every file"."""

    key: str
    label_key: str
    icon: str
    target: str
    op: str | None = None
    combine: bool = False


QUICK_TOOLS: tuple[QuickTool, ...] = (
    QuickTool("merge_pdf", "gui.tool.merge_pdf", "merge", "pdf", "merge", combine=True),
    QuickTool("images_pdf", "gui.tool.images_pdf", "image", "pdf", None, combine=True),
    QuickTool("compress_pdf", "gui.tool.compress_pdf", "shrink", "pdf", "compress"),
    QuickTool("compress_video", "gui.tool.compress_video", "video", "mp4"),
    QuickTool("extract_audio", "gui.tool.extract_audio", "music", "mp3"),
    QuickTool("extract_archive", "gui.tool.extract_archive", "open-folder", "folder", "extract"),
    QuickTool("zip_files", "gui.tool.zip_files", "archive", "zip", "compress", combine=True),
)
QUICK_TOOLS_BY_KEY = {tool.key: tool for tool in QUICK_TOOLS}


def urls_to_paths(event: Any) -> list[Path]:
    """Local file/folder paths carried by a drag event (empty when it is not a file drag)."""
    mime = event.mimeData()
    if mime is None or not mime.hasUrls():
        return []
    paths = []
    for url in mime.urls():
        local = url.toLocalFile()
        if local:
            paths.append(Path(local))
    return paths


class PresetTile(QToolButton):
    """A preset chip that also accepts a file drop ("convert these with this preset")."""

    filesDropped = Signal(str, list)

    def __init__(self, preset_id: str, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("presetTile")
        self.preset_id = preset_id
        self.setText(label)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        theme.set_icon(self, "play", "accent", self.fontMetrics().height())
        self.setAcceptDrops(True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = urls_to_paths(event)
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(self.preset_id, paths)


class DropZone(QFrame):
    """Shown while the queue is empty."""

    filesDropped = Signal(list)                # list[Path]
    presetChosen = Signal(str)                 # preset id
    presetFilesDropped = Signal(str, list)     # preset id, list[Path]
    quickToolTriggered = Signal(str)           # QuickTool.key
    addFilesRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self._tiles: list[PresetTile] = []
        self._tool_buttons: dict[str, QToolButton] = {}

        unit = self.fontMetrics().height()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(unit, unit, unit, unit)
        outer.setSpacing(unit // 2)
        outer.addStretch(1)

        self._title = QLabel(self)
        self._title.setObjectName("dropZoneTitle")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._subtitle = QLabel(self)
        self._subtitle.setObjectName("dropZoneSubtitle")
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self._title)
        outer.addWidget(self._subtitle)

        self._presets_label = QLabel(self)
        self._presets_label.setObjectName("dropZoneSubtitle")
        self._presets_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addSpacing(unit)
        outer.addWidget(self._presets_label)
        self._tile_grid = QGridLayout()
        self._tile_grid.setSpacing(unit // 2)
        outer.addLayout(self._tile_grid)

        self._tools_label = QLabel(self)
        self._tools_label.setObjectName("dropZoneSubtitle")
        self._tools_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addSpacing(unit)
        outer.addWidget(self._tools_label)
        self._tools_row = QHBoxLayout()
        self._tools_row.setSpacing(unit // 2)
        self._tools_row.addStretch(1)
        for tool in QUICK_TOOLS:
            button = QToolButton(self)
            button.setObjectName("quickTool")
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            theme.set_icon(button, tool.icon, "muted", unit)
            button.clicked.connect(lambda _checked=False, key=tool.key: self.quickToolTriggered.emit(key))
            self._tools_row.addWidget(button)
            self._tool_buttons[tool.key] = button
        self._tools_row.addStretch(1)
        outer.addLayout(self._tools_row)
        outer.addStretch(1)
        self.retranslate()

    # ---------------------------------------------------------------- presets
    def set_presets(self, presets: list[Any]) -> None:
        """Rebuild the preset tiles from the pinned presets of the session."""
        for tile in self._tiles:
            tile.setParent(None)
            tile.deleteLater()
        self._tiles = []
        columns = 4
        for i, preset in enumerate(presets):
            label = preset.display_name() if hasattr(preset, "display_name") else pick(
                getattr(preset, "name", ""))
            tile = PresetTile(preset.id, label, self)
            tile.clicked.connect(lambda _checked=False, pid=preset.id: self.presetChosen.emit(pid))
            tile.filesDropped.connect(self.presetFilesDropped)
            self._tile_grid.addWidget(tile, i // columns, i % columns)
            self._tiles.append(tile)

    def preset_tiles(self) -> list[PresetTile]:
        return list(self._tiles)

    def quick_tool_buttons(self) -> dict[str, QToolButton]:
        return dict(self._tool_buttons)

    # ------------------------------------------------------------------ drops
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = urls_to_paths(event)
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        self.addFilesRequested.emit()
        super().mouseDoubleClickEvent(event)

    # ------------------------------------------------------------------- i18n
    def retranslate(self) -> None:
        self._title.setText(t("gui.drop.title"))
        self._subtitle.setText(t("gui.drop.subtitle"))
        self._presets_label.setText(t("gui.drop.presets"))
        self._tools_label.setText(t("gui.drop.quick_tools"))
        for tool in QUICK_TOOLS:
            self._tool_buttons[tool.key].setText(t(tool.label_key))
