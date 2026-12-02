"""Formats dialog (F1): what can this file become, through which route, and why not (Section 6.6).

Pick a source format or drop a file on the dialog; the table then lists every reachable target with
its route, the backends it needs, its fidelity and - for the greyed rows - the reason it cannot run
here.  "Markdown olarak kopyala" puts the same table on the clipboard, in the shape of
``docs/FORMATS.md``.
"""
from __future__ import annotations

import logging

from PySide6.QtGui import QDragEnterEvent, QDropEvent, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER
from offconv.core.routes import TargetInfo
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.widgets.target_picker import unavailable_reason
from offconv.i18n import t

log = logging.getLogger("offconv.gui.formats_dialog")

COLUMNS: tuple[str, ...] = ("forms.formats.col_target", "forms.formats.col_route",
                            "forms.formats.col_backends", "forms.formats.col_fidelity",
                            "forms.formats.col_status")


class FormatsDialog(FormsDialog):
    """Read-only browser over ``registry.targets_for``."""

    title_key = "forms.formats.title"

    def __init__(self, parent: QWidget | None = None, session=None, source: str = "") -> None:
        super().__init__(parent, session)
        self.setAcceptDrops(True)
        self._targets: list[TargetInfo] = []

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self._source_label = QLabel(self)
        self._source = QComboBox(self)
        for category in CATEGORY_ORDER:
            for fmt in F.formats_in(category):
                self._source.addItem(theme.file_badge_icon(fmt.id, 16), "", userData=fmt.id)
        self._source.currentIndexChanged.connect(lambda _index: self.reload())
        self._drop_hint = QLabel(self)
        self._drop_hint.setEnabled(False)
        top.addWidget(self._source_label)
        top.addWidget(self._source, 1)
        top.addWidget(self._drop_hint, 1)
        layout.addLayout(top)

        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.table, 1)

        self._empty = QLabel(self)
        self._empty.setEnabled(False)
        layout.addWidget(self._empty)

        buttons = QHBoxLayout()
        self._copy_button = QPushButton(self)
        self._copy_button.clicked.connect(self.copy_markdown)
        buttons.addWidget(self._copy_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Close))

        self.set_source(source or self._source.itemData(0) or "pdf")
        self.resize(self.fontMetrics().averageCharWidth() * 110, self.fontMetrics().height() * 28)
        self.retranslate()

    # ---------------------------------------------------------------- source
    def source(self) -> str:
        return str(self._source.currentData() or "")

    def set_source(self, source: str) -> None:
        """Select *source* (a format id, an extension or a file name)."""
        normalized = F.normalize_id(source) or source
        index = self._source.findData(normalized)
        if index >= 0:
            self._source.setCurrentIndex(index)
        self.reload()

    def set_source_from_file(self, path: str) -> None:
        fmt = F.by_extension(path)
        if fmt is not None:
            self.set_source(fmt.id)

    # ----------------------------------------------------------------- table
    def reload(self) -> None:
        source = self.source()
        registry = getattr(self.session, "registry", None)
        self._targets = registry.targets_for(source) if (registry is not None and source) else []
        self.table.setRowCount(len(self._targets))
        for row, info in enumerate(self._targets):
            for column, text in enumerate(self._cells(info)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if not info.available:
                    item.setForeground(self.palette().brush(QPalette.ColorGroup.Disabled,
                                                            QPalette.ColorRole.Text))
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        self._empty.setVisible(not self._targets)
        self._copy_button.setEnabled(bool(self._targets))

    @staticmethod
    def _cells(info: TargetInfo) -> tuple[str, ...]:
        backends = ", ".join(info.route.requires) or "-"
        status = unavailable_reason(info) or t("backend.status.available")
        return (info.label, info.route.describe(), backends, t(info.fidelity.label_key), status)

    # --------------------------------------------------------------- actions
    def markdown(self) -> str:
        """The current table as a Markdown table (same columns as ``docs/FORMATS.md``)."""
        header = [t(key) for key in COLUMNS]
        lines = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
        for info in self._targets:
            lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in self._cells(info)) + " |")
        return "\n".join(lines) + "\n"

    def copy_markdown(self) -> None:
        self.copy_text(self.markdown())

    # ------------------------------------------------------------ drag/drop
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local:
                self.set_source_from_file(local)
                event.acceptProposedAction()
                return

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        self._source_label.setText(t("forms.formats.source"))
        self._drop_hint.setText(t("forms.formats.drop_hint"))
        self._empty.setText(t("forms.formats.none"))
        self._copy_button.setText(t("forms.formats.copy_markdown"))
        self.table.setHorizontalHeaderLabels([t(key) for key in COLUMNS])
        current = self.source()
        self._source.blockSignals(True)
        try:
            for index in range(self._source.count()):
                fid = str(self._source.itemData(index))
                self._source.setItemText(index, f"{F.label_of(fid)} ({fid})")
        finally:
            self._source.blockSignals(False)
        self.set_source(current)
