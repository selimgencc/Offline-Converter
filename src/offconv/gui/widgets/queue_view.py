"""The queue: group cards (an embedded :class:`GroupHeader` + their job rows) over :class:`QueueModel`.

Each group is drawn as a card: the header widget paints the card's top (badge, name, target pill,
backend chip, group progress), :meth:`QueueView.drawRow` paints the white body and the rounded
bottom, and the delegates paint one job row: file badge + name, size, ``→`` output badge + name,
a status pill (an inline progress bar while running), and the duration with an "open folder"
button once the job is done.

The view is deliberately dumb - it paints, it offers the context menu of Section 6.2 and it emits
one signal per user intent.  Every state change goes through the main window, which owns the
:class:`~offconv.core.session.Session`.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QIcon, QKeySequence, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QTreeView,
    QWidget,
)

from offconv.core.jobs import JobSnapshot, JobState
from offconv.gui import theme
from offconv.gui.models.queue_model import (
    COL_NAME,
    COL_OUTPUT,
    COL_SIZE,
    COL_STATUS,
    COL_TIME,
    GroupNode,
    QueueModel,
    Roles,
)
from offconv.gui.widgets.group_header import BAND_HEIGHT, CARD_GAP
from offconv.i18n import t

log = logging.getLogger("offconv.gui.queue_view")

#: Height (px) of one job row.
JOB_ROW_HEIGHT = 40
#: Left padding (px) of the first column inside a card.
ROW_PADDING = 14
#: Size (px) of the file badges in job rows / the output column.
BADGE = 22
OUTPUT_BADGE = 16
#: Size (px) of the "open folder" button painted in the time column of finished rows.
FOLDER_ICON = 16

STATE_TOKENS = {
    JobState.DONE: "success",
    JobState.FAILED: "danger",
    JobState.SKIPPED: "warning",
    JobState.CANCELLED: "muted",
}

#: Pill colours per state: (text token, background token).
PILL_COLORS: dict[JobState, tuple[str, str]] = {
    JobState.QUEUED: ("muted", "hover"),
    JobState.WAITING: ("muted", "hover"),
    JobState.PREPARING: ("accent", "accent_soft"),
    JobState.RUNNING: ("accent", "accent_soft"),
    JobState.VERIFYING: ("accent", "accent_soft"),
    JobState.DONE: ("success", "success_soft"),
    JobState.FAILED: ("danger", "danger_soft"),
    JobState.SKIPPED: ("warning", "warning_soft"),
    JobState.CANCELLED: ("muted", "hover"),
}
PILL_ICONS: dict[JobState, str] = {
    JobState.DONE: "check",
    JobState.FAILED: "alert-triangle",
    JobState.SKIPPED: "minus",
    JobState.CANCELLED: "ban",
    JobState.QUEUED: "clock",
    JobState.WAITING: "clock",
}

_ICON_CACHE: dict[tuple[str, str, int, float], Any] = {}


def _glyph(name: str, color: QColor, size: int, ratio: float) -> Any:
    key = (name, color.name(), size, ratio)
    cached = _ICON_CACHE.get(key)
    if cached is None:
        cached = _ICON_CACHE[key] = theme.manager().pixmap(name, color.name(), size, ratio)
    return cached


def _small_font(option: QStyleOptionViewItem, *, bold: bool = False, delta: float = 1.0) -> QFont:
    font = QFont(option.font)
    font.setPointSizeF(max(7.0, option.font.pointSizeF() - delta))
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def _paint_background(painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
    """Hover/selection fill of a cell (the stylesheet's item rules), without text or icon."""
    background = QStyleOptionViewItem(option)
    background.text = ""
    background.icon = QIcon()
    background.features &= ~QStyleOptionViewItem.ViewItemFeature.HasDecoration
    style = option.widget.style() if option.widget else QApplication.style()
    style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, background, painter, option.widget)


def _ratio(option: QStyleOptionViewItem) -> float:
    widget = option.widget
    return float(widget.devicePixelRatioF()) if widget is not None else 1.0


def paint_pill(painter: QPainter, rect: QRectF, text: str, fg: QColor, bg: QColor, font: QFont,
               icon: str = "", ratio: float = 1.0) -> float:
    """A rounded pill at the left of *rect*, vertically centred; returns its width."""
    painter.save()
    painter.setFont(font)
    metrics = painter.fontMetrics()
    icon_size = 12 if icon else 0
    gap = 4 if icon else 0
    width = min(rect.width(), 16 + icon_size + gap + metrics.horizontalAdvance(text))
    height = 20.0
    pill = QRectF(rect.left(), rect.center().y() - height / 2, width, height)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(bg)
    painter.drawRoundedRect(pill, height / 2, height / 2)
    x = pill.left() + 8
    if icon:
        painter.drawPixmap(QPointF(x, pill.center().y() - icon_size / 2), _glyph(icon, fg, icon_size, ratio))
        x += icon_size + gap
    painter.setPen(fg)
    painter.drawText(QRectF(x, pill.top(), pill.right() - x - 6, height),
                     int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                     metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(pill.right() - x - 6)))
    painter.restore()
    return width


class StatusDelegate(QStyledItemDelegate):
    """Status pill: grey queued, accent running with an inline bar + %, green done, red error."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if index.data(Roles.IS_GROUP):
            return
        self.initStyleOption(option, index)
        _paint_background(painter, option, index)
        snapshot = index.data(Roles.JOB)
        if not isinstance(snapshot, JobSnapshot):
            return
        manager = theme.manager()
        rect = QRectF(option.rect).adjusted(6, 0, -6, 0)
        state = snapshot.state
        progress = index.data(Roles.PROGRESS)
        font = _small_font(option, bold=True)
        if state.active and isinstance(progress, (int, float)):
            fraction = max(0.0, min(1.0, float(progress)))
            percent = f"{round(fraction * 100)} %"
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setFont(font)
            text_width = painter.fontMetrics().horizontalAdvance("100 %") + 4
            bar_width = max(24.0, min(96.0, rect.width() - text_width - 8))
            track = QRectF(rect.left(), rect.center().y() - 3, bar_width, 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(manager.color("accent_soft"))
            painter.drawRoundedRect(track, 3, 3)
            if fraction > 0:
                painter.setBrush(manager.color("accent"))
                painter.drawRoundedRect(QRectF(track.left(), track.top(), max(6.0, track.width() * fraction), 6),
                                        3, 3)
            painter.setPen(manager.color("accent"))
            painter.drawText(QRectF(track.right() + 8, rect.top(), text_width, rect.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), percent)
            painter.restore()
            return
        fg_token, bg_token = PILL_COLORS.get(state, ("muted", "hover"))
        text = t("gui.pill.error") if state is JobState.FAILED else t(state.label_key)
        paint_pill(painter, rect, text, manager.color(fg_token), manager.color(bg_token), font,
                   PILL_ICONS.get(state, ""), _ratio(option))

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(max(size.width(), 120), JOB_ROW_HEIGHT)


class OutputDelegate(QStyledItemDelegate):
    """``→ [PDF] rapor.pdf``: the output's badge and name (accent once it exists)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if index.data(Roles.IS_GROUP):
            return
        self.initStyleOption(option, index)
        _paint_background(painter, option, index)
        snapshot = index.data(Roles.JOB)
        if not isinstance(snapshot, JobSnapshot):
            return
        manager = theme.manager()
        ratio = _ratio(option)
        rect = option.rect
        x = rect.left() + 2
        cy = rect.center().y()
        arrow = 14
        painter.drawPixmap(QPointF(x, cy - arrow / 2 + 1), _glyph("arrow-right", manager.color("faint"), arrow, ratio))
        x += arrow + 6
        target = snapshot.target if snapshot.target and snapshot.target != "folder" else "folder"
        painter.drawPixmap(QPointF(x, cy - OUTPUT_BADGE / 2 + 1), theme.file_badge(target, OUTPUT_BADGE))
        x += OUTPUT_BADGE + 6
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        done = snapshot.state is JobState.DONE and bool(snapshot.outputs)
        painter.save()
        font = QFont(option.font)
        if done:
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(manager.color("accent" if done else "muted"))
        room = rect.right() - x - 4
        painter.drawText(QRect(x, rect.top(), max(0, room), rect.height()),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, max(0, room)))
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width() + 44, JOB_ROW_HEIGHT)


class NameDelegate(QStyledItemDelegate):
    """File badge + name, plus a warning chip when the extension does not match the content."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if index.data(Roles.IS_GROUP):
            return                                # the GroupHeader widget paints the group row
        self.initStyleOption(option, index)
        _paint_background(painter, option, index)
        snapshot = index.data(Roles.JOB)
        if not isinstance(snapshot, JobSnapshot):
            return
        manager = theme.manager()
        rect = option.rect
        x = rect.left() + ROW_PADDING
        painter.drawPixmap(QPointF(x, rect.center().y() - BADGE / 2 + 0.5),
                           theme.file_badge(snapshot.source_format or snapshot.category, BADGE))
        x += BADGE + 10
        right = rect.right() - 6
        painter.save()
        if QueueModel.has_mismatch(snapshot):
            font = _small_font(option, bold=True)
            label = t("gui.mismatch")
            painter.setFont(font)
            pill_width = min(painter.fontMetrics().horizontalAdvance(label) + 28, max(0, right - x) / 2)
            paint_pill(painter, QRectF(right - pill_width, rect.top(), pill_width, rect.height()), label,
                       manager.color("warning"), manager.color("warning_soft"), font, "alert-triangle",
                       _ratio(option))
            right -= pill_width + 6
        painter.setFont(option.font)
        painter.setPen(manager.color("text"))
        room = max(0, right - x)
        painter.drawText(QRect(x, rect.top(), room, rect.height()),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         painter.fontMetrics().elidedText(snapshot.display_name, Qt.TextElideMode.ElideMiddle,
                                                          room))
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        if index.data(Roles.IS_GROUP):
            # The embedded GroupHeader (badge, title, target pill) and the gap above its card.
            return QSize(size.width(), CARD_GAP + BAND_HEIGHT)
        return QSize(size.width() + ROW_PADDING + BADGE + 10, JOB_ROW_HEIGHT)


class MutedDelegate(QStyledItemDelegate):
    """Secondary text (size), muted and right-aligned."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if index.data(Roles.IS_GROUP):
            return
        self.initStyleOption(option, index)
        _paint_background(painter, option, index)
        painter.save()
        painter.setPen(theme.manager().color("muted"))
        rect = option.rect.adjusted(4, 0, -10, 0)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                         option.fontMetrics.elidedText(option.text, Qt.TextElideMode.ElideRight, rect.width()))
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width() + 14, JOB_ROW_HEIGHT)


class TimeDelegate(MutedDelegate):
    """Duration, plus an "open folder" button on finished rows (:meth:`QueueView.folder_rect`)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if index.data(Roles.IS_GROUP):
            return
        self.initStyleOption(option, index)
        _paint_background(painter, option, index)
        snapshot = index.data(Roles.JOB)
        manager = theme.manager()
        rect = option.rect.adjusted(14, 0, -12, 0)
        if isinstance(snapshot, JobSnapshot) and QueueView.has_folder_button(snapshot):
            icon_rect = QueueView.folder_icon_rect(option.rect)
            view = option.widget
            hovered = isinstance(view, QueueView) and view.hovered_folder() == index.siblingAtColumn(0)
            if hovered:
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(manager.color("accent_soft"))
                painter.drawRoundedRect(QRectF(icon_rect).adjusted(-5, -5, 5, 5), 6, 6)
                painter.restore()
            painter.drawPixmap(icon_rect.topLeft(),
                               _glyph("open-folder", manager.color("accent" if hovered else "muted"),
                                      FOLDER_ICON, _ratio(option)))
            rect.setRight(icon_rect.left() - 6)
        painter.save()
        painter.setPen(manager.color("muted"))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), option.text)
        painter.restore()


class QueueView(QTreeView):
    """``QTreeView`` over :class:`QueueModel`: group cards with job rows and the 6.2 context menu."""

    openOutputRequested = Signal(str)          # job id
    showInExplorerRequested = Signal(str)      # job id
    retryRequested = Signal(list)              # job ids
    removeRequested = Signal(list)             # job ids
    changeTargetRequested = Signal(list)       # job ids
    copyErrorRequested = Signal(str)           # job id
    copyOutputPathRequested = Signal(list)     # job ids
    detailsRequested = Signal(str)             # job id
    groupSelected = Signal(object)             # GroupNode | None
    jobSelected = Signal(object)               # JobSnapshot | None

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueView")
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setUniformRowHeights(False)
        self.setAllColumnsShowFocus(True)
        self.setAlternatingRowColors(False)
        self.setMouseTracking(True)
        self.setExpandsOnDoubleClick(False)
        self.setItemsExpandable(False)
        self.setFrameShape(QTreeView.Shape.NoFrame)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed
                             | QAbstractItemView.EditTrigger.SelectedClicked)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setItemDelegateForColumn(COL_NAME, NameDelegate(self))
        self.setItemDelegateForColumn(COL_SIZE, MutedDelegate(self))
        self.setItemDelegateForColumn(COL_STATUS, StatusDelegate(self))
        self.setItemDelegateForColumn(COL_OUTPUT, OutputDelegate(self))
        self.setItemDelegateForColumn(COL_TIME, TimeDelegate(self))
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.doubleClicked.connect(self._on_double_clicked)
        self.clicked.connect(self._on_clicked)
        self._header_factory: Callable[[GroupNode], QWidget] | None = None
        self._headers: dict[int, QWidget] = {}
        self._hover_folder = QModelIndex()
        header = self.header()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        theme.manager().changed.connect(self.viewport().update)

    # ---------------------------------------------------------------- wiring
    def setModel(self, model: Any) -> None:
        super().setModel(model)
        if model is None:
            return
        model.modelReset.connect(self.refresh_groups)
        model.rowsInserted.connect(lambda *_: self.refresh_groups())
        model.rowsRemoved.connect(lambda *_: self.refresh_groups())
        model.dataChanged.connect(self._on_data_changed)
        model.layoutChanged.connect(self._sync_headers)
        selection = self.selectionModel()
        if selection is not None:
            selection.selectionChanged.connect(lambda *_: self._sync_selection())
        header = self.header()
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        for column in (COL_SIZE, COL_OUTPUT, COL_STATUS, COL_TIME):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        self.fit_columns()
        self.refresh_groups()

    def fit_columns(self, width: int | None = None) -> None:
        """Give the name column the room: the others keep a fixed share, the output shrinks first."""
        unit = self.fontMetrics().horizontalAdvance("0")
        available = self.viewport().width() if width is None else width
        size_w = unit * 10
        status_w = unit * 17
        time_w = unit * 6 + FOLDER_ICON + 32
        rest = max(0, available - size_w - status_w - time_w)
        output_w = max(unit * 15, min(unit * 26, round(rest * 0.45)))
        self.setColumnWidth(COL_SIZE, size_w)
        self.setColumnWidth(COL_OUTPUT, output_w)
        self.setColumnWidth(COL_STATUS, status_w)
        self.setColumnWidth(COL_TIME, time_w)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self.fit_columns()

    def set_header_factory(self, factory: Callable[[GroupNode], QWidget] | None) -> None:
        """Install the callable that builds a configured :class:`GroupHeader` for a group node."""
        self._header_factory = factory
        self.refresh_groups()

    def refresh_groups(self) -> None:
        """Span every group row and (re)install its header widget."""
        model = self.model()
        if model is None:
            return
        self._headers.clear()
        for row in range(model.rowCount()):
            index = model.index(row, 0)
            self.setFirstColumnSpanned(row, QModelIndex(), True)
            self.expand(index)
            if self._header_factory is None:
                continue
            node = index.data(Roles.GROUP)
            if node is None:
                continue
            widget = self._header_factory(node)
            self.setIndexWidget(index, widget)
            self._headers[row] = widget
        self._sync_headers()

    def group_headers(self) -> list[QWidget]:
        """Currently installed group widgets (tests and the language switch)."""
        return list(self._headers.values())

    def _on_data_changed(self, top_left: QModelIndex, bottom_right: QModelIndex, *_args: Any) -> None:
        if top_left.parent().isValid():
            return
        for row in range(top_left.row(), bottom_right.row() + 1):
            self._sync_header(row)

    def _sync_headers(self, *_args: Any) -> None:
        for row in list(self._headers):
            self._sync_header(row)
        self._sync_selection()

    def _sync_header(self, row: int) -> None:
        widget = self._headers.get(row)
        model = self.model()
        setter = getattr(widget, "set_counts", None)
        counter = getattr(model, "group_counts", None)
        if widget is None or setter is None or counter is None:
            return
        node = model.group_at(row) if hasattr(model, "group_at") else None
        if node is not None:
            setter(counter(node))

    def _sync_selection(self) -> None:
        selection = self.selectionModel()
        model = self.model()
        if selection is None or model is None:
            return
        for row, widget in self._headers.items():
            setter = getattr(widget, "set_selected", None)
            if setter is not None:
                setter(selection.isSelected(model.index(row, 0)))

    # --------------------------------------------------------------- painting
    def drawRow(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Group rows belong to their header widget; job rows form the body of the group's card."""
        if not index.parent().isValid():
            return
        manager = theme.manager()
        model = self.model()
        last = model is not None and index.row() == model.rowCount(index.parent()) - 1
        width = max(self.viewport().width(), self.header().length())
        card = QRectF(0.5, option.rect.top(), width - 1.0, option.rect.height())
        radius = 8.0
        path = QPainterPath()
        if last:
            path.moveTo(card.left(), card.top())
            path.lineTo(card.right(), card.top())
            path.lineTo(card.right(), card.bottom() - radius)
            path.quadTo(card.right(), card.bottom(), card.right() - radius, card.bottom())
            path.lineTo(card.left() + radius, card.bottom())
            path.quadTo(card.left(), card.bottom(), card.left(), card.bottom() - radius)
            path.closeSubpath()
        else:
            path.addRect(card.adjusted(0, 0, 0, 1))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillPath(path, manager.color("surface"))
        painter.restore()
        painter.save()
        painter.setClipPath(path)
        super().drawRow(painter, option, index)
        painter.restore()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(manager.color("border"), 1.0)
        painter.setPen(pen)
        if last:
            outline = QPainterPath()
            outline.moveTo(card.left(), card.top())
            outline.lineTo(card.left(), card.bottom() - radius)
            outline.quadTo(card.left(), card.bottom(), card.left() + radius, card.bottom())
            outline.lineTo(card.right() - radius, card.bottom())
            outline.quadTo(card.right(), card.bottom(), card.right(), card.bottom() - radius)
            outline.lineTo(card.right(), card.top())
            painter.drawPath(outline)
        else:
            painter.drawLine(QPointF(card.left(), card.top()), QPointF(card.left(), card.bottom() + 1))
            painter.drawLine(QPointF(card.right(), card.top()), QPointF(card.right(), card.bottom() + 1))
            divider = QColor(manager.color("border"))
            divider.setAlphaF(0.6)
            painter.setPen(QPen(divider, 1.0))
            painter.drawLine(QPointF(card.left() + ROW_PADDING, card.bottom()),
                             QPointF(card.right() - ROW_PADDING, card.bottom()))
        painter.restore()

    def drawBranches(self, painter: QPainter, rect: QRect, index: QModelIndex) -> None:
        return                                     # no tree decorations: groups are cards

    # ------------------------------------------------------- folder button
    @staticmethod
    def has_folder_button(snapshot: JobSnapshot) -> bool:
        return snapshot.state is JobState.DONE and bool(snapshot.outputs)

    @staticmethod
    def folder_icon_rect(cell: QRect) -> QRect:
        """Where the "open folder" icon sits inside the time cell of a finished row."""
        return QRect(cell.right() - 12 - FOLDER_ICON, cell.center().y() - FOLDER_ICON // 2 + 1,
                     FOLDER_ICON, FOLDER_ICON)

    def folder_hit(self, point: QPoint) -> JobSnapshot | None:
        """The finished job whose "open folder" button is under *point* (viewport coordinates)."""
        index = self.indexAt(point)
        if not index.isValid() or index.column() != COL_TIME:
            return None
        snapshot = index.data(Roles.JOB)
        if not isinstance(snapshot, JobSnapshot) or not self.has_folder_button(snapshot):
            return None
        hit = self.folder_icon_rect(self.visualRect(index)).adjusted(-6, -6, 6, 6)
        return snapshot if hit.contains(point) else None

    def hovered_folder(self) -> QModelIndex:
        return self._hover_folder

    def mouseMoveEvent(self, event: Any) -> None:
        point = event.position().toPoint()
        snapshot = self.folder_hit(point)
        index = self.indexAt(point).siblingAtColumn(0) if snapshot is not None else QModelIndex()
        if index != self._hover_folder:
            self._hover_folder = index
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if snapshot is not None
                                      else Qt.CursorShape.ArrowCursor)
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: Any) -> None:
        if self._hover_folder.isValid():
            self._hover_folder = QModelIndex()
            self.viewport().update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            snapshot = self.folder_hit(event.position().toPoint())
            if snapshot is not None:
                self.showInExplorerRequested.emit(snapshot.id)
                event.accept()
                return
        super().mousePressEvent(event)

    def viewportEvent(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            point = event.pos()
            if self.folder_hit(point) is not None:
                QToolTip.showText(event.globalPos(), t("gui.queue.open_folder"), self.viewport())
                return True
        return super().viewportEvent(event)

    # --------------------------------------------------------------- helpers
    def selected_jobs(self) -> list[JobSnapshot]:
        model = self.model()
        if model is None:
            return []
        seen: dict[str, JobSnapshot] = {}
        for index in self.selectedIndexes():
            if index.column() != 0:
                continue
            snapshot = index.data(Roles.JOB)
            if isinstance(snapshot, JobSnapshot):
                seen[snapshot.id] = snapshot
            else:
                node = index.data(Roles.GROUP)
                if node is not None:
                    for jid in node.job_ids:
                        job = model.job(jid)
                        if job is not None:
                            seen[jid] = job
        return list(seen.values())

    def selected_job_ids(self) -> list[str]:
        return [s.id for s in self.selected_jobs()]

    def job_at(self, point: QPoint) -> JobSnapshot | None:
        index = self.indexAt(point)
        return index.data(Roles.JOB) if index.isValid() else None

    # ---------------------------------------------------------------- events
    def _on_clicked(self, index: QModelIndex) -> None:
        snapshot = index.data(Roles.JOB)
        if isinstance(snapshot, JobSnapshot):
            self.jobSelected.emit(snapshot)
            self.groupSelected.emit(index.parent().data(Roles.GROUP))
            return
        self.groupSelected.emit(index.data(Roles.GROUP))
        self.jobSelected.emit(None)

    def _on_double_clicked(self, index: QModelIndex) -> None:
        snapshot = index.data(Roles.JOB)
        if not isinstance(snapshot, JobSnapshot):
            return
        if snapshot.state is JobState.FAILED:
            self.detailsRequested.emit(snapshot.id)
        elif snapshot.state is JobState.DONE:
            self.openOutputRequested.emit(snapshot.id)

    def keyPressEvent(self, event: Any) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            ids = self.selected_job_ids()
            if ids:
                self.removeRequested.emit(ids)
                event.accept()
                return
        if event.matches(QKeySequence.StandardKey.Copy):
            ids = self.selected_job_ids()
            if ids:
                self.copyOutputPathRequested.emit(ids)
                event.accept()
                return
        super().keyPressEvent(event)

    def startDrag(self, actions: Qt.DropAction) -> None:
        """Drag finished rows out as ``text/uri-list`` (Explorer, Outlook, ...)."""
        from PySide6.QtCore import QMimeData, QUrl

        urls = [QUrl.fromLocalFile(str(path)) for job in self.selected_jobs()
                for path in job.outputs if Path(path).exists()]
        if not urls:
            return
        mime = QMimeData()
        mime.setUrls(urls)
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    # ---------------------------------------------------------- context menu
    def _on_context_menu(self, point: QPoint) -> None:
        menu = self.build_context_menu(self.indexAt(point))
        if menu is not None:
            menu.exec(self.viewport().mapToGlobal(point))

    def build_context_menu(self, index: QModelIndex) -> QMenu | None:
        """Assemble the row context menu (returned so tests can inspect it without a popup)."""
        snapshot = index.data(Roles.JOB) if index.isValid() else None
        ids = self.selected_job_ids()
        if isinstance(snapshot, JobSnapshot) and snapshot.id not in ids:
            ids = [snapshot.id]
        if not ids:
            return None
        menu = QMenu(self)
        single = snapshot if isinstance(snapshot, JobSnapshot) else None
        done = single is not None and single.state is JobState.DONE and bool(single.outputs)
        action = menu.addAction(theme.icon("external", "muted"), t("gui.ctx.open_output"))
        action.setEnabled(done)
        action.triggered.connect(lambda: self.openOutputRequested.emit(ids[0]))
        action = menu.addAction(theme.icon("open-folder", "muted"), t("gui.ctx.show_in_explorer"))
        action.setEnabled(done)
        action.triggered.connect(lambda: self.showInExplorerRequested.emit(ids[0]))
        menu.addSeparator()
        menu.addAction(theme.icon("retry", "muted"), t("gui.ctx.retry"),
                       lambda: self.retryRequested.emit(ids))
        menu.addAction(theme.icon("trash", "muted"), t("gui.ctx.remove"),
                       lambda: self.removeRequested.emit(ids))
        menu.addAction(theme.icon("arrow-right", "muted"), t("gui.ctx.change_target"),
                       lambda: self.changeTargetRequested.emit(ids))
        menu.addSeparator()
        action = menu.addAction(theme.icon("copy", "muted"), t("gui.ctx.copy_error"))
        action.setEnabled(single is not None and single.error is not None)
        action.triggered.connect(lambda: self.copyErrorRequested.emit(ids[0]))
        menu.addAction(t("gui.ctx.copy_output_path"), lambda: self.copyOutputPathRequested.emit(ids))
        action = menu.addAction(theme.icon("info", "muted"), t("gui.ctx.details"))
        action.setEnabled(single is not None)
        action.triggered.connect(lambda: self.detailsRequested.emit(ids[0]))
        return menu

    def retranslate(self) -> None:
        for widget in self._headers.values():
            retranslate = getattr(widget, "retranslate", None)
            if retranslate is not None:
                retranslate()
        self.viewport().update()
