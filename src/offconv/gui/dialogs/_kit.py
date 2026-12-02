"""Dialog-level building blocks on top of :mod:`offconv.gui.widgets.ui_kit` (UI_REFRESH 5.3).

Everything the dialogs of this package share and nothing else needs: option rows with help text,
page headers, callouts, copyable paths, the big language choice, a footer row and relative times.
Styling lives in the ``ui-dialogs`` block of ``resources/styles/app.qss``.
"""
from __future__ import annotations

import datetime as _dt
import time
from typing import Any, ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractButton,
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv import i18n
from offconv.core.converter import Fidelity
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import IconButton, label, set_variant, space
from offconv.i18n import t

#: Outer margins of every dialog (left, top, right, bottom) and the gap between its blocks.
DIALOG_MARGINS: tuple[int, int, int, int] = (space(5), space(5), space(5), space(4))
DIALOG_SPACING = space(3)

#: Fidelity -> pill tone (Yerel green, İyi accent, Temel amber).
FIDELITY_TONES: dict[Fidelity, str] = {Fidelity.NATIVE: "success", Fidelity.GOOD: "accent",
                                       Fidelity.BASIC: "warning"}

#: Job state value -> pill state of ui_kit.
STATE_PILLS: dict[str, str] = {"done": "done", "failed": "error", "cancelled": "cancelled",
                               "skipped": "cancelled", "running": "running", "queued": "queued"}

#: Native names of the interface languages (never translated).
LANGUAGE_NAMES: dict[str, str] = {"tr": "Türkçe", "en": "English"}


def capitalize(text: str) -> str:
    """Upper-case the first letter, Turkish-aware (``iyi`` -> ``İyi`` in Turkish)."""
    if not text:
        return text
    first = text[0]
    if first == "i" and i18n.get_language() == "tr":
        return "İ" + text[1:]
    return first.upper() + text[1:]


def setup_layout(layout: QBoxLayout, margins: tuple[int, int, int, int] = DIALOG_MARGINS,
                 spacing: int = DIALOG_SPACING) -> QBoxLayout:
    """Apply the standard dialog margins/spacing to *layout*."""
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def fitted_height(widget: QWidget, width: int) -> int:
    """The height *widget*'s layout needs at *width* (word-wrapped labels included)."""
    layout = widget.layout()
    if layout is not None and layout.hasHeightForWidth():
        return max(layout.heightForWidth(width), widget.minimumHeight())
    return widget.sizeHint().height()


def scroll_page(parent: QWidget | None = None) -> tuple[QScrollArea, QVBoxLayout]:
    """A frameless, vertically scrolling page; returns ``(area, content layout)``."""
    area = QScrollArea(parent)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    body = QWidget(area)
    body.setObjectName("dialogPageBody")
    area.setWidget(body)
    column = QVBoxLayout(body)
    column.setContentsMargins(0, 0, space(2), 0)
    column.setSpacing(space(3))
    return area, column


def clear_layout(layout: QLayout) -> None:
    """Remove and delete every item of *layout* (widgets and nested layouts)."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


# --------------------------------------------------------------------------- #
# Text blocks
# --------------------------------------------------------------------------- #

class PageHeader(QWidget):
    """Page title (role ``display``-like, 16 pt) and a short description under it."""

    def __init__(self, title: str = "", description: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pageHeader")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, space(1))
        column.setSpacing(space(1))
        self.title_label = label(title, "title", self)
        self.title_label.setObjectName("pageTitle")
        self.description_label = label(description, "muted", self, wrap=True)
        column.addWidget(self.title_label)
        column.addWidget(self.description_label)

    def set_texts(self, title: str, description: str) -> None:
        self.title_label.setText(title)
        self.description_label.setText(description)
        self.description_label.setVisible(bool(description))


class OptionRow(QWidget):
    """One setting: a title and a muted help line on the left, the control on the right.

    ``wide=True`` puts the control under the text instead (paths, long combos, panels).
    """

    def __init__(self, control: QWidget | QLayout | None = None, parent: QWidget | None = None, *,
                 title: str = "", help_text: str = "", wide: bool = False, icon: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("optionRow")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, space(1), 0, space(1))
        outer.setSpacing(space(3))
        self.icon_label: QLabel | None = None
        if icon:
            self.icon_label = QLabel(self)
            self.icon_label.setObjectName("optionIcon")
            self.icon_label.setFixedSize(space(8), space(8))
            self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            theme.set_icon(self.icon_label, icon, "accent", 18)
            outer.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(space(0.5))
        self.title_label = label(title, None, self, wrap=True)
        self.title_label.setObjectName("optionTitle")
        self.help_label = label(help_text, "caption", self, wrap=True)
        self.help_label.setVisible(bool(help_text))
        text.addWidget(self.title_label)
        text.addWidget(self.help_label)
        self.control_layout = QHBoxLayout()
        self.control_layout.setContentsMargins(0, 0, 0, 0)
        self.control_layout.setSpacing(space(2))
        if wide:
            text.addSpacing(space(1))
            text.addLayout(self.control_layout)
            outer.addLayout(text, 1)
        else:
            outer.addLayout(text, 1)
            outer.addLayout(self.control_layout, 0)
        if isinstance(control, QLayout):
            self.control_layout.addLayout(control)
        elif control is not None:
            self.control_layout.addWidget(control, 1 if wide else 0, Qt.AlignmentFlag.AlignVCenter)
            if control.accessibleName() == "" and title:
                control.setAccessibleName(title)

    def add_control(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.control_layout.addWidget(widget, stretch)
        return widget

    def set_texts(self, title: str, help_text: str = "") -> None:
        self.title_label.setText(title)
        self.help_label.setText(help_text)
        self.help_label.setVisible(bool(help_text))
        for index in range(self.control_layout.count()):
            widget = self.control_layout.itemAt(index).widget()
            if widget is not None and not (isinstance(widget, QAbstractButton) and widget.text()):
                widget.setAccessibleName(title)


class Callout(QFrame):
    """A soft, tinted note: ``Callout("info", text)``; tones ``info`` ``warning`` ``danger`` ``success``."""

    ICONS: ClassVar[dict[str, str]] = {"info": "info", "warning": "alert-triangle", "danger": "x-circle",
                                       "success": "check-circle"}
    TOKENS: ClassVar[dict[str, str]] = {"info": "accent", "warning": "warning", "danger": "danger",
                                        "success": "success"}

    def __init__(self, tone: str = "info", text: str = "", parent: QWidget | None = None, *,
                 selectable: bool = False) -> None:
        super().__init__(parent)
        self.setProperty("role", "callout")
        self.setProperty("tone", tone)
        row = QHBoxLayout(self)
        row.setContentsMargins(space(3), space(2.5), space(3), space(2.5))
        row.setSpacing(space(2.5))
        self.icon_label = QLabel(self)
        self.icon_label.setFixedWidth(18)
        row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)
        self.text_label = QLabel(text, self)
        self.text_label.setWordWrap(True)
        self.text_label.setObjectName("calloutText")
        if selectable:
            self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.text_label, 1)
        self.set_tone(tone)

    def set_tone(self, tone: str) -> None:
        theme.set_property(self, "tone", tone)
        theme.set_icon(self.icon_label, self.ICONS.get(tone, "info"), self.TOKENS.get(tone, "accent"), 16)

    def setText(self, text: str) -> None:
        self.text_label.setText(text)

    def text(self) -> str:
        return self.text_label.text()


def breakable_path(path: str) -> str:
    """*path* with zero-width spaces after separators so a QLabel can wrap it instead of clipping."""
    return path.replace("\\", "\\\u200b").replace("/", "/\u200b")


class PathField(QWidget):
    """A muted, selectable path that wraps at separators, with a copy button on the right."""

    copied = Signal(str)

    def __init__(self, path: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pathField")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(space(1))
        self.path_label = label("", "muted", self, wrap=True)
        self.path_label.setObjectName("pathText")
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.path_label, 1)
        self.copy_button = IconButton("copy", t("forms.copy"), self, size=14)
        self.copy_button.clicked.connect(self.copy)
        row.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignTop)
        self._path = ""
        self.set_path(path)

    def path(self) -> str:
        return self._path

    def set_path(self, path: str) -> None:
        self._path = str(path or "")
        self.path_label.setText(breakable_path(self._path) if self._path else "—")
        self.path_label.setToolTip(self._path)
        self.copy_button.setVisible(bool(self._path))

    def copy(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None and self._path:
            clipboard.setText(self._path)
        self.copied.emit(self._path)

    def retranslate(self) -> None:
        self.copy_button.setToolTip(t("forms.copy"))
        self.copy_button.setAccessibleName(t("forms.copy"))


# --------------------------------------------------------------------------- #
# Choices
# --------------------------------------------------------------------------- #

class ChoiceButtons(QWidget):
    """Big, mutually exclusive buttons with a QComboBox-like API (``findData``, ``currentData`` ...).

    Used for the first-run language choice, where a combo would hide the two options.
    """

    currentIndexChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(space(3))
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idToggled.connect(self._toggled)
        self._buttons: list[QToolButton] = []
        self._data: list[Any] = []

    def addItem(self, text: str, userData: Any = None, caption: str = "") -> QToolButton:
        button = QToolButton(self)
        button.setObjectName("choiceButton")
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setText(text if not caption else f"{text}\n{caption}")
        self._group.addButton(button, len(self._buttons))
        self._buttons.append(button)
        self._data.append(userData)
        self._row.addWidget(button)
        if len(self._buttons) == 1:
            button.setChecked(True)
        return button

    def _toggled(self, index: int, checked: bool) -> None:
        if checked:
            self.currentIndexChanged.emit(index)

    def buttons(self) -> list[QToolButton]:
        return list(self._buttons)

    def count(self) -> int:
        return len(self._buttons)

    def itemData(self, index: int) -> Any:
        return self._data[index] if 0 <= index < len(self._data) else None

    def findData(self, data: Any) -> int:
        try:
            return self._data.index(data)
        except ValueError:
            return -1

    def currentIndex(self) -> int:
        return self._group.checkedId()

    def setCurrentIndex(self, index: int) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setChecked(True)

    def currentData(self) -> Any:
        return self.itemData(self.currentIndex())

    def setItemText(self, index: int, text: str) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setText(text)


def footer_row(*, left: list[QWidget] | None = None, right: list[QWidget] | None = None) -> QHBoxLayout:
    """A button row: *left* widgets, a stretch, then *right* widgets (the primary action last)."""
    row = QHBoxLayout()
    row.setContentsMargins(0, space(1), 0, 0)
    row.setSpacing(space(2))
    for widget in left or []:
        row.addWidget(widget)
    row.addStretch(1)
    for widget in right or []:
        row.addWidget(widget)
    return row


def button(text: str = "", variant: str | None = None, parent: QWidget | None = None, *,
           icon: str = "", token: str | None = None) -> QPushButton:
    """A QPushButton with a variant and an optional themed icon."""
    widget = QPushButton(text, parent)
    if variant:
        set_variant(widget, variant)
    if icon:
        default = "accent_text" if variant == "primary" else "danger" if variant == "danger" else "muted"
        theme.set_icon(widget, icon, token or default, 16)
    return widget


# --------------------------------------------------------------------------- #
# Time
# --------------------------------------------------------------------------- #

def relative_time(timestamp: float | None, now: float | None = None) -> str:
    """``az önce`` / ``5 dk önce`` / ``3 sa önce`` / ``dün 14:05`` / ``12.11.2026``."""
    if not timestamp:
        return "-"
    now = time.time() if now is None else now
    delta = max(0.0, now - float(timestamp))
    when = _dt.datetime.fromtimestamp(float(timestamp), tz=_dt.UTC).astimezone()
    today = _dt.datetime.fromtimestamp(now, tz=_dt.UTC).astimezone().date()
    if delta < 60:
        return t("forms.time.just_now")
    if delta < 3600:
        return t("forms.time.minutes_ago", n=int(delta // 60))
    if when.date() == today:
        return t("forms.time.hours_ago", n=int(delta // 3600))
    if when.date() == today - _dt.timedelta(days=1):
        return t("forms.time.yesterday", time=when.strftime("%H:%M"))
    return when.strftime(t("forms.time.date_format"))


def absolute_time(timestamp: float | None) -> str:
    if not timestamp:
        return "-"
    return _dt.datetime.fromtimestamp(float(timestamp), tz=_dt.UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S")


__all__ = [
    "DIALOG_MARGINS", "DIALOG_SPACING", "FIDELITY_TONES", "LANGUAGE_NAMES", "STATE_PILLS", "Callout",
    "ChoiceButtons", "OptionRow", "PageHeader", "PathField", "absolute_time", "breakable_path", "button", "capitalize",
    "clear_layout", "fitted_height", "footer_row", "relative_time", "scroll_page", "setup_layout",
]
