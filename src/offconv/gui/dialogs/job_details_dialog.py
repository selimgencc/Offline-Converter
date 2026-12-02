"""Job details dialog: everything known about one failed (or finished) job (Section 6.5).

Message, hint, route, converter, the versions of the backends the route needs, the technical detail
(HRESULT / stderr tail / traceback) and the job's log tail.  "Tanılamayı kopyala" puts the whole
report on the clipboard as plain text, and "Yeniden dene" accepts the dialog so the shell can call
``engine.retry(job_id)``.

Layout (UI_REFRESH 5.3): a header card (source badge -> target badge, file name, status pill), the
message and the hint as callouts, a details card, and the technical detail / log in two tabs.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from offconv import paths
from offconv.core.jobs import JobSnapshot
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import STATE_PILLS, Callout, breakable_path, button, setup_layout
from offconv.gui.dialogs.formats_dialog import plain_route
from offconv.gui.widgets.ui_kit import Card, FileBadge, Pill, label, space
from offconv.i18n import t

log = logging.getLogger("offconv.gui.job_details_dialog")

RETRY = "retry"
DETAIL_ROWS: tuple[str, ...] = ("forms.job.inputs", "forms.job.outputs", "forms.job.route", "forms.job.backends")


def diagnostics(snapshot: JobSnapshot, backend_versions: dict[str, str] | None = None) -> str:
    """The plain-text report behind "Copy diagnostics"."""
    error = snapshot.error
    lines = [
        f"job: {snapshot.id}",
        f"state: {snapshot.state.value}",
        f"inputs: {', '.join(str(p) for p in snapshot.inputs)}",
        f"target: {snapshot.target}" + (f" [{snapshot.op}]" if snapshot.op else ""),
        f"route: {snapshot.route_text}",
        f"outputs: {', '.join(str(p) for p in snapshot.outputs) or '-'}",
    ]
    if backend_versions:
        lines.append("backends: " + ", ".join(f"{k}={v or '?'}" for k, v in sorted(backend_versions.items())))
    if error is not None:
        lines += [f"code: {error.code or '-'} ({error.kind})", f"message: {error.message}"]
        if error.hint:
            lines.append(f"hint: {error.hint}")
        if error.detail:
            lines += ["detail:", error.detail]
    if snapshot.warnings:
        lines.append("warnings: " + ", ".join(snapshot.warnings))
    if snapshot.log_tail:
        lines += ["log:", *snapshot.log_tail]
    return "\n".join(lines) + "\n"


def _mono(parent: QWidget) -> QPlainTextEdit:
    edit = QPlainTextEdit(parent)
    edit.setObjectName("monoView")
    edit.setReadOnly(True)
    edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    return edit


class JobDetailsDialog(FormsDialog):
    """``JobDetailsDialog.open(parent, session, snapshot)`` -> ``"retry"`` or ``None``."""

    title_key = "forms.job.title"

    def __init__(self, parent: QWidget | None = None, session=None, snapshot: JobSnapshot | None = None) -> None:
        super().__init__(parent, session)
        self.snapshot = snapshot
        self._retry = False
        self._labels: dict[str, QLabel] = {}
        self._values: dict[str, QLabel] = {}

        layout = setup_layout(QVBoxLayout(self))

        # --- header: what became what, and how it went
        header = Card(padding=space(4))
        row = QHBoxLayout()
        row.setSpacing(space(2))
        self._source_badge = FileBadge("", 40, header)
        self._arrow = QLabel(header)
        theme.set_icon(self._arrow, "arrow-right", "faint", 18)
        self._target_badge = FileBadge("", 40, header)
        row.addWidget(self._source_badge)
        row.addWidget(self._arrow)
        row.addWidget(self._target_badge)
        row.addSpacing(space(2))
        words = QVBoxLayout()
        words.setSpacing(space(0.5))
        self._name = label("", "title", header)
        self._name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        state = label("", "caption", header)
        words.addWidget(self._name)
        words.addWidget(state)
        row.addLayout(words, 1)
        self._pill = Pill("", "neutral", header)
        row.addWidget(self._pill, 0, Qt.AlignmentFlag.AlignVCenter)
        header.body.addLayout(row)
        layout.addWidget(header)
        self._values["forms.job.state"] = state

        # --- message and hint
        self._message = Callout("danger", "", self, selectable=True)
        self._hint = Callout("info", "", self, selectable=True)
        self._values["forms.job.message"] = self._message.text_label
        self._values["forms.job.hint"] = self._hint.text_label
        layout.addWidget(self._message)
        layout.addWidget(self._hint)

        # --- details
        details = Card(padding=space(4))
        grid = QGridLayout()
        grid.setHorizontalSpacing(space(4))
        grid.setVerticalSpacing(space(2))
        grid.setColumnStretch(1, 1)
        for index, key in enumerate(DETAIL_ROWS):
            name = label("", "section", details)
            value = label("", None, details, wrap=True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(name, index, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, index, 1)
            self._labels[key] = name
            self._values[key] = value
        details.body.addLayout(grid)
        layout.addWidget(details)

        # --- technical detail and log
        self._tabs = QTabWidget(self)
        self._detail = _mono(self._tabs)
        self._log = _mono(self._tabs)
        self._tabs.addTab(self._detail, "")
        self._tabs.addTab(self._log, "")
        self._tabs.setMinimumHeight(self.fontMetrics().height() * 9)
        layout.addWidget(self._tabs, 1)
        self._detail_label = QLabel(self)       # tab titles; kept as labels for callers
        self._log_label = QLabel(self)
        self._detail_label.hide()
        self._log_label.hide()

        # --- actions
        self._copy_button = button("", None, self, icon="copy")
        self._copy_button.clicked.connect(self.copy_diagnostics)
        self._logs_button = button("", "ghost", self, icon="log")
        self._logs_button.clicked.connect(lambda: self.reveal(paths.logs_dir()))
        self._retry_button = button("", "primary", self, icon="retry")
        self._retry_button.clicked.connect(self._request_retry)
        box = self.button_box(QDialogButtonBox.StandardButton.Close)
        actions = QHBoxLayout()
        actions.setSpacing(space(2))
        actions.addWidget(self._copy_button)
        actions.addWidget(self._logs_button)
        actions.addStretch(1)
        actions.addWidget(self._retry_button)
        actions.addWidget(box)
        layout.addLayout(actions)

        self.resize(820, 720)
        self.retranslate()

    # ------------------------------------------------------------------ data
    def backend_versions(self) -> dict[str, str]:
        """``{backend id: version}`` for the backends this job's route needs."""
        registry = getattr(self.session, "backends", None)
        snapshot = self.snapshot
        if registry is None or snapshot is None or snapshot.route is None:
            return {}
        return {bid: registry.status(bid).version for bid in snapshot.route.requires}

    def diagnostics_text(self) -> str:
        return diagnostics(self.snapshot, self.backend_versions()) if self.snapshot is not None else ""

    def copy_diagnostics(self) -> None:
        self.copy_text(self.diagnostics_text())

    def _request_retry(self) -> None:
        self._retry = True
        self.accept()

    def result_value(self) -> str | None:
        return RETRY if self._retry else None

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        for key, name in self._labels.items():
            name.setText(t(key))
        self._detail_label.setText(t("forms.job.detail"))
        self._log_label.setText(t("forms.job.log"))
        self._tabs.setTabText(0, t("forms.job.detail"))
        self._tabs.setTabText(1, t("forms.job.log"))
        self._copy_button.setText(t("forms.job.copy_diagnostics"))
        self._logs_button.setText(t("forms.job.open_logs"))
        self._retry_button.setText(t("forms.job.retry"))
        self._fill()

    def _fill(self) -> None:
        snapshot = self.snapshot
        if snapshot is None:
            for value in self._values.values():
                value.setText("-")
            self._name.setText(t("forms.job.title"))
            self._pill.setVisible(False)
            self._message.setVisible(False)
            self._hint.setVisible(False)
            self._detail.setPlainText("")
            self._log.setPlainText("")
            self._retry_button.setEnabled(False)
            return
        error = snapshot.error
        target = snapshot.target + (f" [{snapshot.op}]" if snapshot.op else "")
        versions = ", ".join(f"{t('backend.label.' + k)} {v}" if v else t("backend.label." + k)
                             for k, v in sorted(self.backend_versions().items()))
        self._source_badge.set_format(snapshot.source_format or snapshot.category)
        self._target_badge.set_format(snapshot.target or "file")
        self._name.setText(snapshot.display_name)
        self._pill.setVisible(True)
        self._pill.set_state(STATE_PILLS.get(snapshot.state.value, "neutral"), t(snapshot.state.label_key))
        self._values["forms.job.state"].setText(
            f"{(snapshot.source_format or '?').upper()} → {target.upper()}  ·  {t(snapshot.state.label_key)}")
        message = error.message if error else snapshot.message or "-"
        self._values["forms.job.message"].setText(message)
        self._message.set_tone("danger" if error else "success")
        self._message.setVisible(error is not None)
        self._values["forms.job.hint"].setText(error.hint if error and error.hint else "-")
        self._hint.setVisible(bool(error and error.hint))
        self._values["forms.job.inputs"].setText(
            "\n".join(breakable_path(str(p)) for p in snapshot.inputs) or "-")
        self._values["forms.job.outputs"].setText(
            "\n".join(breakable_path(str(p)) for p in snapshot.outputs) or "-")
        route_words = plain_route(snapshot.route) if snapshot.route is not None else ""
        self._values["forms.job.route"].setText(snapshot.route_text or "-")
        self._values["forms.job.route"].setToolTip(route_words)
        self._values["forms.job.backends"].setText(versions or "-")
        detail = error.detail if error and error.detail else ""
        self._detail.setPlainText(detail or t("forms.job.no_detail"))
        self._log.setPlainText("\n".join(snapshot.log_tail) or t("forms.job.no_log"))
        self._tabs.setCurrentIndex(0 if detail else 1)
        self._retry_button.setEnabled(snapshot.state.terminal)
