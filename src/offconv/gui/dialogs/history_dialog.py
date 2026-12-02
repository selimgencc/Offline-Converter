"""History dialog (Ctrl+H): what was converted, and how to do it again (Section 6.6).

A searchable table over :class:`offconv.core.history.History` (UI_REFRESH 5.3): file badges,
status pills, relative times, filters by status and file type, and "Klasörü aç" / "Yeniden
dönüştür".  "Yeniden dönüştür" accepts the dialog and returns ``history.rerun_payload(job_id)``,
which is exactly what ``engine.submit`` needs.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import (
    STATE_PILLS,
    PathField,
    absolute_time,
    button,
    relative_time,
    setup_layout,
)
from offconv.gui.widgets.ui_kit import EmptyState, Pill, label, space, style_table
from offconv.i18n import t

log = logging.getLogger("offconv.gui.history_dialog")

COLUMNS: tuple[str, ...] = ("forms.history.col_source", "forms.history.col_target",
                            "forms.history.col_status", "forms.history.col_date",
                            "forms.history.col_size", "forms.history.col_duration")
COL_SOURCE, COL_TARGET, COL_STATUS, COL_DATE, COL_SIZE, COL_DURATION = range(len(COLUMNS))
ROW_LIMIT = 500
ROW_HEIGHT = 40
# Status filter: (value, label key, states it matches; empty = all).
STATUS_FILTERS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("", "forms.history.filter_all_states", frozenset()),
    ("done", "job.state.done", frozenset({"done"})),
    ("failed", "job.state.failed", frozenset({"failed"})),
    ("cancelled", "job.state.cancelled", frozenset({"cancelled", "skipped"})),
)


def human_size(size: int | None) -> str:
    """``1,4 MB`` style size for the table (``-`` when unknown)."""
    if not size:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"      # pragma: no cover - unreachable, the loop returns first


def size_change(before: int | None, after: int | None) -> str:
    """``3,1 MB -> 0,9 MB (-71 %)``."""
    text = f"{human_size(before)} -> {human_size(after)}"
    if before and after:
        percent = round((after - before) / before * 100)
        text += f" ({percent:+d} %)"
    return text


def _short_size(before: int | None, after: int | None) -> str:
    """``3.1 MB → 0.9 MB`` for the table; the full :func:`size_change` is its tooltip."""
    if not after:
        return human_size(before)
    return f"{human_size(before)} → {human_size(after)}"


def _duration(seconds: float | None) -> str:
    if not seconds:
        return "-"
    seconds = float(seconds)
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02d}"


class HistoryDialog(FormsDialog):
    """Searchable, filterable history with re-run."""

    title_key = "forms.history.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        self._rows: list[dict[str, Any]] = []
        self._payload: dict[str, Any] | None = None

        layout = setup_layout(QVBoxLayout(self))

        # --- filters
        bar = QHBoxLayout()
        bar.setSpacing(space(2))
        self._search = QLineEdit(self)
        self._search.setClearButtonEnabled(True)
        search_icon = self._search.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        theme.set_icon(search_icon, "search", "faint", 16)
        self._search.textChanged.connect(lambda _text: self.reload())
        bar.addWidget(self._search, 1)
        self._status_filter = QComboBox(self)
        for value, _key, _states in STATUS_FILTERS:
            self._status_filter.addItem("", userData=value)
        self._status_filter.currentIndexChanged.connect(lambda _index: self.reload())
        bar.addWidget(self._status_filter)
        self._type_filter = QComboBox(self)
        self._type_filter.setIconSize(QSize(16, 16))
        self._type_filter.addItem("", userData="")
        for category in CATEGORY_ORDER:
            self._type_filter.addItem(theme.file_badge_icon(category, 16), "", userData=category.value)
        self._type_filter.currentIndexChanged.connect(lambda _index: self.reload())
        bar.addWidget(self._type_filter)
        layout.addLayout(bar)

        # --- table
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setObjectName("historyTable")
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setIconSize(QSize(24, 24))
        style_table(self.table, ROW_HEIGHT)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_SOURCE, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(lambda _index: self.rerun())
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        layout.addWidget(self.table, 1)

        self._empty = EmptyState("history", "", "", self)
        layout.addWidget(self._empty, 1)

        # --- selected row
        detail = QHBoxLayout()
        detail.setSpacing(space(2))
        self._output_label = label("", "section", self)
        detail.addWidget(self._output_label, 0, Qt.AlignmentFlag.AlignTop)
        self._output = PathField("", self)
        detail.addWidget(self._output, 1)
        self._detail_row = QWidget(self)
        self._detail_row.setLayout(detail)
        layout.addWidget(self._detail_row)
        self._error = label("", "error", self, wrap=True)
        self._error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._error)

        # --- actions
        self._clear_button = button("", "ghost", self, icon="trash", token="danger")
        self._clear_button.clicked.connect(self.clear_history)
        self._copy_button = button("", None, self, icon="copy")
        self._copy_button.clicked.connect(self.copy_path)
        self._show_button = button("", None, self, icon="open-folder")
        self._show_button.clicked.connect(self.show_in_explorer)
        self._open_button = self._show_button          # "Aç" and "Klasörde göster" both open the folder
        self._rerun_button = button("", "primary", self, icon="retry")
        self._rerun_button.clicked.connect(self.rerun)
        box = self.button_box(QDialogButtonBox.StandardButton.Close)
        actions = QHBoxLayout()
        actions.setSpacing(space(2))
        actions.addWidget(self._clear_button)
        actions.addStretch(1)
        for widget in (self._copy_button, self._show_button, self._rerun_button, box):
            actions.addWidget(widget)
        layout.addLayout(actions)

        self.reload()
        self.resize(1080, 660)
        self.retranslate()

    # ----------------------------------------------------------------- table
    def _matches(self, row: dict[str, Any]) -> bool:
        states = STATUS_FILTERS[max(0, self._status_filter.currentIndex())][2]
        if states and str(row.get("status", "")) not in states:
            return False
        category = str(self._type_filter.currentData() or "")
        if category:
            source = str(row.get("source_format") or "")
            if not source or not F.is_known(source) or F.category_of(source).value != category:
                return False
        return True

    def reload(self) -> None:
        history = getattr(self.session, "history", None)
        query = self._search.text().strip()
        try:
            rows = history.recent(ROW_LIMIT, query or None) if history is not None else []
        except Exception as exc:                     # a locked/broken db must not kill the dialog
            log.warning("history could not be read: %s", exc)
            rows = []
        self._rows = [row for row in rows if self._matches(row)]
        self.table.clearContents()
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            self._fill_row(index, row)
        self.table.resizeColumnsToContents()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_SOURCE, QHeaderView.ResizeMode.Stretch)
        for column in (COL_TARGET, COL_STATUS, COL_DATE, COL_SIZE, COL_DURATION):
            header.resizeSection(column, header.sectionSize(column) + space(4))
        filtered = bool(query) or self._status_filter.currentIndex() > 0 or self._type_filter.currentIndex() > 0
        self.table.setVisible(bool(self._rows))
        self._empty.setVisible(not self._rows)
        self._empty.set_texts(t("forms.history.no_match") if filtered else t("forms.history.empty"),
                              t("forms.history.no_match_help") if filtered else t("forms.history.empty_help"))
        if self._rows:
            self.table.selectRow(0)
        self._selection_changed()

    def _fill_row(self, index: int, row: dict[str, Any]) -> None:
        cells = self._cells(row)
        job_id = row.get("id", "")
        inputs = row.get("inputs") or []
        source_format = str(row.get("source_format") or "")
        source = QTableWidgetItem(cells[COL_SOURCE])
        if source_format:
            source.setIcon(theme.file_badge_icon(source_format, 24))
        source.setToolTip("\n".join(str(p) for p in inputs) or cells[COL_SOURCE])
        target_id = str(row.get("target") or "")
        target = QTableWidgetItem(cells[COL_TARGET])
        if target_id:
            target.setIcon(theme.file_badge_icon(target_id, 24))
        target.setToolTip(cells[COL_TARGET])
        status_value = str(row.get("status", "done"))
        status = QTableWidgetItem("")                         # the pill shows it
        status.setData(Qt.ItemDataRole.AccessibleTextRole, cells[COL_STATUS])
        finished = row.get("finished_at") or row.get("queued_at") or 0
        when = QTableWidgetItem(cells[COL_DATE])
        when.setToolTip(absolute_time(finished))
        size = QTableWidgetItem(cells[COL_SIZE])
        size.setToolTip(size_change(row.get("size_in"), row.get("size_out")))
        duration = QTableWidgetItem(cells[COL_DURATION])
        for column, item in enumerate((source, target, status, when, size, duration)):
            item.setData(Qt.ItemDataRole.UserRole, job_id)
            if column in (COL_DATE, COL_SIZE, COL_DURATION):
                item.setForeground(theme.color("muted"))
            self.table.setItem(index, column, item)
        pill = Pill(cells[COL_STATUS], STATE_PILLS.get(status_value, "neutral"))
        error = row.get("error") or {}
        if isinstance(error, dict) and error.get("message"):
            pill.setToolTip(str(error["message"]))
        holder = QWidget()
        holder_layout = QHBoxLayout(holder)
        holder_layout.setContentsMargins(space(2), 0, space(2), 0)
        holder_layout.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        holder_layout.addStretch(1)
        self.table.setCellWidget(index, COL_STATUS, holder)

    @staticmethod
    def _cells(row: dict[str, Any]) -> tuple[str, ...]:
        """Source, target, status, when, size, duration - as text (also the accessible text)."""
        finished = row.get("finished_at") or row.get("queued_at") or 0
        inputs = row.get("inputs") or []
        source = Path(inputs[0]).name if inputs else "-"
        if len(inputs) > 1:
            source += f" (+{len(inputs) - 1})"
        target = str(row.get("target") or "").upper()
        if row.get("op"):
            target = f"{target} · {t('op.' + str(row['op']))}"
        if row.get("preset"):
            target = f"{target} [{row['preset']}]"
        return (source, target or "-", t(f"job.state.{row.get('status', 'done')}"),
                relative_time(finished), _short_size(row.get("size_in"), row.get("size_out")),
                _duration(row.get("duration")))

    def selected_row(self) -> dict[str, Any] | None:
        index = self.table.currentRow()
        if 0 <= index < len(self._rows):
            return self._rows[index]
        return None

    def _selected_output(self) -> Path | None:
        row = self.selected_row()
        outputs = (row or {}).get("outputs") or []
        return Path(outputs[0]) if outputs else None

    def _selection_changed(self) -> None:
        row = self.selected_row()
        output = self._selected_output()
        self._output.set_path(str(output) if output else "")
        self._detail_row.setVisible(row is not None)
        error = (row or {}).get("error") or {}
        message = str(error.get("message") or "") if isinstance(error, dict) else ""
        self._error.setText(message)
        self._error.setVisible(bool(message) and (row or {}).get("status") == "failed")
        self._copy_button.setEnabled(output is not None)
        self._show_button.setEnabled(output is not None)
        self._rerun_button.setEnabled(row is not None)

    def _context_menu(self, pos: QPoint) -> None:
        if self.selected_row() is None:
            return
        menu = QMenu(self)
        for text, icon, slot, enabled in (
            (t("forms.history.rerun_short"), "retry", self.rerun, True),
            (t("forms.history.open_folder"), "open-folder", self.show_in_explorer,
             self._selected_output() is not None),
            (t("forms.history.copy_path"), "copy", self.copy_path, self._selected_output() is not None),
        ):
            action = menu.addAction(theme.icon(icon, "muted", 16), text)
            action.setEnabled(enabled)
            action.triggered.connect(slot)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # --------------------------------------------------------------- actions
    def open_output(self) -> None:
        path = self._selected_output()
        if path is not None:
            self.reveal(path)

    def show_in_explorer(self) -> None:
        path = self._selected_output()
        if path is not None:
            self.reveal(path.parent)

    def copy_path(self) -> None:
        path = self._selected_output()
        if path is not None:
            self.copy_text(str(path))

    def rerun(self) -> None:
        """Accept the dialog with the selected row's re-run payload."""
        row = self.selected_row()
        history = getattr(self.session, "history", None)
        if row is None or history is None:
            return
        self._payload = history.rerun_payload(str(row.get("id", "")))
        if self._payload is not None:
            self.accept()

    def clear_history(self) -> None:
        history = getattr(self.session, "history", None)
        if history is None:
            return
        answer = QMessageBox.question(self, t("forms.history.clear"), t("forms.history.clear_confirm"))
        if answer == QMessageBox.StandardButton.Yes:
            history.clear()
            self.reload()

    def result_value(self) -> dict[str, Any] | None:
        return self._payload

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        self._search.setPlaceholderText(t("forms.history.search"))
        for index, (_value, key, _states) in enumerate(STATUS_FILTERS):
            self._status_filter.setItemText(index, t(key))
        self._type_filter.setItemText(0, t("forms.history.filter_all_types"))
        for index, category in enumerate(CATEGORY_ORDER, start=1):
            self._type_filter.setItemText(index, t(f"cat.{category.value}"))
        self._output_label.setText(t("forms.history.col_output"))
        self._show_button.setText(t("forms.history.open_folder"))
        self._show_button.setToolTip(t("forms.history.show"))
        self._rerun_button.setText(t("forms.history.rerun_short"))
        self._rerun_button.setToolTip(t("forms.history.rerun"))
        self._copy_button.setText(t("forms.history.copy_path"))
        self._clear_button.setText(t("forms.history.clear"))
        self._output.retranslate()
        self.table.setHorizontalHeaderLabels([t(key) for key in COLUMNS])
        self.reload()
