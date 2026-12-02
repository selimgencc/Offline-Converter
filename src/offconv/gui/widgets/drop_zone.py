"""Empty-state hero: drop target, category chips, preset tiles and quick-tool tiles (UI_REFRESH 5.1).

Everything is painted from the live theme tokens or styled through ``app.qss`` properties, so the
hero follows light/dark switches by itself.  The tiles sit in :class:`TileGrid`, which re-flows them
into as many equal columns as fit: seven quick tools never get clipped, whatever the window width.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from offconv.core.formats import Category
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import CategoryChip, FlowLayout, label, space
from offconv.i18n import pick, t

log = logging.getLogger("offconv.gui.drop_zone")


@dataclass(frozen=True)
class QuickTool:
    """One quick-tool tile; ``combine`` means "one job out of every file".

    ``tint`` is the category whose colour the tile wears (default: the target's category).
    """

    key: str
    label_key: str
    icon: str
    target: str
    op: str | None = None
    combine: bool = False
    tint: str = ""

    @property
    def description_key(self) -> str:
        return f"{self.label_key}.desc"


QUICK_TOOLS: tuple[QuickTool, ...] = (
    QuickTool("merge_pdf", "gui.tool.merge_pdf", "merge", "pdf", "merge", combine=True),
    QuickTool("images_pdf", "gui.tool.images_pdf", "image", "pdf", None, combine=True, tint="image"),
    QuickTool("compress_pdf", "gui.tool.compress_pdf", "shrink", "pdf", "compress"),
    QuickTool("compress_video", "gui.tool.compress_video", "video", "mp4"),
    QuickTool("extract_audio", "gui.tool.extract_audio", "music", "mp3"),
    QuickTool("extract_archive", "gui.tool.extract_archive", "open-folder", "folder", "extract",
              tint="archive"),
    QuickTool("zip_files", "gui.tool.zip_files", "archive", "zip", "compress", combine=True),
)
QUICK_TOOLS_BY_KEY = {tool.key: tool for tool in QUICK_TOOLS}

#: The category chips of the hero, in display order (a hint of what the app handles).
HERO_CATEGORIES: tuple[Category, ...] = (
    Category.PDF, Category.DOCUMENT, Category.PRESENTATION, Category.SPREADSHEET, Category.IMAGE,
    Category.VIDEO, Category.AUDIO, Category.EBOOK, Category.SUBTITLE, Category.ARCHIVE,
)


_GLYPHS: dict[tuple[str, str, int, float], QPixmap] = {}


def glyph(name: str, token: str, size: int, ratio: float) -> QPixmap:
    """A tinted line icon, cached per resolved colour (so theme switches never serve stale tints)."""
    color = theme.manager().color(token).name()
    key = (name, color, size, ratio)
    cached = _GLYPHS.get(key)
    if cached is None:
        cached = _GLYPHS[key] = theme.manager().pixmap(name, color, size, ratio)
    return cached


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


# --------------------------------------------------------------------------- #
# Tiles
# --------------------------------------------------------------------------- #

class Tile(QAbstractButton):
    """A card-like button: coloured icon square, title and a one-line description.

    ``text()`` is the title (so tests and accessibility see it); :meth:`set_description` sets the
    muted second line.  Painted from the theme tokens: hover lifts the border, keyboard focus and
    drag-over draw the accent.
    """

    ICON_BOX = 36
    HEIGHT = 58
    MIN_WIDTH = 214

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._description = ""
        self._badge = ""                 # format id / category drawn as a file badge
        self._icon_name = ""             # or a line icon on a soft tinted square
        self._tint: str | Category = ""
        self._trailing = ""              # faint text on the right ("Ctrl+1")
        self._hover = False
        self._highlight = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        theme.manager().changed.connect(self.update)

    # ------------------------------------------------------------------ data
    def set_description(self, text: str) -> None:
        self._description = text
        self.setToolTip("\n".join(x for x in (self.text(), text) if x))
        self.update()

    def description(self) -> str:
        return self._description

    def set_badge(self, value: str | Category) -> None:
        self._badge = value
        self.update()

    def set_line_icon(self, name: str, tint: str | Category) -> None:
        self._icon_name = name
        self._tint = tint
        self.update()

    def set_trailing(self, text: str) -> None:
        self._trailing = text
        self.update()

    def set_highlight(self, on: bool) -> None:
        self._highlight = bool(on)
        self.update()

    # -------------------------------------------------------------- geometry
    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        width = space(3) + self.ICON_BOX + space(3) + max(
            metrics.horizontalAdvance(self.text()), metrics.horizontalAdvance(self._description) * 0.9
        ) + space(4)
        return QSize(max(self.MIN_WIDTH, round(width)), self.HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.MIN_WIDTH, self.HEIGHT)

    # ---------------------------------------------------------------- events
    def enterEvent(self, event: Any) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:
        manager = theme.manager()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            if self._highlight:
                fill, border = manager.color("accent_soft"), manager.color("accent")
            elif self.isDown():
                fill, border = manager.color("hover"), manager.color("border_strong")
            elif self._hover:
                fill, border = manager.color("surface"), manager.color("border_strong")
            else:
                fill, border = manager.color("surface"), manager.color("border")
            if self.hasFocus() and not self._highlight:
                border = manager.color("accent")
            painter.setPen(QPen(border, 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 8, 8)

            box = QRectF(space(3), (self.height() - self.ICON_BOX) / 2, self.ICON_BOX, self.ICON_BOX)
            if self._badge:
                painter.drawPixmap(box.topLeft(), theme.file_badge(self._badge, self.ICON_BOX))
            elif self._icon_name:
                tint = theme.category_color(self._tint) if self._tint else manager.color("accent")
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme.soft(tint, 0.16))
                painter.drawRoundedRect(box, 8, 8)
                side = 20
                pixmap = glyph(self._icon_name, tint.name(), side, self.devicePixelRatioF())
                painter.drawPixmap(QPointF(box.center().x() - side / 2, box.center().y() - side / 2), pixmap)

            left = box.right() + space(3)
            right = self.width() - space(3)
            if self._trailing:
                small = QFont(self.font())
                small.setPointSizeF(max(7.0, self.font().pointSizeF() - 1))
                painter.setFont(small)
                trailing_width = painter.fontMetrics().horizontalAdvance(self._trailing)
                painter.setPen(manager.color("faint"))
                painter.drawText(QRectF(right - trailing_width, space(2), trailing_width, 16),
                                 int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop), self._trailing)
                right_title = right - trailing_width - space(2)
            else:
                right_title = right
            title_font = QFont(self.font())
            title_font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(title_font)
            metrics = painter.fontMetrics()
            has_description = bool(self._description)
            line = metrics.height()
            top = (self.height() - (line * 2 + 2 if has_description else line)) / 2
            painter.setPen(manager.color("text" if self.isEnabled() else "faint"))
            painter.drawText(QRectF(left, top, right_title - left, line),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             metrics.elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                                int(right_title - left)))
            if has_description:
                small = QFont(self.font())
                small.setPointSizeF(max(7.0, self.font().pointSizeF() - 1))
                painter.setFont(small)
                small_metrics = painter.fontMetrics()
                painter.setPen(manager.color("muted"))
                painter.drawText(QRectF(left, top + line + 2, right - left, small_metrics.height()),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 small_metrics.elidedText(self._description, Qt.TextElideMode.ElideRight,
                                                          int(right - left)))
        finally:
            painter.end()


class PresetTile(Tile):
    """A preset tile that also accepts a file drop ("convert these with this preset")."""

    filesDropped = Signal(str, list)

    def __init__(self, preset_id: str, label_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("presetTile")
        self.preset_id = preset_id
        self.setText(label_text)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()
            self.set_highlight(True)

    def dragMoveEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event: Any) -> None:
        self.set_highlight(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.set_highlight(False)
        paths = urls_to_paths(event)
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(self.preset_id, paths)


class TileGrid(QWidget):
    """Equal-width tiles in as many columns as fit (re-flowed on every resize)."""

    def __init__(self, parent: QWidget | None = None, *, max_columns: int = 4) -> None:
        super().__init__(parent)
        self._tiles: list[Tile] = []
        self._max_columns = max_columns
        self._columns = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(space(2))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def tiles(self) -> list[Tile]:
        return list(self._tiles)

    def set_tiles(self, tiles: Sequence[Tile]) -> None:
        for tile in self._tiles:
            if tile not in tiles:
                self._grid.removeWidget(tile)
                tile.setParent(None)
                tile.deleteLater()
        self._tiles = list(tiles)
        for tile in self._tiles:
            tile.setParent(self)
        self._columns = 0
        self._reflow(self.width())

    def columns_for(self, width: int) -> int:
        gap = self._grid.spacing()
        fits = max(1, (max(0, width) + gap) // (Tile.MIN_WIDTH + gap))
        return max(1, min(self._max_columns, fits, max(1, len(self._tiles))))

    def _reflow(self, width: int) -> None:
        columns = self.columns_for(width)
        if columns == self._columns:
            return
        self._columns = columns
        for tile in self._tiles:
            self._grid.removeWidget(tile)
        for column in range(self._max_columns):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)
        for index, tile in enumerate(self._tiles):
            self._grid.addWidget(tile, index // columns, index % columns)
            tile.show()
        self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        if not self._tiles:
            return 0
        columns = self.columns_for(width)
        rows = (len(self._tiles) + columns - 1) // columns
        return rows * Tile.HEIGHT + (rows - 1) * self._grid.spacing()

    def sizeHint(self) -> QSize:
        width = max(self.width(), Tile.MIN_WIDTH * min(len(self._tiles), self._max_columns))
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        return QSize(Tile.MIN_WIDTH, self.heightForWidth(self.width() or Tile.MIN_WIDTH))

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._reflow(event.size().width())
        self.setMinimumHeight(self.heightForWidth(event.size().width()))


# --------------------------------------------------------------------------- #
# Hero
# --------------------------------------------------------------------------- #

class HeroArt(QWidget):
    """The upload illustration: three fanned file badges over a soft disc and an arrow bubble."""

    BADGES: tuple[tuple[str, float, float], ...] = (("docx", -16.0, -30.0), ("jpg", 16.0, 30.0),
                                                     ("pdf", 0.0, 0.0))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active = False
        self.setFixedSize(140, 96)
        theme.manager().changed.connect(self.update)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        manager = theme.manager()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            center = QPointF(self.width() / 2, self.height() / 2 + 2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(manager.color("accent_soft"))
            painter.drawEllipse(center, 44, 44)
            size = 40
            for fmt, angle, dx in self.BADGES:
                painter.save()
                painter.translate(center.x() + dx, center.y() - 4 + (6 if dx else 0))
                painter.rotate(angle)
                shadow = QPainterPath()
                shadow.addRoundedRect(QRectF(-size / 2 + 1, -size / 2 + 3, size, size), 9, 9)
                painter.fillPath(shadow, QColor(0, 0, 0, 28))
                painter.drawPixmap(QPointF(-size / 2, -size / 2), theme.file_badge(fmt, size))
                painter.restore()
            bubble = QPointF(center.x() + 28, center.y() + 26)
            painter.setBrush(manager.color("accent"))
            painter.setPen(QPen(manager.color("bg"), 3))
            painter.drawEllipse(bubble, 15, 15)
            side = 16
            icon = "check" if self._active else "upload"
            painter.drawPixmap(QPointF(bubble.x() - side / 2, bubble.y() - side / 2),
                               glyph(icon, "accent_text", side, self.devicePixelRatioF()))
        finally:
            painter.end()


class DropTarget(QWidget):
    """The dashed drop panel at the top of the hero (accent + soft fill while a drag is over it)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active = False
        theme.manager().changed.connect(self.update)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.update()

    def is_active(self) -> bool:
        return self._active

    def paintEvent(self, _event: Any) -> None:
        manager = theme.manager()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            pen = QPen(manager.color("accent" if self._active else "border_strong"), 1.5)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([5.0, 4.0])
            painter.setPen(pen)
            painter.setBrush(manager.color("accent_soft" if self._active else "surface"))
            painter.drawRoundedRect(rect, 12, 12)
        finally:
            painter.end()


class DropZone(QFrame):
    """Shown while the queue is empty: what to do, what it handles, and one-click starts."""

    filesDropped = Signal(list)                # list[Path]
    presetChosen = Signal(str)                 # preset id
    presetFilesDropped = Signal(str, list)     # preset id, list[Path]
    quickToolTriggered = Signal(str)           # QuickTool.key
    addFilesRequested = Signal()

    CONTENT_MAX_WIDTH = 880

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self._presets: list[Any] = []
        self._tool_buttons: dict[str, Tile] = {}
        self._chips: dict[Category, CategoryChip] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("dropZoneScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll)

        page = QWidget()
        page.setObjectName("dropZonePage")
        self._scroll.setWidget(page)
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, space(1), 0)
        column.setSpacing(0)

        # --- the drop panel
        self.target = DropTarget(page)
        self.target.setObjectName("dropTarget")
        panel = QVBoxLayout(self.target)
        panel.setContentsMargins(space(6), space(4), space(6), space(4))
        panel.setSpacing(space(2))
        self._art = HeroArt(self.target)
        panel.addWidget(self._art, 0, Qt.AlignmentFlag.AlignHCenter)
        self._title = QLabel(self.target)
        self._title.setObjectName("dropZoneTitle")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel.addWidget(self._title)
        self._subtitle = QLabel(self.target)
        self._subtitle.setObjectName("dropZoneSubtitle")
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._subtitle.setTextFormat(Qt.TextFormat.RichText)
        self._subtitle.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                               | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self._subtitle.linkActivated.connect(lambda _link: self.addFilesRequested.emit())
        panel.addWidget(self._subtitle)
        panel.addSpacing(space(2))
        chips_holder = QWidget(self.target)
        self._chip_flow = FlowLayout(chips_holder, spacing=space(1.5), center=True)
        for category in HERO_CATEGORIES:
            chip = CategoryChip("", category, chips_holder)
            self._chip_flow.addWidget(chip)
            self._chips[category] = chip
        panel.addWidget(chips_holder)
        column.addWidget(self.target)

        # --- presets
        column.addSpacing(space(4))
        self._presets_label = label("", "section", page)
        self._presets_hint = label("", "caption", page)
        column.addLayout(self._section_row(self._presets_label, self._presets_hint))
        column.addSpacing(space(2))
        self._preset_grid = TileGrid(page)
        column.addWidget(self._preset_grid)
        self._presets_section = (self._presets_label, self._presets_hint, self._preset_grid)

        # --- quick tools
        column.addSpacing(space(4))
        self._tools_label = label("", "section", page)
        self._tools_hint = label("", "caption", page)
        column.addLayout(self._section_row(self._tools_label, self._tools_hint))
        column.addSpacing(space(2))
        self._tool_grid = TileGrid(page)
        tiles: list[Tile] = []
        for tool in QUICK_TOOLS:
            tile = Tile(self._tool_grid)
            tile.setObjectName("quickTool")
            tile.set_line_icon(tool.icon, tool.tint or tool.target)
            tile.clicked.connect(lambda _checked=False, key=tool.key: self.quickToolTriggered.emit(key))
            self._tool_buttons[tool.key] = tile
            tiles.append(tile)
        self._tool_grid.set_tiles(tiles)
        column.addWidget(self._tool_grid)
        column.addStretch(1)

        theme.manager().changed.connect(self._apply_subtitle)
        self.set_presets([])
        self.retranslate()

    # ---------------------------------------------------------------- layout
    @staticmethod
    def _section_row(title: QLabel, hint: QLabel) -> QHBoxLayout:
        """``ÖN AYARLAR  Tıklayın ya da …`` on one line (the hint elides before the title does)."""
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(space(3))
        row.addWidget(title, 0, Qt.AlignmentFlag.AlignBaseline)
        hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(hint, 1, Qt.AlignmentFlag.AlignBaseline)
        return row

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        # A centred column: very wide windows keep the tiles readable instead of stretching them.
        width = self._scroll.viewport().width()
        side = max(0, (width - self.CONTENT_MAX_WIDTH) // 2)
        page = self._scroll.widget()
        if page is not None and page.layout() is not None:
            page.layout().setContentsMargins(side, 0, side + space(1), 0)

    # ---------------------------------------------------------------- presets
    def set_presets(self, presets: list[Any]) -> None:
        """Rebuild the preset tiles from the pinned presets of the session."""
        self._presets = list(presets)
        tiles: list[Tile] = []
        for preset in self._presets:
            label_text = preset.display_name() if hasattr(preset, "display_name") else pick(
                getattr(preset, "name", ""))
            tile = PresetTile(preset.id, label_text, self._preset_grid)
            target = str(getattr(preset, "target", "") or "")
            if target:
                tile.set_badge(target)
            else:
                tile.set_line_icon("star", "")
            tile.clicked.connect(lambda _checked=False, pid=preset.id: self.presetChosen.emit(pid))
            tile.filesDropped.connect(self.presetFilesDropped)
            tiles.append(tile)
        self._preset_grid.set_tiles(tiles)
        for widget in self._presets_section:
            widget.setVisible(bool(tiles))
        self._describe_presets()

    def _describe_presets(self) -> None:
        for tile, preset in zip(self._preset_grid.tiles(), self._presets, strict=False):
            tile.set_description(self.preset_description(preset))
            hotkey = getattr(preset, "hotkey", None)
            if hotkey:
                tile.setToolTip(f"{tile.toolTip()}\nCtrl+{hotkey}")

    @staticmethod
    def preset_description(preset: Any) -> str:
        """``Sunumlar → PDF`` (the categories it applies to, then the target)."""
        target = str(getattr(preset, "target", "") or "")
        target_text = theme.badge_text(target) if target else ""
        op = getattr(preset, "op", None)
        if op:
            target_text = f"{target_text} · {t(f'op.{op}')}"
        names = []
        for value in getattr(preset, "categories", None) or []:
            try:
                names.append(t(Category(value).label_key))
            except ValueError:
                continue
        source = ", ".join(names[:2]) + ("…" if len(names) > 2 else "") if names else t("gui.drop.any_file")
        return f"{source} → {target_text}" if target_text else source

    def preset_tiles(self) -> list[PresetTile]:
        return [tile for tile in self._preset_grid.tiles() if isinstance(tile, PresetTile)]

    def quick_tool_buttons(self) -> dict[str, Tile]:
        return dict(self._tool_buttons)

    def category_chips(self) -> dict[Category, CategoryChip]:
        return dict(self._chips)

    # ------------------------------------------------------------------ drops
    def set_drag_active(self, active: bool) -> None:
        """The drag-over look: accent dashed border, soft fill, "release to add" title."""
        self.target.set_active(active)
        self._art.set_active(active)
        self._title.setText(t("gui.drop.release") if active else t("gui.drop.title"))

    def is_drag_active(self) -> bool:
        return self.target.is_active()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()
            self.set_drag_active(True)

    def dragMoveEvent(self, event: QDragEnterEvent) -> None:
        if urls_to_paths(event):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event: Any) -> None:
        self.set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.set_drag_active(False)
        paths = urls_to_paths(event)
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        self.addFilesRequested.emit()
        super().mouseDoubleClickEvent(event)

    # ------------------------------------------------------------------- i18n
    def _apply_subtitle(self) -> None:
        accent = theme.manager().color("accent").name()
        link = (f'<a href="choose" style="color:{accent}; text-decoration:none; font-weight:600;">'
                f'{t("gui.drop.choose_link")}</a>')
        self._subtitle.setText(t("gui.drop.subtitle", link=link))

    def retranslate(self) -> None:
        self._title.setText(t("gui.drop.release") if self.is_drag_active() else t("gui.drop.title"))
        self._apply_subtitle()
        for category, chip in self._chips.items():
            chip.setText(t(f"gui.drop.kind.{category.value}"))
        self._presets_label.setText(t("gui.drop.presets").upper())
        self._presets_hint.setText(t("gui.drop.presets_hint"))
        self._tools_label.setText(t("gui.drop.quick_tools").upper())
        self._tools_hint.setText(t("gui.drop.tools_hint"))
        for tool in QUICK_TOOLS:
            tile = self._tool_buttons[tool.key]
            tile.setText(t(tool.label_key))
            tile.set_description(t(tool.description_key))
        for tile, preset in zip(self._preset_grid.tiles(), self._presets, strict=False):
            if hasattr(preset, "display_name"):
                tile.setText(preset.display_name())
        self._describe_presets()
