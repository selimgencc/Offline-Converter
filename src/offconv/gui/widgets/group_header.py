"""The card header of a queue group (UI_REFRESH 5.1).

``[badge] Sunumlar (2)  →  [PDF ▾]  PowerPoint · yerel            ▬▬▬▭ 1/2 bitti``

* the category badge in the file-type colour, the group name and count;
* the target as a pill (:class:`TargetPill`: badge + short format name, a menu with every target
  grouped by category and the unavailable ones last, each naming what it needs);
* the backend chip (red when a backend is missing - double-click opens the Backends dialog);
* a per-group progress summary on the right.

The header paints the top of the group's card itself (rounded top corners, a whisper of the
category colour); :class:`~offconv.gui.widgets.queue_view.QueueView` paints the rows below it.

Any picker that speaks the ``TargetPicker`` contract (``set_targets(targets, current)``,
``current()``, ``targetChanged(str, object)``, ``retranslate()``) can be injected with
*picker_factory*; :class:`SimpleTargetPicker` is the plain-combo fallback.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from offconv.core import formats as F
from offconv.core.converter import Fidelity
from offconv.core.formats import CATEGORY_ORDER, Category
from offconv.gui import theme
from offconv.i18n import has_key, t

log = logging.getLogger("offconv.gui.group_header")

try:  # the forms half owns the real picker's helpers; the shell has to run without them
    from offconv.gui.widgets.target_picker import entry_text as _entry_text
    from offconv.gui.widgets.target_picker import short_text as _short_text
except ImportError:  # pragma: no cover - only while the forms half is not on disk
    def _short_text(info: Any) -> str:
        return str(info.target).upper()

    def _entry_text(info: Any) -> str:
        return str(info.label)

#: Vertical gap (px) between two group cards; the header paints below it.
CARD_GAP = 10
#: Height (px) of the header band itself.
BAND_HEIGHT = 48
#: Width (px) of the per-group progress bar.
GROUP_BAR_WIDTH = 84


def _needs_text(info: Any) -> str:
    missing = getattr(info, "missing_backends", ()) or ()
    if not missing:
        return ""
    names = []
    for backend in missing:
        key = f"gui.badge.{backend}"
        names.append(t(key) if has_key(key) or has_key(key, "en") else backend)
    return t("gui.group.needs", backend=", ".join(names))


class SimpleTargetPicker(QWidget):
    """Minimal combo picker (same signals and methods as ``TargetPicker``, no sections)."""

    targetChanged = Signal(str, object)
    unavailableClicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._combo = QComboBox(self)
        self._combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        layout.addWidget(self._combo)
        self._targets: list[Any] = []
        self._combo.currentIndexChanged.connect(self._on_index_changed)

    def set_targets(self, targets: list[Any], current: tuple[str, str | None] | None = None) -> None:
        self._targets = list(targets)
        self._combo.blockSignals(True)
        self._combo.clear()
        for info in self._targets:
            # Short in the closed combo, the full label in the tooltip: ``info.label`` can be
            # "PDF - slayt, dinleyici notu veya not sayfası", which no group header can show.
            self._combo.addItem(theme.file_badge_icon(info.target, 16), _short_text(info), (info.target, info.op))
            row = self._combo.count() - 1
            tip = _entry_text(info)
            if not info.available:
                tip = f"{tip}\n" + t("gui.group.needs", backend=", ".join(info.missing_backends))
            self._combo.setItemData(row, tip, Qt.ItemDataRole.ToolTipRole)
        if current is not None:
            index = self._combo.findData(current)
            if index < 0:
                self._combo.addItem(self._fallback_label(current), current)
                index = self._combo.count() - 1
            self._combo.setCurrentIndex(index)
        self._combo.blockSignals(False)
        self._sync_tooltip()

    def _sync_tooltip(self) -> None:
        tip = self._combo.itemData(self._combo.currentIndex(), Qt.ItemDataRole.ToolTipRole)
        self._combo.setToolTip(str(tip) if tip else self._combo.currentText())

    @staticmethod
    def _fallback_label(current: tuple[str, str | None]) -> str:
        from offconv.gui.models.queue_model import target_label

        return target_label(current[0], current[1])

    def current(self) -> tuple[str, str | None] | None:
        data = self._combo.currentData()
        return (str(data[0]), data[1]) if data else None

    def _on_index_changed(self, _index: int) -> None:
        self._sync_tooltip()
        data = self._combo.currentData()
        if data:
            self.targetChanged.emit(str(data[0]), data[1])

    def retranslate(self) -> None:
        self.set_targets(self._targets, self.current())


class ElidedChip(QLabel):
    """A chip label that keeps its whole text (``text()``, tooltip) but paints it elided.

    The stylesheet still draws the chip background (``QFrame.paintEvent``), so a narrow header
    costs the backend chip its tail ("Microsoft PowerPo…") instead of overlapping its neighbours.
    """

    MIN_WIDTH = 56

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), self.MIN_WIDTH), hint.height())

    def paintEvent(self, event: Any) -> None:
        QFrame.paintEvent(self, event)
        painter = QPainter(self)
        try:
            rect = self.contentsRect()
            text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
            self.style().drawItemText(painter, rect, int(Qt.AlignmentFlag.AlignCenter), self.palette(),
                                      self.isEnabled(), text, self.foregroundRole())
        finally:
            painter.end()


class TargetPill(QToolButton):
    """The group's target as a pill: ``[PDF badge] PDF ▾`` with a menu of every target.

    Available targets are grouped by their category; targets whose route misses a backend come
    last, labelled with what they need, and choosing one emits :attr:`unavailableClicked` instead
    of changing the target.
    """

    targetChanged = Signal(str, object)          # target id, op or None
    unavailableClicked = Signal(str)             # target id of the unavailable entry

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("targetPill")
        self.setProperty("chip", "true")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setIconSize(QSize(18, 18))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._menu = QMenu(self)
        self.setMenu(self._menu)
        self._targets: list[Any] = []
        self._current: tuple[str, str | None] | None = None

    # ----------------------------------------------------------------- model
    def set_targets(self, targets: list[Any], current: tuple[str, str | None] | None = None) -> None:
        self._targets = list(targets)
        keys = {info.key for info in self._targets}
        if current is not None and tuple(current) in keys:
            self._current = (current[0], current[1])
        elif current is not None:
            self._current = (current[0], current[1])      # keep showing what the jobs really use
        else:
            available = [info.key for info in self._targets if info.available]
            self._current = available[0] if available else None
        self._rebuild_menu()
        self._apply_current()

    def targets(self) -> list[Any]:
        return list(self._targets)

    def current(self) -> tuple[str, str | None] | None:
        return self._current

    def current_info(self) -> Any | None:
        return next((info for info in self._targets if info.key == self._current), None)

    def menu_actions(self) -> list:
        """Every target entry of the menu (tests)."""
        return [action for action in self._menu.actions() if action.data() is not None]

    def _apply_current(self) -> None:
        info = self.current_info()
        if self._current is None:
            self.setText(t("gui.group.choose_target"))
            self.setIcon(theme.icon("chevron-down", "muted", 16))
            self.setToolTip(t("gui.group.choose_target"))
            return
        target, op = self._current
        if info is not None:
            text = _short_text(info)
            tip = _entry_text(info)
        else:
            from offconv.gui.models.queue_model import target_label

            text = tip = target_label(target, op)
        self.setText(text)
        self.setIcon(theme.file_badge_icon(target, 18))
        self.setToolTip(f"{tip}\n{t('gui.group.choose_target')}")

    def _rebuild_menu(self) -> None:
        self._menu.clear()
        available = [info for info in self._targets if info.available]
        missing = [info for info in self._targets if not info.available]

        def category_of(info: Any) -> Category | None:
            fmt = F.FORMATS.get(info.target)
            return fmt.category if fmt is not None else None

        sections: list[tuple[str, list[Any]]] = []
        for category in CATEGORY_ORDER:
            members = [info for info in available if category_of(info) is category]
            if members:
                sections.append((t(category.label_key), members))
        rest = [info for info in available if category_of(info) is None]
        if rest:
            sections.append(("", rest))
        titled = len(sections) > 1
        for title, members in sections:
            if titled and title:
                self._menu.addSection(title)
            for info in members:
                self._add_entry(info)
        if missing:
            self._menu.addSection(t("gui.group.unavailable"))
            for info in missing:
                self._add_entry(info, needs=_needs_text(info))

    def _add_entry(self, info: Any, *, needs: str = "") -> None:
        text = _entry_text(info)
        if needs:
            text = f"{text}  ({needs})"
        action = self._menu.addAction(theme.file_badge_icon(info.target, 16), text)
        action.setData((info.target, info.op))
        action.setCheckable(True)
        action.setChecked(info.key == self._current)
        action.triggered.connect(lambda _checked=False, i=info: self._choose(i))

    def _choose(self, info: Any) -> None:
        if not info.available:
            self._rebuild_menu()                      # keep the working target checked
            self.unavailableClicked.emit(info.target)
            return
        if info.key == self._current:
            return
        self._current = info.key
        self._rebuild_menu()
        self._apply_current()
        self.targetChanged.emit(info.target, info.op)

    def choose(self, key: tuple[str, str | None]) -> bool:
        """Pick *key* as if from the menu (keyboard/tests); False when it is not offered."""
        info = next((i for i in self._targets if i.key == tuple(key)), None)
        if info is None:
            return False
        self._choose(info)
        return True

    def retranslate(self) -> None:
        self._rebuild_menu()
        self._apply_current()


def make_picker(parent: QWidget | None = None) -> QWidget:
    """The group header's picker: the :class:`TargetPill`."""
    return TargetPill(parent)


class GroupHeader(QFrame):
    """``[badge] Sunumlar (2)  →  [PDF ▾]  PowerPoint · yerel  ...  1/2 bitti``."""

    targetChanged = Signal(str, object)     # target id, op or None
    unavailableClicked = Signal(str)        # backend id (the shell opens the Backends dialog)
    routeClicked = Signal()                 # the red "needs Microsoft Word" badge was clicked

    def __init__(self, parent: QWidget | None = None, *,
                 picker_factory: Callable[[QWidget | None], QWidget] | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("groupHeader")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAutoFillBackground(False)
        self._category: Category | None = None
        self._count = 0
        self._route_text = ""
        self._fidelity: Fidelity | None = None
        self._missing: tuple[str, ...] = ()
        self._counts: dict[str, Any] = {}
        self._selected = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, CARD_GAP + 8, 14, 8)
        layout.setSpacing(10)

        self._icon = QLabel(self)
        self._icon.setObjectName("groupIcon")
        self._icon.setFixedSize(28, 28)
        self._title = QLabel(self)
        self._title.setObjectName("groupTitle")
        self._arrow = QLabel(self)
        self._arrow.setObjectName("groupArrow")
        theme.set_icon(self._arrow, "arrow-right", "faint", 16)
        factory = picker_factory or make_picker
        self.picker = factory(self)
        self.picker.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._route = ElidedChip(self)
        self._route.setObjectName("groupRoute")
        self._route.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._route.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        self._status_icon = QLabel(self)
        self._status_icon.setObjectName("groupStatusIcon")
        self._status_icon.setFixedSize(16, 16)
        self._status_icon.hide()
        self._bar = QProgressBar(self)
        self._bar.setObjectName("groupProgress")
        self._bar.setProperty("variant", "thin")
        self._bar.setTextVisible(False)
        self._bar.setRange(0, 100)
        self._bar.setFixedWidth(GROUP_BAR_WIDTH)
        self._bar.hide()
        self._status = QLabel(self)
        self._status.setObjectName("groupStatus")
        self._status.setProperty("role", "caption")

        layout.addWidget(self._icon)
        layout.addWidget(self._title)
        layout.addWidget(self._arrow)
        layout.addWidget(self.picker)
        layout.addWidget(self._route)
        layout.addStretch(1)
        layout.addWidget(self._status_icon)
        layout.addWidget(self._bar)
        layout.addWidget(self._status)

        signal = getattr(self.picker, "targetChanged", None)
        if signal is not None:
            signal.connect(self.targetChanged)
        unavailable = getattr(self.picker, "unavailableClicked", None)
        if unavailable is not None:
            unavailable.connect(self.unavailableClicked)
        theme.manager().changed.connect(self._on_theme_changed)

    # ------------------------------------------------------------------ data
    def set_group(self, category: Category, count: int) -> None:
        """Category badge and the ``Sunumlar (2)`` label."""
        self._category = category
        self._count = count
        self._apply_title()

    def set_targets(self, targets: list[Any], current: tuple[str, str | None] | None) -> None:
        setter = getattr(self.picker, "set_targets", None)
        if setter is not None:
            setter(targets, current)

    def current_target(self) -> tuple[str, str | None] | None:
        getter = getattr(self.picker, "current", None)
        return getter() if getter is not None else None

    def set_route(self, route_text: str, fidelity: Fidelity | None, missing: tuple[str, ...] = ()) -> None:
        """Backend chip: neutral when native, amber for a basic route, red when a backend is missing."""
        self._route_text = route_text
        self._fidelity = fidelity
        self._missing = tuple(missing)
        self._apply_route()

    def set_counts(self, counts: dict[str, Any]) -> None:
        """Per-group progress: ``{"total", "done", "failed", "running", "queued", "fraction", "size"}``.

        Nothing started: "2 dosya · 1,2 MB".  Running: a thin bar and "1/3 bitti".  Finished:
        a green check and "Tümü bitti", or the number of failures in red.
        """
        self._counts = dict(counts)
        self._apply_counts()

    def counts(self) -> dict[str, Any]:
        return dict(self._counts)

    def status_text(self) -> str:
        return self._status.text()

    def set_selected(self, selected: bool) -> None:
        if bool(selected) != self._selected:
            self._selected = bool(selected)
            self.update()

    def is_selected(self) -> bool:
        return self._selected

    # --------------------------------------------------------------- painting
    def _apply_title(self) -> None:
        if self._category is None:
            self._title.setText("")
            self._icon.clear()
            return
        self._title.setText(t("gui.group.label", label=t(self._category.label_key), count=self._count))
        self._icon.setPixmap(theme.file_badge(self._category, 28))

    def _apply_route(self) -> None:
        if self._missing:
            backends = ", ".join(self._missing)
            self._route.setText(t("gui.group.needs", backend=backends))
            self._route.setObjectName("badgeDanger")
            self._route.setToolTip(t("gui.group.needs_tip", backend=backends))
        else:
            text = self._route_text
            if self._fidelity is not None:
                text = f"{text} · {t(self._fidelity.label_key)}" if text else t(self._fidelity.label_key)
            self._route.setText(text)
            self._route.setObjectName("badgeWarning" if self._fidelity is Fidelity.BASIC else "chip")
            self._route.setToolTip(text)
        self._route.setVisible(bool(self._route.text()))
        theme.restyle(self._route)

    def _apply_counts(self) -> None:
        from offconv.gui.models.queue_model import human_size

        counts = self._counts
        total = int(counts.get("total") or 0)
        done = int(counts.get("done") or 0)
        failed = int(counts.get("failed") or 0)
        running = int(counts.get("running") or 0)
        queued = int(counts.get("queued") or 0)
        finished_other = int(counts.get("cancelled") or 0) + int(counts.get("skipped") or 0)
        settled = done + failed + finished_other
        role, icon, bar_variant = "caption", None, "thin"
        if not total:
            text = ""
        elif not (settled or running):
            text = t("gui.group.ready", count=total, size=human_size(int(counts.get("size") or 0)))
        elif running or queued:
            text = t("gui.group.progress", done=settled, total=total)
            if failed:
                text = f"{text} · {t('gui.group.failed', failed=failed)}"
        elif failed:
            text, role, icon, bar_variant = (t("gui.group.failed", failed=failed), "error",
                                             ("alert-triangle", "danger"), "thin-danger")
        else:
            text, role, icon, bar_variant = (t("gui.group.all_done"), "success",
                                             ("check-circle", "success"), "thin-success")
        self._status.setText(text)
        theme.set_property(self._status, "role", role)
        show_bar = bool(total) and bool(settled or running) and (running or queued) > 0
        self._bar.setVisible(show_bar)
        if show_bar:
            self._bar.setValue(round(float(counts.get("fraction") or 0.0) * 100))
            theme.set_property(self._bar, "variant", bar_variant)
        if icon is None:
            self._status_icon.hide()
        else:
            theme.set_icon(self._status_icon, icon[0], icon[1], 16)
            self._status_icon.show()

    def band_rect(self) -> QRectF:
        """Where the card header is painted (below the gap that separates two cards)."""
        return QRectF(self.rect()).adjusted(0.5, CARD_GAP + 0.5, -0.5, 0)

    def paintEvent(self, _event: Any) -> None:
        manager = theme.manager()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = self.band_rect()
            radius = 8.0
            path = QPainterPath()
            path.moveTo(rect.left(), rect.bottom() + 1)
            path.lineTo(rect.left(), rect.top() + radius)
            path.quadTo(rect.left(), rect.top(), rect.left() + radius, rect.top())
            path.lineTo(rect.right() - radius, rect.top())
            path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + radius)
            path.lineTo(rect.right(), rect.bottom() + 1)
            tint = theme.category_color(self._category) if self._category else manager.color("accent")
            base = manager.color("surface2")
            fill = theme.mix(base, manager.color("accent"), 0.10) if self._selected else theme.mix(base, tint, 0.05)
            painter.fillPath(path, fill)
            painter.setPen(QPen(manager.color("accent" if self._selected else "border"), 1.0))
            painter.drawPath(path)
            painter.setPen(QPen(manager.color("border"), 1.0))
            painter.drawLine(rect.bottomLeft().toPoint(), rect.bottomRight().toPoint())
        finally:
            painter.end()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width(), max(hint.height(), CARD_GAP + BAND_HEIGHT))

    def _on_theme_changed(self) -> None:
        self._apply_title()
        retint = getattr(self.picker, "retranslate", None)
        if isinstance(self.picker, TargetPill) and retint is not None:
            retint()
        self.update()

    def mouseDoubleClickEvent(self, event: Any) -> None:
        if self._missing and self._route.geometry().contains(event.position().toPoint()):
            self.routeClicked.emit()
            return
        super().mouseDoubleClickEvent(event)

    def retranslate(self) -> None:
        self._apply_title()
        self._apply_route()
        self._apply_counts()
        retranslate = getattr(self.picker, "retranslate", None)
        if retranslate is not None:
            retranslate()
