"""Backends dialog: what is installed, where it is and what it would cost to add (Section 6.6).

:class:`BackendsTable` is the reusable half - the Settings dialog embeds the very same widget in
its "Araçlar" tab.  "Yeniden algıla" clears the probe cache and re-probes everything; "Sına" does
the same for one backend and reports the outcome in the status line.  Probing is read-only: the
Office probes only read the registry, so no COM object is ever created here.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from offconv.core.backends import BackendRegistry, ProbeResult
from offconv.gui.dialogs._base import FormsDialog
from offconv.i18n import t

log = logging.getLogger("offconv.gui.backends_dialog")

COLUMNS: tuple[str, ...] = ("forms.backends.col_backend", "forms.backends.col_status",
                            "forms.backends.col_version", "forms.backends.col_path",
                            "forms.backends.col_hint")


class BackendsTable(QWidget):
    """Backend / status / version / path / install hint, with Re-detect and Test."""

    statusChanged = Signal()

    def __init__(self, backends: BackendRegistry, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backends = backends
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.redetect_button = QPushButton(self)
        self.redetect_button.clicked.connect(self.redetect)
        self.test_button = QPushButton(self)
        self.test_button.clicked.connect(self.test_selected)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        buttons.addWidget(self.redetect_button)
        buttons.addWidget(self.test_button)
        buttons.addWidget(self.status, 1)
        layout.addLayout(buttons)

        self.refresh()
        self.retranslate()

    # ----------------------------------------------------------------- table
    def refresh(self) -> None:
        """Redraw the table from the registry's cached probe results."""
        rows = sorted(self.backends.all_status().items())
        self.table.setRowCount(len(rows))
        for row, (backend_id, result) in enumerate(rows):
            self._fill_row(row, backend_id, result)
        self.table.resizeColumnsToContents()

    def _fill_row(self, row: int, backend_id: str, result: ProbeResult) -> None:
        status_key = "backend.status.available" if result.available else "backend.status.missing"
        hint = "" if result.available else self.backends.install_hint(backend_id)
        cells = (self.backends.label(backend_id), t(status_key), result.version, result.path, hint)
        for column, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, backend_id)
            item.setToolTip(text)
            self.table.setItem(row, column, item)

    def selected_backend(self) -> str | None:
        item = self.table.currentItem()
        if item is None and self.table.rowCount():
            item = self.table.item(0, 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    # --------------------------------------------------------------- actions
    def redetect(self) -> None:
        """"Re-detect": drop every cached probe result and probe again."""
        self.backends.refresh_all()
        self.refresh()
        self.status.setText("")
        self.statusChanged.emit()

    def test_selected(self) -> None:
        """Re-probe the selected backend and report the result in the status line."""
        backend_id = self.selected_backend()
        if backend_id is None:
            return
        result = self.backends.status(backend_id, refresh=True)
        label = self.backends.label(backend_id)
        if result.available:
            self.status.setText(t("forms.backends.test_ok", backend=label, version=result.version or "?"))
        else:
            self.status.setText(t("forms.backends.test_failed", backend=label))
        self.refresh()
        self.statusChanged.emit()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self.table.setHorizontalHeaderLabels([t(key) for key in COLUMNS])
        self.redetect_button.setText(t("forms.backends.redetect"))
        self.test_button.setText(t("forms.backends.test"))
        self.refresh()


class BackendsDialog(FormsDialog):
    """Tools > Backends."""

    title_key = "forms.backends.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        layout = QVBoxLayout(self)
        self.table = BackendsTable(session.backends, self)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Close))
        self.resize(self.fontMetrics().averageCharWidth() * 100, self.fontMetrics().height() * 26)
        self.retranslate()

    def retranslate(self) -> None:
        super().retranslate()
        self.table.retranslate()
