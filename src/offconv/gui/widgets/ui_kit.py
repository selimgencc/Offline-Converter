"""Small themed building blocks for the v2.1 screens (UI_REFRESH section 7).

Everything here is styled by ``resources/styles/app.qss`` through dynamic properties, or painted
from the active theme tokens, so it follows light/dark switches without extra code.  Keep these
widgets small and free of application logic; screens compose them.

Spacing follows a 4 px grid: use :data:`SPACE` multiples (``space(2)`` = 8 px, ``space(4)`` = 16 px).
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QTableView,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from offconv.core.formats import Category
from offconv.gui import theme

#: The spacing unit (px).  Margins and gaps are multiples of it.
SPACE = 4
#: Corner radius of controls / cards (px), mirrored in app.qss.
RADIUS_CONTROL = 6
RADIUS_CARD = 8
#: Row height of tables and list-like tree views (px).
ROW_HEIGHT = 36

#: Job states -> pill values (``QLabel[pill=...]`` in app.qss).
PILL_STATES: tuple[str, ...] = ("queued", "running", "done", "error", "cancelled")
PILL_TONES: tuple[str, ...] = ("neutral", "accent", "success", "warning", "danger")

VARIANTS: tuple[str, ...] = ("primary", "secondary", "ghost", "danger")
LABEL_ROLES: tuple[str, ...] = ("display", "title", "subtitle", "section", "caption", "muted", "faint",
                                "error", "success", "warning")


def space(n: float = 1) -> int:
    """*n* spacing units in pixels."""
    return round(SPACE * n)


def set_variant(button: QWidget, variant: str | None, scale: str | None = None) -> None:
    """Style a QPushButton/QToolButton as ``primary``/``secondary``/``ghost``/``danger``.

    *scale* is ``"large"`` (the main call to action) or ``"small"``; it is stored in the ``scale``
    property because ``size`` is a built-in QWidget property.
    """
    theme.set_property(button, "variant", variant)
    if scale is not None:
        theme.set_property(button, "scale", scale)


def set_role(label: QWidget, role: str | None) -> None:
    """Give a QLabel a typographic role (``title``, ``caption``, ``muted`` ...)."""
    theme.set_property(label, "role", role)


def label(text: str = "", role: str | None = None, parent: QWidget | None = None, *,
          wrap: bool = False) -> QLabel:
    """A QLabel with a :data:`LABEL_ROLES` role."""
    widget = QLabel(text, parent)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def style_table(view: QAbstractItemView, row_height: int = ROW_HEIGHT) -> None:
    """Calm table/tree look: no grid, row selection, fixed comfortable rows, left-aligned header."""
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setAlternatingRowColors(False)
    view.setMouseTracking(True)              # hover highlight
    if isinstance(view, QTableView):
        view.setShowGrid(False)
        view.setWordWrap(False)
        vertical = view.verticalHeader()
        vertical.setVisible(False)
        vertical.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vertical.setDefaultSectionSize(row_height)
        header = view.horizontalHeader()
    elif isinstance(view, QTreeView):
        view.setUniformRowHeights(True)
        header = view.header()
    else:
        return
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    header.setHighlightSections(False)
    header.setMinimumHeight(row_height - space(4))


# --------------------------------------------------------------------------- #
# Layout pieces
# --------------------------------------------------------------------------- #

class Divider(QFrame):
    """A 1 px horizontal rule in the border colour."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "divider")
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class SectionHeader(QWidget):
    """Title (13 pt semibold) + optional caption on the left, action widgets on the right."""

    def __init__(self, title: str = "", subtitle: str = "", parent: QWidget | None = None, *,
                 icon: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("sectionHeader")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(space(2))
        self.icon_label = QLabel(self)
        self.icon_label.setVisible(bool(icon))
        if icon:
            theme.set_icon(self.icon_label, icon, "muted", 18)
        row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(space(0.5))
        self.title_label = label(title, "title", self)
        self.subtitle_label = label(subtitle, "caption", self, wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        text.addWidget(self.title_label)
        text.addWidget(self.subtitle_label)
        row.addLayout(text, 1)
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(space(1))
        row.addLayout(self.actions_layout)

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))

    def add_action(self, widget: QWidget) -> QWidget:
        """Append a widget (usually an :class:`IconButton` or a small button) on the right."""
        self.actions_layout.addWidget(widget)
        return widget


class Card(QFrame):
    """A white rounded card; put content into :attr:`body` (a QVBoxLayout).

    ``Card(title, subtitle)`` adds a :class:`SectionHeader` (:attr:`header`) on top.
    ``set_interactive(True)`` adds a hover state; ``set_selected(True)`` an accent border.
    Content is top-aligned; call :meth:`expand_body` when the body holds a growing table/list.
    """

    def __init__(self, title: str = "", subtitle: str = "", parent: QWidget | None = None, *,
                 icon: str = "", padding: int | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        pad = space(4) if padding is None else padding
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(pad, pad - space(1) if pad else 0, pad, pad)
        self.outer.setSpacing(space(3))
        self.header: SectionHeader | None = None
        if title or subtitle:
            self.header = SectionHeader(title, subtitle, self, icon=icon)
            self.outer.addWidget(self.header)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(space(2))
        self.outer.addLayout(self.body)
        # Content sits at the top of a card that is taller than it needs; expand_body() undoes it.
        self.outer.addStretch(1)

    def expand_body(self) -> None:
        """Give the extra height to :attr:`body` (for a table or list that should grow)."""
        last = self.outer.itemAt(self.outer.count() - 1)
        if last is not None and last.spacerItem() is not None:
            self.outer.removeItem(last)
        self.outer.setStretchFactor(self.body, 1)

    def set_interactive(self, interactive: bool) -> None:
        theme.set_property(self, "interactive", bool(interactive))
        self.setCursor(Qt.CursorShape.PointingHandCursor if interactive else Qt.CursorShape.ArrowCursor)

    def set_selected(self, selected: bool) -> None:
        theme.set_property(self, "selected", bool(selected))

    def is_selected(self) -> bool:
        return bool(self.property("selected"))


class EmptyState(QWidget):
    """Centered icon + title + one line of help, for panes that have nothing to show."""

    def __init__(self, icon: str = "info", title: str = "", text: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("emptyState")
        column = QVBoxLayout(self)
        column.setContentsMargins(space(4), space(6), space(4), space(6))
        column.setSpacing(space(2))
        column.addStretch(1)
        self.icon_label = QLabel(self)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.set_icon(self.icon_label, icon, "faint", 32)
        self.title_label = label(title, "title", self)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setVisible(bool(title))
        self.text_label = label(text, "caption", self, wrap=True)
        self.text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for widget in (self.icon_label, self.title_label, self.text_label):
            column.addWidget(widget)
        column.addStretch(1)

    def set_texts(self, title: str, text: str) -> None:
        self.title_label.setText(title)
        self.title_label.setVisible(bool(title))
        self.text_label.setText(text)


# --------------------------------------------------------------------------- #
# Labels: pills, chips, badges
# --------------------------------------------------------------------------- #

class Pill(QLabel):
    """A rounded status label: ``Pill("Bitti", "done")``; values in :data:`PILL_STATES` / :data:`PILL_TONES`."""

    def __init__(self, text: str = "", state: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setProperty("pill", state or "neutral")

    def state(self) -> str:
        return str(self.property("pill") or "neutral")

    def set_state(self, state: str, text: str | None = None) -> None:
        if text is not None:
            self.setText(text)
        theme.set_property(self, "pill", state or "neutral")


class CategoryChip(QLabel):
    """A soft chip in a file type's colour (``CategoryChip("PDF", Category.PDF)``)."""

    def __init__(self, text: str = "", category: Category | str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setProperty("chip", "category")
        self.set_category(category)

    def set_category(self, value: Category | str | None) -> None:
        category = theme.category_of(value)
        theme.set_property(self, "category", category.value if category else "")


class FileBadge(QLabel):
    """:func:`theme.file_badge` in a label: ``FileBadge("docx", 24)`` or ``FileBadge(Category.IMAGE)``."""

    def __init__(self, value: Category | str = "", size: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value: Category | str = value
        self._size = size
        self.setFixedSize(size, size)
        self._render()

    def value(self) -> Category | str:
        return self._value

    def set_format(self, value: Category | str, size: int | None = None) -> None:
        self._value = value
        if size is not None:
            self._size = size
            self.setFixedSize(size, size)
        self._render()

    def _render(self) -> None:
        if self._value:
            self.setPixmap(theme.file_badge(self._value, self._size))
            self.setToolTip(theme.badge_text(self._value) if isinstance(self._value, str) else "")
        else:
            self.clear()


# --------------------------------------------------------------------------- #
# Buttons
# --------------------------------------------------------------------------- #

class IconButton(QToolButton):
    """A square ghost button with a themed line icon: ``IconButton("settings", tooltip)``."""

    def __init__(self, icon: str, tooltip: str = "", parent: QWidget | None = None, *,
                 token: str = "muted", size: int = 18) -> None:
        super().__init__(parent)
        self.setProperty("variant", "icon")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(size, size))
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self._token = token
        self._size = size
        self.set_icon_name(icon)

    def set_icon_name(self, icon: str) -> None:
        theme.set_icon(self, icon, self._token, self._size)

    def icon_name(self) -> str:
        spec = str(self.property(theme.ICON_PROPERTY) or "")
        return spec.split("|", 1)[0]


class SegmentedControl(QFrame):
    """2-4 mutually exclusive choices as one rounded control.

    ``add_segment(text, data)`` returns the button; :attr:`currentChanged` emits the new index.
    """

    currentChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "segmented")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(2, 2, 2, 2)
        self._row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idToggled.connect(self._on_toggled)
        self._buttons: list[QToolButton] = []

    def add_segment(self, text: str, data: Any = None, icon: str = "") -> QToolButton:
        button = QToolButton(self)
        button.setText(text)
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setProperty("segmentData", data)
        if icon:
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            theme.set_icon(button, icon, "muted", 16)
        self._group.addButton(button, len(self._buttons))
        self._buttons.append(button)
        self._row.addWidget(button)
        self._update_positions()
        if len(self._buttons) == 1:
            button.setChecked(True)
        return button

    def _update_positions(self) -> None:
        count = len(self._buttons)
        for index, button in enumerate(self._buttons):
            position = "only" if count == 1 else "first" if index == 0 else (
                "last" if index == count - 1 else "middle")
            theme.set_property(button, "segment", position)

    def _on_toggled(self, index: int, checked: bool) -> None:
        if checked:
            self.currentChanged.emit(index)

    def buttons(self) -> list[QToolButton]:
        return list(self._buttons)

    def count(self) -> int:
        return len(self._buttons)

    def current_index(self) -> int:
        return self._group.checkedId()

    def set_current_index(self, index: int) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setChecked(True)

    def current_data(self) -> Any:
        index = self.current_index()
        return self._buttons[index].property("segmentData") if index >= 0 else None

    def set_current_data(self, data: Any) -> bool:
        for button in self._buttons:
            if button.property("segmentData") == data:
                button.setChecked(True)
                return True
        return False

    def set_texts(self, texts: list[str]) -> None:
        """Retranslate: one text per segment, in order."""
        for button, text in zip(self._buttons, texts, strict=False):
            button.setText(text)


class ToggleSwitch(QAbstractButton):
    """An on/off switch (checkable); optional text is drawn to the right of the track."""

    TRACK_W = 36
    TRACK_H = 20

    def __init__(self, text: str = "", parent: QWidget | None = None, *, checked: bool = False) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._offset = 1.0 if checked else 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(120)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._set_offset)
        self.toggled.connect(self._animate)
        theme.manager().changed.connect(self.update)

    # the knob position, 0 = off .. 1 = on (a Qt property so it can be animated/inspected)
    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = float(value)
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _animate(self, checked: bool) -> None:
        self._animation.stop()
        if not self.isVisible():
            self._set_offset(1.0 if checked else 0.0)
            return
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def sizeHint(self) -> QSize:
        width = self.TRACK_W
        if self.text():
            width += space(2) + self.fontMetrics().horizontalAdvance(self.text())
        return QSize(width + 2, max(self.TRACK_H, self.fontMetrics().height()) + 4)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos: Any) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event: QPaintEvent) -> None:
        manager = theme.manager()
        enabled = self.isEnabled()
        on = manager.color("accent" if enabled else "border_strong")
        off = manager.color("border_strong" if enabled else "border")
        t = self._offset
        track_color = theme.mix(off, on, t)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            top = (self.height() - self.TRACK_H) / 2
            track = QRectF(1, top, self.TRACK_W, self.TRACK_H)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track_color)
            painter.drawRoundedRect(track, self.TRACK_H / 2, self.TRACK_H / 2)
            if self.hasFocus():
                painter.setPen(manager.color("accent"))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(track.adjusted(-1, -1, 1, 1), self.TRACK_H / 2 + 1, self.TRACK_H / 2 + 1)
                painter.setPen(Qt.PenStyle.NoPen)
            knob_d = self.TRACK_H - 6
            x = track.left() + 3 + t * (self.TRACK_W - 6 - knob_d)
            painter.setBrush(manager.color("accent_text") if t > 0.5 and enabled else QColor("#ffffff"))
            painter.drawEllipse(QRectF(x, track.top() + 3, knob_d, knob_d))
            if self.text():
                painter.setPen(manager.color("text" if enabled else "faint"))
                text_rect = self.rect().adjusted(self.TRACK_W + space(2) + 1, 0, 0, 0)
                painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                                 self.text())
        finally:
            painter.end()

    def knob_center(self) -> QPointF:
        """Where the knob is drawn (tests use it to check the animation end state)."""
        knob_d = self.TRACK_H - 6
        x = 1 + 3 + self._offset * (self.TRACK_W - 6 - knob_d) + knob_d / 2
        return QPointF(x, self.height() / 2)


__all__ = [
    "LABEL_ROLES", "PILL_STATES", "PILL_TONES", "RADIUS_CARD", "RADIUS_CONTROL", "ROW_HEIGHT", "SPACE",
    "VARIANTS", "Card", "CategoryChip", "Divider", "EmptyState", "FileBadge", "IconButton", "Pill",
    "SectionHeader", "SegmentedControl", "ToggleSwitch", "label", "set_role", "set_variant", "space",
    "style_table",
]


# --------------------------------------------------------------------------- #
# Wrapping layouts (phase 2, main window)
# --------------------------------------------------------------------------- #

class FlowLayout(QLayout):
    """Lays its items out left to right and wraps them onto new lines (chips, tags).

    ``FlowLayout(parent, spacing=8, center=True)`` centres every line instead of left-aligning it.
    ``heightForWidth`` is implemented, so a parent layout gives it the height its width needs.
    """

    def __init__(self, parent: QWidget | None = None, *, spacing: int = space(2),
                 center: bool = False) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._center = center
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        width = sum(item.sizeHint().width() for item in self._visible()) + self.spacing() * max(
            0, len(self._visible()) - 1)
        height = max((item.sizeHint().height() for item in self._visible()), default=0)
        margins = self.contentsMargins()
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._visible():
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _visible(self) -> list[QLayoutItem]:
        return [item for item in self._items
                if item.widget() is None or not item.widget().isHidden()]

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        gap = self.spacing()
        lines: list[list[tuple[QLayoutItem, QSize]]] = [[]]
        used = 0
        for item in self._visible():
            hint = item.sizeHint().boundedTo(QSize(max(1, area.width()), 1 << 20))
            needed = hint.width() if not lines[-1] else used + gap + hint.width()
            if lines[-1] and needed > area.width():
                lines.append([])
                needed = hint.width()
            lines[-1].append((item, hint))
            used = needed
        y = area.top()
        for line in lines:
            if not line:
                continue
            line_height = max(hint.height() for _item, hint in line)
            line_width = sum(hint.width() for _item, hint in line) + gap * (len(line) - 1)
            x = area.left() + (max(0, area.width() - line_width) // 2 if self._center else 0)
            for item, hint in line:
                if apply:
                    item.setGeometry(QRect(x, y + (line_height - hint.height()) // 2,
                                           hint.width(), hint.height()))
                x += hint.width() + gap
            y += line_height + gap
        return max(0, y - gap - area.top()) + margins.top() + margins.bottom()


__all__ += ["FlowLayout"]
