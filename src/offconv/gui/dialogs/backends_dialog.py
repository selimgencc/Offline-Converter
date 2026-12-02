"""Backends dialog: what is installed, where it is and what it would cost to add (Section 6.6).

One card per engine (UI_REFRESH 5.3): name, status pill, version, the path (muted, wrapping instead
of clipping, with a copy button) and - when the engine is missing - why, and how to install it.

:class:`BackendsTable` is the reusable half - the Settings dialog embeds the very same widget on
its "Araçlar" page.  "Yeniden algıla" clears the probe cache and re-probes everything; "Sına" does
the same for one backend and reports the outcome in the status line.  Probing is read-only: the
Office probes only read the registry, so no COM object is ever created here.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from offconv.core.backends import BackendRegistry, ProbeResult
from offconv.core.formats import Category
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import Callout, PathField, button, clear_layout, scroll_page, setup_layout
from offconv.gui.widgets.ui_kit import Card, FileBadge, Pill, label, set_role, set_variant, space
from offconv.i18n import t

log = logging.getLogger("offconv.gui.backends_dialog")

#: What each engine is good for, shown as its badge (a format id or a category glyph).
BACKEND_BADGES: dict[str, Category | str] = {
    "office.word": "docx", "office.powerpoint": "pptx", "office.excel": "xlsx",
    "libreoffice": Category.DOCUMENT, "ffmpeg": Category.VIDEO, "pymupdf": "pdf", "pymupdf4llm": "md",
    "pdf2docx": "pdf", "pillow": Category.IMAGE, "pillow_heif": "heic", "pillow_jxl": "jxl",
    "py7zr": "7z", "bsdtar": Category.ARCHIVE,
}


class BackendCard(Card):
    """One engine: badge, name, status pill, version, path or missing reason, install hint."""

    clicked = Signal(str)
    testRequested = Signal(str)

    def __init__(self, backend_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent, padding=space(3))
        self.setObjectName("backendCard")
        self.backend_id = backend_id
        self.set_interactive(True)
        row = QHBoxLayout()
        row.setSpacing(space(3))
        self.badge = FileBadge(BACKEND_BADGES.get(backend_id, Category.DOCUMENT), 32, self)
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(space(1))
        top = QHBoxLayout()
        top.setSpacing(space(2))
        self.name_label = label("", None, self)
        self.name_label.setObjectName("backendName")
        self.name_label.setWordWrap(True)
        top.addWidget(self.name_label, 1)
        self.status_pill = Pill("", "neutral", self)
        top.addWidget(self.status_pill, 0, Qt.AlignmentFlag.AlignTop)
        self.test_button = button("", "ghost", self)
        set_variant(self.test_button, "ghost", "small")
        self.test_button.clicked.connect(lambda: self.testRequested.emit(self.backend_id))
        top.addWidget(self.test_button, 0, Qt.AlignmentFlag.AlignTop)
        text.addLayout(top)
        self.version_label = label("", "caption", self)
        text.addWidget(self.version_label)
        self.path_field = PathField("", self)
        text.addWidget(self.path_field)
        self.reason_label = label("", "muted", self, wrap=True)
        text.addWidget(self.reason_label)
        self.hint = Callout("warning", "", self, selectable=True)
        text.addWidget(self.hint)
        row.addLayout(text, 1)
        self.body.addLayout(row)
        self.result: ProbeResult | None = None

    def set_result(self, name: str, result: ProbeResult, hint: str) -> None:
        self.result = result
        self.name_label.setText(name)
        if result.available:
            self.status_pill.set_state("success", t("forms.backends.available"))
        else:
            self.status_pill.set_state("warning", t("forms.backends.missing"))
        self.version_label.setText(t("forms.backends.version", version=result.version) if result.version
                                   else t("forms.backends.version_unknown"))
        self.version_label.setVisible(result.available)
        self.path_field.set_path(result.path)
        self.path_field.setVisible(bool(result.path))
        reason = t(result.reason) if (not result.available and result.reason) else ""
        self.reason_label.setText(reason)
        self.reason_label.setVisible(bool(reason))
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint) and not result.available)
        self.test_button.setText(t("forms.backends.test"))
        self.path_field.retranslate()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit(self.backend_id)
        super().mousePressEvent(event)


class BackendsTable(QWidget):
    """Every backend as a card, with Re-detect and Test (embedded by Settings > Araçlar)."""

    statusChanged = Signal()

    def __init__(self, backends: BackendRegistry, parent: QWidget | None = None, *, columns: int = 2) -> None:
        super().__init__(parent)
        self.setObjectName("backendsTable")
        self.backends = backends
        self.columns = max(1, int(columns))
        self.cards: dict[str, BackendCard] = {}
        self._selected: str | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(space(3))

        bar = QHBoxLayout()
        bar.setSpacing(space(2))
        self.summary = label("", "muted", self)
        bar.addWidget(self.summary, 1)
        self.redetect_button = button("", None, self, icon="retry")
        self.redetect_button.clicked.connect(self.redetect)
        self.test_button = button("", None, self, icon="check-circle")
        self.test_button.clicked.connect(self.test_selected)
        self.test_button.setVisible(False)   # each card has its own "Sına"; kept for callers
        bar.addWidget(self.redetect_button)
        layout.addLayout(bar)
        self.status = label("", "caption", self, wrap=True)
        self.status.setObjectName("backendsStatus")
        self.status.setVisible(False)
        layout.addWidget(self.status)

        self.grid = QGridLayout()
        self.grid.setSpacing(space(3))
        layout.addLayout(self.grid)

        self.refresh()
        self.retranslate()

    # ----------------------------------------------------------------- cards
    def refresh(self) -> None:
        """Redraw the cards from the registry's cached probe results."""
        rows = sorted(self.backends.all_status().items(),
                      key=lambda item: (not item[1].available, self.backends.label(item[0]).lower()))
        if [bid for bid, _r in rows] != list(self.cards):
            clear_layout(self.grid)
            self.cards = {}
            for index, (backend_id, _result) in enumerate(rows):
                card = BackendCard(backend_id, self)
                card.clicked.connect(self.select)
                card.testRequested.connect(self.test_backend)
                self.grid.addWidget(card, index // self.columns, index % self.columns)
                self.cards[backend_id] = card
            for column in range(self.columns):
                self.grid.setColumnStretch(column, 1)
        for backend_id, result in rows:
            hint = "" if result.available else self.backends.install_hint(backend_id)
            self.cards[backend_id].set_result(self.backends.label(backend_id), result, hint)
        missing = sum(1 for _bid, result in rows if not result.available)
        self.summary.setText(t("forms.backends.summary", ready=len(rows) - missing, missing=missing))
        self._update_selection()

    def select(self, backend_id: str) -> None:
        self._selected = backend_id if backend_id in self.cards else None
        self._update_selection()

    def _update_selection(self) -> None:
        for backend_id, card in self.cards.items():
            card.set_selected(backend_id == self._selected)

    def selected_backend(self) -> str | None:
        if self._selected in self.cards:
            return self._selected
        return next(iter(self.cards), None)

    # --------------------------------------------------------------- actions
    def redetect(self) -> None:
        """"Re-detect": drop every cached probe result and probe again."""
        self.backends.refresh_all()
        self.refresh()
        self.status.setText("")
        self.status.setVisible(False)
        self.statusChanged.emit()

    def test_backend(self, backend_id: str) -> None:
        """Re-probe one backend and report the result in the status line."""
        self.select(backend_id)
        result = self.backends.status(backend_id, refresh=True)
        name = self.backends.label(backend_id)
        if result.available:
            self.status.setText(t("forms.backends.test_ok", backend=name, version=result.version or "?"))
            set_role(self.status, "success")
        else:
            self.status.setText(t("forms.backends.test_failed", backend=name))
            set_role(self.status, "warning")
        self.status.setVisible(True)
        self.refresh()
        self.statusChanged.emit()

    def test_selected(self) -> None:
        """Re-probe the selected backend (the first one when nothing is selected)."""
        backend_id = self.selected_backend()
        if backend_id is not None:
            self.test_backend(backend_id)

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self.redetect_button.setText(t("forms.backends.redetect"))
        self.test_button.setText(t("forms.backends.test"))
        self.refresh()


class BackendsDialog(FormsDialog):
    """Tools > Backends."""

    title_key = "forms.backends.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        layout = setup_layout(QVBoxLayout(self))
        self._intro = label("", "muted", self, wrap=True)
        layout.addWidget(self._intro)
        area, column = scroll_page(self)
        self.table = BackendsTable(session.backends, area.widget(), columns=2)
        column.addWidget(self.table)
        column.addStretch(1)
        layout.addWidget(area, 1)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Close))
        self.resize(900, 640)
        self.retranslate()

    def retranslate(self) -> None:
        super().retranslate()
        self._intro.setText(t("forms.backends.intro"))
        self.table.retranslate()


__all__ = ["BACKEND_BADGES", "BackendCard", "BackendsDialog", "BackendsTable"]
