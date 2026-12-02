"""The bottom summary bar (UI_REFRESH 5.1): queue summary, overall progress, backend dots, log toggle.

Left: "12 dosya · 8 grup · 541 KB".  Centre: a thin progress bar with "5/12 bitti · 1 hata" (or a
plain "12 dosya dönüştürülmeye hazır" before anything ran - never an empty grey box).  Right: one
coloured dot per backend (label beside it while there is room) and the log toggle.  The run
buttons live in the header now; :meth:`StatusBar.bind_actions` still turns any action into a
small ghost button.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from offconv import i18n
from offconv.gui import theme
from offconv.i18n import t

log = logging.getLogger("offconv.gui.status_bar")

# Badges shown in the bar, in display order.
BADGE_BACKENDS: tuple[str, ...] = ("office.word", "office.powerpoint", "office.excel",
                                   "ffmpeg", "libreoffice", "bsdtar")

# Short, stable badge captions.  ``backend.label.*`` spells the product out ("Microsoft
# PowerPoint", "bsdtar (Windows tar.exe)"), which does not fit a 1180 px status bar next to five
# siblings and the run buttons; these are the fallbacks used when the catalog carries no
# ``gui.badge.<id>`` key, so a badge never renders as "Mic...t".
BADGE_FALLBACK_LABELS: dict[str, str] = {
    "office.word": "Word",
    "office.powerpoint": "PowerPoint",
    "office.excel": "Excel",
    "ffmpeg": "ffmpeg",
    "libreoffice": "LibreOffice",
    "bsdtar": "bsdtar",
}

BADGE_DOT = "●"                 # the dot that carries the availability colour (tooltips, tests)
COUNTS_MIN_CHARS = 10                # the counts label never shrinks below this many characters
DOT_SIZE = 8                         # px of the painted availability dot
PROGRESS_WIDTH = 140                 # px of the overall progress bar


def dot_icon(color: QColor | str, size: int = DOT_SIZE, ratio: float = 2.0) -> QIcon:
    """A filled circle (the backend availability dot)."""
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    finally:
        painter.end()
    return QIcon(pixmap)


def badge_label(backend_id: str) -> str:
    """The short caption of a backend badge ("Word", "PowerPoint", "ffmpeg")."""
    key = f"gui.badge.{backend_id}"
    if i18n.has_key(key) or i18n.has_key(key, i18n.FALLBACK_LANGUAGE):
        return t(key)
    return BADGE_FALLBACK_LABELS.get(backend_id, backend_id.rsplit(".", 1)[-1])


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


class ElidingLabel(QLabel):
    """A label that shortens itself instead of pushing its neighbours out of the bar.

    ``text()`` always returns the full string (and so does the tooltip); only the painted text is
    elided, so a narrow window costs a few trailing characters rather than a broken layout.
    """

    def __init__(self, parent: QWidget | None = None, *, min_chars: int = COUNTS_MIN_CHARS) -> None:
        super().__init__(parent)
        self._min_chars = max(1, min_chars)
        # Preferred (not Ignored): the label is the one item of the bar that may shrink, but it
        # still claims ``minimumSizeHint``, so a full bar costs it its tail - never its whole
        # width, which is what "0/4 bitti" being squeezed to 15 px looked like.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        floor = self.fontMetrics().averageCharWidth() * self._min_chars
        return QSize(min(hint.width(), floor), hint.height())

    def elided_text(self) -> str:
        """What the label actually paints at its current width."""
        return self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                             self.contentsRect().width())

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        self.style().drawItemText(painter, self.contentsRect(), int(self.alignment()),
                                  self.palette(), self.isEnabled(), self.elided_text(),
                                  self.foregroundRole())


def discard_widget(widget: QWidget | None) -> None:
    """Drop *widget* out of its layout **and** out of its parent's child list.

    ``QLayout.removeWidget`` alone leaves the widget parented and visible: it keeps whatever
    geometry it had, or falls back to ``(0, 0)``, which is how six stale backend badges ended up
    painted on top of each other over the progress bar.  ``deleteLater`` only frees it at the next
    event-loop turn, so the smear survives every repaint until then.
    """
    if widget is None:
        return
    parent = widget.parentWidget()
    layout = parent.layout() if parent is not None else None
    if layout is not None:
        layout.removeWidget(widget)
    widget.setParent(None)
    widget.deleteLater()


class StatusBar(QWidget):
    """A plain widget (not ``QStatusBar``) so the summary/progress/backends layout is exact."""

    backendClicked = Signal(str)     # backend id
    recurseToggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statusBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        unit = self.fontMetrics().height()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(unit, unit // 3, unit // 2, unit // 3)
        layout.setSpacing(unit // 2)

        # left: the queue summary ("12 dosya · 8 grup · 541 KB")
        self.summary_label = ElidingLabel(self, min_chars=8)
        self.summary_label.setObjectName("queueSummary")
        self.summary_label.hide()
        layout.addWidget(self.summary_label, 2)

        self._recurse = QCheckBox(self)
        self._recurse.setObjectName("recurseToggle")
        self._recurse.hide()
        self._recurse.toggled.connect(self.recurseToggled)
        layout.addWidget(self._recurse)

        # centre: state icon + thin bar + "5/12 bitti · 1 hata"
        self._state_icon = QLabel(self)
        self._state_icon.setObjectName("statusStateIcon")
        self._state_icon.setFixedSize(16, 16)
        layout.addWidget(self._state_icon)
        self._progress = QProgressBar(self)
        self._progress.setObjectName("globalProgress")
        self._progress.setProperty("variant", "thin")
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        self._progress.setFixedWidth(PROGRESS_WIDTH)
        self._progress.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(self._progress, 0, Qt.AlignmentFlag.AlignVCenter)

        self._counts = ElidingLabel(self)
        self._counts.setObjectName("statusCounts")
        layout.addWidget(self._counts, 3)

        # right: backend dots, then the action buttons (log toggle)
        self._badges_row = QHBoxLayout()
        self._badges_row.setSpacing(0)
        layout.addLayout(self._badges_row)
        self._badges: dict[str, QToolButton] = {}
        self._badges_compact = False

        self._divider = QFrame(self)
        self._divider.setObjectName("statusDivider")
        self._divider.setFrameShape(QFrame.Shape.VLine)
        self._divider.setFixedWidth(1)
        self._divider.setFixedHeight(unit)
        layout.addWidget(self._divider)

        self._buttons_row = QHBoxLayout()
        self._buttons_row.setSpacing(unit // 4)
        layout.addLayout(self._buttons_row)
        self._buttons: dict[str, QToolButton] = {}
        self._state = ""
        self.retranslate()
        self.set_progress({})

    # -------------------------------------------------------------- actions
    def bind_actions(self, **actions: QAction) -> None:
        """Create one small ghost button per named :class:`QAction` (``log``, ...)."""
        for button in self._buttons.values():
            discard_widget(button)
        self._buttons = {}
        for name, action in actions.items():
            if action is None:
                continue
            button = QToolButton(self)
            button.setObjectName(f"statusButton_{name}")
            button.setDefaultAction(action)
            button.setProperty("variant", "ghost")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._buttons_row.addWidget(button)
            self._buttons[name] = button

    def button(self, name: str) -> QToolButton | None:
        return self._buttons.get(name)

    # -------------------------------------------------------------- summary
    def set_summary(self, text: str) -> None:
        """The left-hand queue summary ("12 dosya · 8 grup · 541 KB"); hidden while empty."""
        self.summary_label.setText(text)
        self.summary_label.setVisible(bool(text))
        self._refit()

    # -------------------------------------------------------------- progress
    def set_progress(self, progress: dict[str, Any]) -> None:
        """Apply one ``engine.batch_progress()`` payload."""
        fraction = float(progress.get("fraction") or 0.0)
        self._progress.setValue(round(fraction * 100))
        total = int(progress.get("total") or 0)
        if not total:
            self._apply_state("idle")
            self._counts.setText(t("gui.status.idle"))
            return
        done = int(progress.get("done", 0)) + int(progress.get("skipped", 0)) + int(
            progress.get("cancelled", 0))
        failed = int(progress.get("failed", 0))
        running = int(progress.get("running", 0))
        queued = int(progress.get("queued", 0))
        if not (done or failed or running):
            self._apply_state("ready")
            self._counts.setText(t("gui.status.queued_n", count=total))
            return
        parts = [t("gui.status.progress", done=done, total=total)]
        if running:
            parts.append(t("gui.status.running_n", count=running))
        if failed:
            parts.append(t("gui.status.failed_n", count=failed))
        eta = progress.get("eta_s")
        # "kalan —" says nothing, so the ETA only joins the line once the engine can estimate one.
        if (running or queued) and eta is not None and eta >= 0:
            parts.append(t("gui.status.eta", time=format_eta(eta)))
        finished = not (running or queued)
        if finished:
            self._apply_state("failed" if failed else "finished")
        else:
            self._apply_state("running")
        self._counts.setText(" · ".join(parts))
        self._refit()

    def _apply_state(self, state: str) -> None:
        """Bar visibility/colour and the little state icon for idle/ready/running/finished/failed."""
        self._state = state
        self._progress.setVisible(state in ("running", "finished", "failed"))
        # A finished batch with a failure keeps a green bar (most of it worked); the icon and the
        # "1 hata" text carry the problem instead of painting the whole bar red.
        variant = {"finished": "success", "failed": "success"}.get(state, "")
        theme.set_property(self._progress, "variant", f"thin-{variant}" if variant else "thin")
        icon = {"ready": ("clock", "muted"), "running": ("loader", "accent"),
                "finished": ("check-circle", "success"), "failed": ("alert-triangle", "danger")}.get(state)
        if icon is None:
            theme.set_icon(self._state_icon, "", "muted", 16)
            self._state_icon.clear()
            self._state_icon.hide()
        else:
            theme.set_icon(self._state_icon, icon[0], icon[1], 16)
            self._state_icon.show()

    def state(self) -> str:
        """``idle`` / ``ready`` / ``running`` / ``finished`` / ``failed`` (what the bar shows)."""
        return self._state

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._counts.setText(f"{self._counts.text()} · {t('gui.status.paused')}")

    def percent(self) -> int:
        return self._progress.value()

    # -------------------------------------------------------------- backends
    def set_backends(self, badges: list[BackendBadge]) -> None:
        """Rebuild the backend dots (green = available, grey = missing; tooltip = details)."""
        for button in self._badges.values():
            discard_widget(button)
        self._badges = {}
        manager = theme.manager()
        for badge in badges:
            button = QToolButton(self)
            button.setObjectName("backendBadge")
            button.setText(badge.label)
            button.setIcon(dot_icon(manager.color("success" if badge.available else "faint")))
            button.setIconSize(QSize(DOT_SIZE, DOT_SIZE))
            state = t("backend.status.available") if badge.available else t("backend.status.missing")
            tooltip = badge.tooltip or badge.label
            button.setToolTip(f"{BADGE_DOT} {state}\n{tooltip}" if state else tooltip)
            button.setAccessibleName(f"{badge.label}: {state}")
            button.setProperty("available", "true" if badge.available else "false")
            button.setProperty("backendId", badge.backend_id)
            button.setAutoRaise(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            # Fixed: the dots keep their caption; the counts label gives way when the bar is narrow.
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _checked=False, bid=badge.backend_id:
                                   self.backendClicked.emit(bid))
            self._badges_row.addWidget(button)
            self._badges[badge.backend_id] = button
        self._apply_badge_style()

    def badges(self) -> dict[str, QToolButton]:
        return dict(self._badges)

    def _apply_badge_style(self) -> None:
        style = (Qt.ToolButtonStyle.ToolButtonIconOnly if self._badges_compact
                 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for button in self._badges.values():
            button.setToolButtonStyle(style)

    def badges_compact(self) -> bool:
        """True while the dots are shown without their captions (narrow windows)."""
        return self._badges_compact

    def _fit_badges(self, width: int) -> None:
        """Drop the captions when the bar is too narrow for them (the tooltips keep the names)."""
        if not self._badges:
            return
        metrics = self.fontMetrics()
        labelled = sum(b.fontMetrics().horizontalAdvance(b.text()) + DOT_SIZE + 22
                       for b in self._badges.values())
        fixed = (PROGRESS_WIDTH + 16 + 40 + metrics.height() * 2
                 + sum(b.sizeHint().width() for b in self._buttons.values()))
        texts = (metrics.horizontalAdvance(self.summary_label.text())
                 + metrics.horizontalAdvance(self._counts.text()) + 24)
        compact = width < labelled + fixed + texts
        if compact != self._badges_compact:
            self._badges_compact = compact
            self._apply_badge_style()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._fit_badges(event.size().width())

    def _refit(self) -> None:
        if self.width() > 0:
            self._fit_badges(self.width())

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
        if self._state in ("", "idle"):
            self._counts.setText(t("gui.status.idle"))
