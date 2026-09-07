"""The bottom bar: global progress, counts, ETA, backend badges and the run buttons (Section 6.4)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from offconv.gui import theme
from offconv.i18n import t

log = logging.getLogger("offconv.gui.status_bar")

# Badges shown in the bar, in display order.
BADGE_BACKENDS: tuple[str, ...] = ("office.word", "office.powerpoint", "office.excel",
                                   "ffmpeg", "libreoffice", "bsdtar")


@dataclass(frozen=True)
class BackendBadge:
    """One backend badge: green when the probe succeeded, grey otherwise."""

    backend_id: str
    label: str
    available: bool
    tooltip: str = ""


def format_eta(seconds: float | None) -> str:
    """``00:41`` / ``1:02:03``; an unknown ETA renders as an em dash."""
    if seconds is None or seconds < 0:
        return "—"
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class StatusBar(QWidget):
    """A plain widget (not ``QStatusBar``) so the layout of Section 6.1 can be reproduced exactly."""

    backendClicked = Signal(str)     # backend id
    recurseToggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statusBar")
        unit = self.fontMetrics().height()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(unit // 2, unit // 4, unit // 2, unit // 4)
        layout.setSpacing(unit // 2)

        self._progress = QProgressBar(self)
        self._progress.setObjectName("globalProgress")
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        self._progress.setMinimumWidth(unit * 8)
        self._progress.setMaximumWidth(unit * 16)
        self._progress.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout.addWidget(self._progress)

        self._counts = QLabel(self)
        self._counts.setObjectName("statusCounts")
        layout.addWidget(self._counts)

        self._recurse = QCheckBox(self)
        self._recurse.setObjectName("recurseToggle")
        self._recurse.hide()
        self._recurse.toggled.connect(self.recurseToggled)
        layout.addWidget(self._recurse)

        layout.addStretch(1)

        self._badges_row = QHBoxLayout()
        self._badges_row.setSpacing(unit // 3)
        layout.addLayout(self._badges_row)
        self._badges: dict[str, QToolButton] = {}

        self._buttons_row = QHBoxLayout()
        self._buttons_row.setSpacing(unit // 3)
        layout.addLayout(self._buttons_row)
        self._buttons: dict[str, QToolButton] = {}
        self.retranslate()
        self.set_progress({})

    # -------------------------------------------------------------- actions
    def bind_actions(self, **actions: QAction) -> None:
        """Create one tool button per named :class:`QAction` (``start``, ``cancel``, ``log``, ...)."""
        for button in self._buttons.values():
            self._buttons_row.removeWidget(button)
            button.deleteLater()
        self._buttons = {}
        for name, action in actions.items():
            if action is None:
                continue
            button = QToolButton(self)
            button.setObjectName(f"statusButton_{name}")
            button.setDefaultAction(action)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            self._buttons_row.addWidget(button)
            self._buttons[name] = button

    def button(self, name: str) -> QToolButton | None:
        return self._buttons.get(name)

    # -------------------------------------------------------------- progress
    def set_progress(self, progress: dict[str, Any]) -> None:
        """Apply one ``engine.batch_progress()`` payload."""
        fraction = float(progress.get("fraction") or 0.0)
        self._progress.setValue(round(fraction * 100))
        total = int(progress.get("total") or 0)
        if not total:
            self._counts.setText(t("gui.status.idle"))
            self._progress.setVisible(False)
            return
        self._progress.setVisible(True)
        done = int(progress.get("done", 0)) + int(progress.get("skipped", 0)) + int(
            progress.get("cancelled", 0))
        text = t("gui.status.counts", done=done, total=total, running=int(progress.get("running", 0)),
                 failed=int(progress.get("failed", 0)))
        eta = progress.get("eta_s")
        if progress.get("running") or progress.get("queued"):
            text = f"{text} · {t('gui.status.eta', time=format_eta(eta))}"
        self._counts.setText(text)

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._counts.setText(f"{self._counts.text()} · {t('gui.status.paused')}")

    def percent(self) -> int:
        return self._progress.value()

    # -------------------------------------------------------------- backends
    def set_backends(self, badges: list[BackendBadge]) -> None:
        """Rebuild the badge row."""
        for button in self._badges.values():
            self._badges_row.removeWidget(button)
            button.deleteLater()
        self._badges = {}
        for badge in badges:
            button = QToolButton(self)
            button.setObjectName("backendBadge")
            button.setText(f"{badge.label} ●")
            button.setToolTip(badge.tooltip or badge.label)
            button.setProperty("available", "true" if badge.available else "false")
            button.setAutoRaise(True)
            button.clicked.connect(lambda _checked=False, bid=badge.backend_id:
                                   self.backendClicked.emit(bid))
            palette = button.palette()
            palette.setColor(button.foregroundRole(),
                             theme.manager().color("success" if badge.available else "muted"))
            button.setPalette(palette)
            self._badges_row.addWidget(button)
            self._badges[badge.backend_id] = button

    def badges(self) -> dict[str, QToolButton]:
        return dict(self._badges)

    # ------------------------------------------------------- folder recursion
    def show_recurse_toggle(self, visible: bool, checked: bool = True) -> None:
        """The one-line "include sub-folders" toggle that appears after a folder drop."""
        self._recurse.blockSignals(True)
        self._recurse.setChecked(checked)
        self._recurse.blockSignals(False)
        self._recurse.setVisible(visible)

    def recurse_visible(self) -> bool:
        """``True`` once the toggle has been switched on (independent of the window being shown)."""
        return not self._recurse.isHidden()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self._recurse.setText(t("gui.status.recurse"))
        if not self._progress.isVisible():
            self._counts.setText(t("gui.status.idle"))
