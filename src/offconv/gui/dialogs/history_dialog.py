"""History dialog (Ctrl+H): what was converted, and how to do it again (Section 6.6).

A searchable table over :class:`offconv.core.history.History`; "Aynı ayarlarla yeniden çalıştır"
accepts the dialog and returns ``history.rerun_payload(job_id)``, which is exactly what
``engine.submit`` needs.
"""
from __future__ import annotations

import datetime as _dt
import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from offconv.gui.dialogs._base import FormsDialog
from offconv.i18n import t

log = logging.getLogger("offconv.gui.history_dialog")

COLUMNS: tuple[str, ...] = ("forms.history.col_date", "forms.history.col_source",
                            "forms.history.col_target", "forms.history.col_size",
                            "forms.history.col_duration", "forms.history.col_status",
                            "forms.history.col_output")
ROW_LIMIT = 500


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


class HistoryDialog(FormsDialog):
    """Searchable history with re-run."""

    title_key = "forms.history.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        self._rows: list[dict[str, Any]] = []
        self._payload: dict[str, Any] | None = None

        layout = QVBoxLayout(self)
        self._search = QLineEdit(self)
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda _text: self.reload())
        layout.addWidget(self._search)

        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.doubleClicked.connect(lambda _index: self.rerun())
        layout.addWidget(self.table, 1)

        self._empty = QLabel(self)
        self._empty.setEnabled(False)
        layout.addWidget(self._empty)

        buttons = QHBoxLayout()
        self._open_button = QPushButton(self)
        self._open_button.clicked.connect(self.open_output)
        self._show_button = QPushButton(self)
        self._show_button.clicked.connect(self.show_in_explorer)
        self._rerun_button = QPushButton(self)
        self._rerun_button.clicked.connect(self.rerun)
        self._copy_button = QPushButton(self)
        self._copy_button.clicked.connect(self.copy_path)
        self._clear_button = QPushButton(self)
        self._clear_button.clicked.connect(self.clear_history)
        for button in (self._open_button, self._show_button, self._rerun_button, self._copy_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self._clear_button)
        layout.addLayout(buttons)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Close))

        self.reload()
        self.resize(self.fontMetrics().averageCharWidth() * 120, self.fontMetrics().height() * 28)
        self.retranslate()

    # ----------------------------------------------------------------- table
    def reload(self) -> None:
        history = getattr(self.session, "history", None)
        query = self._search.text().strip()
        try:
            self._rows = history.recent(ROW_LIMIT, query or None) if history is not None else []
        except Exception as exc:                     # a locked/broken db must not kill the dialog
            log.warning("history could not be read: %s", exc)
            self._rows = []
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            for column, text in enumerate(self._cells(row)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                item.setData(Qt.ItemDataRole.UserRole, row.get("id", ""))
                self.table.setItem(index, column, item)
        self.table.resizeColumnsToContents()
        self._empty.setVisible(not self._rows)
        if self._rows:
            self.table.selectRow(0)

    @staticmethod
    def _cells(row: dict[str, Any]) -> tuple[str, ...]:
        finished = row.get("finished_at") or row.get("queued_at") or 0
        when = (_dt.datetime.fromtimestamp(finished, tz=_dt.UTC).astimezone().strftime("%Y-%m-%d %H:%M")
                if finished else "-")
        inputs = row.get("inputs") or []
        source = Path(inputs[0]).name if inputs else "-"
        if len(inputs) > 1:
            source += f" (+{len(inputs) - 1})"
        target = row.get("target") or ""
        if row.get("op"):
            target = f"{target} / {row['op']}"
        if row.get("preset"):
            target = f"{target} [{row['preset']}]"
        duration = row.get("duration")
        outputs = row.get("outputs") or []
        return (when, source, target.upper() if target else "-",
                size_change(row.get("size_in"), row.get("size_out")),
                f"{float(duration):.1f} s" if duration else "-",
                t(f"job.state.{row.get('status', 'done')}"),
                str(outputs[0]) if outputs else "-")

    def selected_row(self) -> dict[str, Any] | None:
        index = self.table.currentRow()
        if 0 <= index < len(self._rows):
            return self._rows[index]
        return None

    def _selected_output(self) -> Path | None:
        row = self.selected_row()
        outputs = (row or {}).get("outputs") or []
        return Path(outputs[0]) if outputs else None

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
        self._empty.setText(t("forms.history.empty"))
        self._open_button.setText(t("forms.history.open"))
        self._show_button.setText(t("forms.history.show"))
        self._rerun_button.setText(t("forms.history.rerun"))
        self._copy_button.setText(t("forms.history.copy_path"))
        self._clear_button.setText(t("forms.history.clear"))
        self.table.setHorizontalHeaderLabels([t(key) for key in COLUMNS])
        self.reload()
