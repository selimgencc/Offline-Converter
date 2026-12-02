"""Formats dialog (F1): what can this file become, through which route, and why not (Section 6.6).

Pick a source format or drop a file on the dialog; the table then lists every reachable target:
its badge and human name, the quality as a coloured chip (Yerel / İyi / Temel), what it needs as
chips, and the route in plain words ("PowerPoint ile doğrudan", "PDF üzerinden: Word, ardından
PyMuPDF") with the technical route in the tooltip.  "Markdown olarak kopyala" puts the table on the
clipboard in the shape of ``docs/FORMATS.md``.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER
from offconv.core.routes import Route, TargetInfo
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import FIDELITY_TONES, button, capitalize, setup_layout
from offconv.gui.widgets.target_picker import entry_text, unavailable_reason
from offconv.gui.widgets.ui_kit import (
    Card,
    CategoryChip,
    EmptyState,
    FileBadge,
    Pill,
    label,
    space,
    style_table,
)
from offconv.i18n import t

log = logging.getLogger("offconv.gui.formats_dialog")

# Markdown columns (docs/FORMATS.md); the on-screen table uses VIEW_COLUMNS.
COLUMNS: tuple[str, ...] = ("forms.formats.col_target", "forms.formats.col_route",
                            "forms.formats.col_backends", "forms.formats.col_fidelity",
                            "forms.formats.col_status")
VIEW_COLUMNS: tuple[str, ...] = ("forms.formats.col_target", "forms.formats.col_fidelity",
                                 "forms.formats.col_needs", "forms.formats.col_route")
COL_TARGET, COL_FIDELITY, COL_NEEDS, COL_ROUTE = range(4)
ROW_HEIGHT = 40


def tool_name(step_requires: tuple[str, ...]) -> str:
    """The programs a step runs on, or "the built-in converter"."""
    if not step_requires:
        return t("forms.formats.builtin")
    return " + ".join(t(f"backend.label.{bid}") for bid in step_requires)


def plain_route(route: Route) -> str:
    """The route in words: ``"Microsoft PowerPoint ile doğrudan"`` / ``"PDF üzerinden: Word, ardından PyMuPDF"``."""
    tools: list[str] = []
    for step in route.steps:
        name = tool_name(step.capability.requires)
        if not tools or tools[-1] != name:
            tools.append(name)
    if not route.is_chain:
        return capitalize(t("forms.formats.route_direct", tool=tools[0]))
    via = ", ".join(step.target.upper() for step in route.steps[:-1])
    return capitalize(t("forms.formats.route_via", via=via, tools=t("forms.formats.route_then").join(tools)))


def _chip_cell(widgets: list[QWidget]) -> QWidget:
    cell = QWidget()
    cell.setObjectName("tableCell")
    row = QHBoxLayout(cell)
    row.setContentsMargins(space(2), 0, space(2), 0)
    row.setSpacing(space(1))
    for widget in widgets:
        row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
    row.addStretch(1)
    return cell


class FormatsDialog(FormsDialog):
    """Read-only browser over ``registry.targets_for``."""

    title_key = "forms.formats.title"

    def __init__(self, parent: QWidget | None = None, session=None, source: str = "") -> None:
        super().__init__(parent, session)
        self.setAcceptDrops(True)
        self._targets: list[TargetInfo] = []

        layout = setup_layout(QVBoxLayout(self))

        # --- source chooser
        self._source_card = Card(padding=space(4))
        self._source_card.setObjectName("formatsSource")
        top = QHBoxLayout()
        top.setSpacing(space(4))
        self._source_badge = FileBadge("pdf", 44, self._source_card)
        top.addWidget(self._source_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(space(1))
        self._source_label = label("", "section", self._source_card)
        words.addWidget(self._source_label)
        pick = QHBoxLayout()
        pick.setSpacing(space(2))
        self._source = QComboBox(self._source_card)
        self._source.setIconSize(QSize(18, 18))
        self._source.setMaxVisibleItems(18)
        for category in CATEGORY_ORDER:
            for fmt in F.formats_in(category):
                self._source.addItem(theme.file_badge_icon(fmt.id, 18), "", userData=fmt.id)
        self._source.setMinimumWidth(self._source.fontMetrics().averageCharWidth() * 34)
        self._source.currentIndexChanged.connect(lambda _index: self.reload())
        pick.addWidget(self._source, 0)
        self._category = CategoryChip("", None, self._source_card)
        pick.addWidget(self._category, 0, Qt.AlignmentFlag.AlignVCenter)
        pick.addStretch(1)
        words.addLayout(pick)
        top.addLayout(words, 1)
        self._drop_hint = label("", "caption", self._source_card, wrap=True)
        self._drop_hint.setObjectName("formatsDropHint")
        self._drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drop_hint.setMinimumWidth(space(44))
        top.addWidget(self._drop_hint, 0)
        self._source_card.body.addLayout(top)
        layout.addWidget(self._source_card)

        # --- targets
        self._count = label("", "section", self)
        layout.addWidget(self._count)
        self.table = QTableWidget(0, len(VIEW_COLUMNS), self)
        self.table.setObjectName("formatsTable")
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setIconSize(QSize(24, 24))
        style_table(self.table, ROW_HEIGHT)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        self._empty = EmptyState("ban", "", "", self)
        layout.addWidget(self._empty, 1)

        self._copy_button = button("", None, self, icon="copy")
        self._copy_button.clicked.connect(self.copy_markdown)
        box = self.button_box(QDialogButtonBox.StandardButton.Close)
        row = QHBoxLayout()
        row.addWidget(self._copy_button)
        row.addStretch(1)
        row.addWidget(box)
        layout.addLayout(row)

        self.set_source(source or self._source.itemData(0) or "pdf")
        theme.manager().changed.connect(self.reload)        # row colours come from the live tokens
        self.resize(1120, 700)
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
        if source:
            self._source_badge.set_format(source)
            category = theme.category_of(source)
            self._category.setText(t(f"cat.{category.value}") if category else "")
            self._category.set_category(category)
            self._category.setVisible(category is not None)
        self.table.clearContents()          # drops the previous source's chip widgets
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._targets))
        for row, info in enumerate(self._targets):
            self._fill_row(row, info)
        self.table.resizeColumnsToContents()
        header = self.table.horizontalHeader()
        for column, minimum in ((COL_TARGET, 220), (COL_FIDELITY, 90), (COL_NEEDS, 150)):
            header.resizeSection(column, max(minimum, min(header.sectionSize(column) + space(4), 340)))
        self.table.setVisible(bool(self._targets))
        self._empty.setVisible(not self._targets)
        self._copy_button.setEnabled(bool(self._targets))
        self._count.setText(t("forms.formats.count", count=len(self._targets),
                              source=source.upper()) if self._targets else "")

    def _fill_row(self, row: int, info: TargetInfo) -> None:
        muted = not info.available
        target = QTableWidgetItem(theme.file_badge_icon(info.target, 24), entry_text(info))
        target.setToolTip(f"{entry_text(info)}\n{F.label_of(info.target)} (.{info.target})")
        target.setData(Qt.ItemDataRole.UserRole, info.target)
        if muted:
            target.setForeground(theme.color("faint"))
        self.table.setItem(row, COL_TARGET, target)

        fidelity_text = t(info.fidelity.label_key)
        fidelity = Pill(capitalize(fidelity_text), FIDELITY_TONES.get(info.fidelity, "neutral"))
        fidelity.setToolTip(t(f"forms.formats.fidelity_{info.fidelity.name.lower()}_help"))
        self.table.setItem(row, COL_FIDELITY, QTableWidgetItem(""))
        self.table.setCellWidget(row, COL_FIDELITY, _chip_cell([fidelity]))

        needs: list[QWidget] = []
        missing = set(info.missing_backends)
        for bid in info.route.requires:
            chip = Pill(t(f"backend.label.{bid}"), "warning" if bid in missing else "neutral")
            chip.setToolTip(t(f"backend.missing.{bid}") if bid in missing else t("forms.formats.installed"))
            needs.append(chip)
        if not needs:
            builtin = Pill(t("forms.formats.builtin_short"), "neutral")
            builtin.setToolTip(t("forms.formats.builtin_help"))
            needs.append(builtin)
        self.table.setItem(row, COL_NEEDS, QTableWidgetItem(""))
        self.table.setCellWidget(row, COL_NEEDS, _chip_cell(needs))

        words = plain_route(info.route)
        reason = unavailable_reason(info)
        route = QTableWidgetItem(reason or words)
        route.setToolTip(f"{words}\n{info.route.describe()}")
        route.setForeground(theme.color("warning" if reason else "muted"))
        self.table.setItem(row, COL_ROUTE, route)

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
    def _set_drop_active(self, active: bool) -> None:
        self._source_card.set_selected(active)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            self._set_drop_active(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_drop_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_drop_active(False)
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
        self._empty.set_texts(t("forms.formats.none"), t("forms.formats.none_help"))
        self._copy_button.setText(t("forms.formats.copy_markdown"))
        self.table.setHorizontalHeaderLabels([t(key) for key in VIEW_COLUMNS])
        current = self.source()
        self._source.blockSignals(True)
        try:
            for index in range(self._source.count()):
                fid = str(self._source.itemData(index))
                self._source.setItemText(index, f"{F.label_of(fid)}  ·  .{fid}")
        finally:
            self._source.blockSignals(False)
        self.set_source(current)
