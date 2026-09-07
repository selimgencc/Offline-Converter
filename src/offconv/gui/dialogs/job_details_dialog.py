"""Job details dialog: everything known about one failed (or finished) job (Section 6.5).

Message, hint, route, converter, the versions of the backends the route needs, the technical detail
(HRESULT / stderr tail / traceback) and the job's log tail.  "Tanılamayı kopyala" puts the whole
report on the clipboard as plain text, and "Yeniden dene" accepts the dialog so the shell can call
``engine.retry(job_id)``.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from offconv import paths
from offconv.core.jobs import JobSnapshot
from offconv.gui.dialogs._base import FormsDialog
from offconv.i18n import t

log = logging.getLogger("offconv.gui.job_details_dialog")

RETRY = "retry"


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


class JobDetailsDialog(FormsDialog):
    """``JobDetailsDialog.open(parent, session, snapshot)`` -> ``"retry"`` or ``None``."""

    title_key = "forms.job.title"

    def __init__(self, parent: QWidget | None = None, session=None, snapshot: JobSnapshot | None = None) -> None:
        super().__init__(parent, session)
        self.snapshot = snapshot
        self._retry = False

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._labels: dict[str, QLabel] = {}
        self._values: dict[str, QLabel] = {}
        for key in ("forms.job.state", "forms.job.message", "forms.job.hint", "forms.job.inputs",
                    "forms.job.outputs", "forms.job.route", "forms.job.backends"):
            name = QLabel(self)
            value = QLabel(self)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(name, value)
            self._labels[key] = name
            self._values[key] = value
        layout.addLayout(form)

        self._detail_label = QLabel(self)
        self._detail = QPlainTextEdit(self)
        self._detail.setReadOnly(True)
        self._detail.setMaximumHeight(self.fontMetrics().height() * 8)
        layout.addWidget(self._detail_label)
        layout.addWidget(self._detail)

        self._log_label = QLabel(self)
        self._log = QPlainTextEdit(self)
        self._log.setReadOnly(True)
        self._log.setMaximumHeight(self.fontMetrics().height() * 8)
        layout.addWidget(self._log_label)
        layout.addWidget(self._log)

        buttons = QHBoxLayout()
        self._copy_button = QPushButton(self)
        self._copy_button.clicked.connect(self.copy_diagnostics)
        self._logs_button = QPushButton(self)
        self._logs_button.clicked.connect(lambda: self.reveal(paths.logs_dir()))
        self._retry_button = QPushButton(self)
        self._retry_button.clicked.connect(self._request_retry)
        buttons.addWidget(self._copy_button)
        buttons.addWidget(self._logs_button)
        buttons.addStretch(1)
        buttons.addWidget(self._retry_button)
        layout.addLayout(buttons)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Close))

        self.resize(self.fontMetrics().averageCharWidth() * 100, self.fontMetrics().height() * 34)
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
        for key, label in self._labels.items():
            label.setText(t(key))
        self._detail_label.setText(t("forms.job.detail"))
        self._log_label.setText(t("forms.job.log"))
        self._copy_button.setText(t("forms.job.copy_diagnostics"))
        self._logs_button.setText(t("forms.job.open_logs"))
        self._retry_button.setText(t("forms.job.retry"))
        self._fill()

    def _fill(self) -> None:
        snapshot = self.snapshot
        if snapshot is None:
            for value in self._values.values():
                value.setText("-")
            self._detail.setPlainText("")
            self._log.setPlainText("")
            self._retry_button.setEnabled(False)
            return
        error = snapshot.error
        target = snapshot.target + (f" [{snapshot.op}]" if snapshot.op else "")
        versions = ", ".join(f"{k} {v}" if v else k for k, v in sorted(self.backend_versions().items()))
        self._values["forms.job.state"].setText(f"{t(snapshot.state.label_key)} - {target}")
        self._values["forms.job.message"].setText(error.message if error else snapshot.message or "-")
        self._values["forms.job.hint"].setText(error.hint if error and error.hint else "-")
        self._values["forms.job.inputs"].setText("\n".join(str(p) for p in snapshot.inputs) or "-")
        self._values["forms.job.outputs"].setText("\n".join(str(p) for p in snapshot.outputs) or "-")
        self._values["forms.job.route"].setText(snapshot.route_text or "-")
        self._values["forms.job.backends"].setText(versions or "-")
        self._detail.setPlainText(error.detail if error and error.detail else "")
        self._log.setPlainText("\n".join(snapshot.log_tail))
        self._retry_button.setEnabled(snapshot.state.terminal)
