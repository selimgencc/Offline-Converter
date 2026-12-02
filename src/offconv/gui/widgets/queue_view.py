"""The queue tree: group rows with an embedded :class:`GroupHeader`, job rows with delegates.

The view is deliberately dumb - it paints, it offers the context menu of Section 6.2 and it emits
one signal per user intent.  Every state change goes through the main window, which owns the
:class:`~offconv.core.session.Session`.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QModelIndex, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QDrag, QKeySequence, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionProgressBar,
    QStyleOptionViewItem,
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
from offconv.i18n import t

log = logging.getLogger("offconv.gui.queue_view")

STATE_TOKENS = {
    JobState.DONE: "success",
    JobState.FAILED: "danger",
    JobState.SKIPPED: "warning",
    JobState.CANCELLED: "muted",
}


class StatusDelegate(QStyledItemDelegate):
    """Status chip plus a progress bar for running jobs (and for group rows)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        self.initStyleOption(option, index)
        style = option.widget.style() if option.widget else QApplication.style()
        option.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        snapshot = index.data(Roles.JOB)
        is_group = bool(index.data(Roles.IS_GROUP))
        progress = index.data(Roles.PROGRESS)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        rect = option.rect.adjusted(4, 2, -4, -2)
        running = is_group or (snapshot is not None and not snapshot.state.terminal
                               and snapshot.state is not JobState.QUEUED)
        if running and isinstance(progress, (int, float)):
            bar_width = min(rect.width() // 2, max(60, rect.width() // 3))
            bar = QRect(rect.left(), rect.top(), bar_width, rect.height())
            self._draw_bar(painter, style, bar, float(progress), option)
            rect = rect.adjusted(bar_width + 6, 0, 0, 0)
        painter.save()
        token = STATE_TOKENS.get(snapshot.state) if snapshot is not None else None
        painter.setPen(theme.manager().color(token) if token else option.palette.color(
            QPalette.ColorRole.Text))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         option.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width()))
        painter.restore()

    @staticmethod
    def _draw_bar(painter: QPainter, style: QStyle, rect: QRect, fraction: float,
                  option: QStyleOptionViewItem) -> None:
        bar = QStyleOptionProgressBar()
        bar.rect = rect
        bar.minimum = 0
        bar.maximum = 100
        bar.progress = int(max(0.0, min(1.0, fraction)) * 100)
        bar.textVisible = True
        bar.text = f"{bar.progress} %"
        bar.palette = option.palette
        bar.state = QStyle.StateFlag.State_Enabled
        style.drawControl(QStyle.ControlElement.CE_ProgressBar, bar, painter, None)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(max(size.width(), 160), max(size.height(), option.fontMetrics.height() + 8))


class OutputDelegate(QStyledItemDelegate):
    """Draws the produced file name as a link once the job is done."""

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().initStyleOption(option, index)
        snapshot = index.data(Roles.JOB)
        if isinstance(snapshot, JobSnapshot) and snapshot.state is JobState.DONE and snapshot.outputs:
            font = option.font
            font.setUnderline(True)
            option.font = font
            option.palette.setColor(QPalette.ColorRole.Text, theme.manager().color("accent"))


class NameDelegate(QStyledItemDelegate):
    """Type icon plus the ``⚠`` chip when the extension does not match the content."""

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().initStyleOption(option, index)
        snapshot = index.data(Roles.JOB)
        if isinstance(snapshot, JobSnapshot):
            option.icon = theme.file_badge_icon(snapshot.source_format, option.fontMetrics.height())
            option.features |= QStyleOptionViewItem.ViewItemFeature.HasDecoration
            if QueueModel.has_mismatch(snapshot):
                option.text = f"⚠ {t('gui.mismatch')} · {option.text}"

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        if index.data(Roles.IS_GROUP):
            # The embedded GroupHeader (badge, title, target combo) needs a taller row.
            return QSize(size.width(), max(size.height(), option.fontMetrics.height() * 2 + 8))
        return size


class QueueView(QTreeView):
    """``QTreeView`` over :class:`QueueModel` with group widgets and the Section 6.2 context menu."""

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
        self.setUniformRowHeights(False)
        self.setAllColumnsShowFocus(True)
        self.setAlternatingRowColors(True)
        self.setExpandsOnDoubleClick(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed
                             | QAbstractItemView.EditTrigger.SelectedClicked)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setItemDelegateForColumn(COL_NAME, NameDelegate(self))
        self.setItemDelegateForColumn(COL_STATUS, StatusDelegate(self))
        self.setItemDelegateForColumn(COL_OUTPUT, OutputDelegate(self))
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.doubleClicked.connect(self._on_double_clicked)
        self.clicked.connect(self._on_clicked)
        self._header_factory: Callable[[GroupNode], QWidget] | None = None
        self._headers: dict[int, QWidget] = {}

    # ---------------------------------------------------------------- wiring
    def setModel(self, model: Any) -> None:
        super().setModel(model)
        if model is None:
            return
        model.modelReset.connect(self.refresh_groups)
        model.rowsInserted.connect(lambda *_: self.refresh_groups())
        model.rowsRemoved.connect(lambda *_: self.refresh_groups())
        header = self.header()
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        for column in (COL_SIZE, COL_OUTPUT, COL_STATUS, COL_TIME):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        unit = self.fontMetrics().horizontalAdvance("0")
        self.setColumnWidth(COL_SIZE, unit * 9)
        self.setColumnWidth(COL_OUTPUT, unit * 22)
        self.setColumnWidth(COL_STATUS, unit * 20)
        self.setColumnWidth(COL_TIME, unit * 7)
        self.refresh_groups()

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

    def group_headers(self) -> list[QWidget]:
        """Currently installed group widgets (tests and the language switch)."""
        return list(self._headers.values())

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
        action = menu.addAction(theme.icon("open"), t("gui.ctx.open_output"))
        action.setEnabled(done)
        action.triggered.connect(lambda: self.openOutputRequested.emit(ids[0]))
        action = menu.addAction(t("gui.ctx.show_in_explorer"))
        action.setEnabled(done)
        action.triggered.connect(lambda: self.showInExplorerRequested.emit(ids[0]))
        menu.addSeparator()
        menu.addAction(theme.icon("retry"), t("gui.ctx.retry"),
                       lambda: self.retryRequested.emit(ids))
        menu.addAction(theme.icon("remove"), t("gui.ctx.remove"),
                       lambda: self.removeRequested.emit(ids))
        menu.addAction(t("gui.ctx.change_target"), lambda: self.changeTargetRequested.emit(ids))
        menu.addSeparator()
        action = menu.addAction(t("gui.ctx.copy_error"))
        action.setEnabled(single is not None and single.error is not None)
        action.triggered.connect(lambda: self.copyErrorRequested.emit(ids[0]))
        menu.addAction(t("gui.ctx.copy_output_path"), lambda: self.copyOutputPathRequested.emit(ids))
        action = menu.addAction(t("gui.ctx.details"))
        action.setEnabled(single is not None)
        action.triggered.connect(lambda: self.detailsRequested.emit(ids[0]))
        return menu

    def retranslate(self) -> None:
        for widget in self._headers.values():
            retranslate = getattr(widget, "retranslate", None)
            if retranslate is not None:
                retranslate()
        self.viewport().update()
