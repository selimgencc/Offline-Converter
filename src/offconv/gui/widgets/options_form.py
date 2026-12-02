"""Options form generated from an :class:`~offconv.core.options.OptionsSchema` (Section 6.3, UI_REFRESH 5.2).

Every option is one row: its label, the editor (on the label's line when it is compact) and the
option's help text in muted 9 pt underneath, which turns into the error message while the value is
invalid.  One editor per :class:`~offconv.core.options.OptionSpec` type:

===============  ==========================================================
``int``          spin box with its unit; a slider plus a value box when the range is small
``float``        the same with a ``QDoubleSpinBox``
``bool``         :class:`~offconv.gui.widgets.ui_kit.ToggleSwitch` on the label's line
``choice``       segmented buttons for 2-4 short choices, otherwise a ``QComboBox``
``multichoice``  checkable ``QListWidget``
``path``/``dir`` line edit plus a "Gözat…" button
``color``        colour button (swatch + ``QColorDialog``)
``pages``        validated line edit (``invalid`` property + error text while wrong)
``size``         two spin boxes
``encoding``     editable combo of the usual codecs
``str``          line edit
===============  ==========================================================

``basic`` options are always visible, ``advanced`` ones live under a collapsible
"Daha fazla seçenek" toggle, and ``visible_if`` is re-evaluated on every edit.  A schema without
options shows an :class:`~offconv.gui.widgets.ui_kit.EmptyState` instead of a blank area.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv.core import options as core_options
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import (
    Divider,
    EmptyState,
    SectionHeader,
    SegmentedControl,
    ToggleSwitch,
    label,
    set_role,
    set_variant,
    space,
)
from offconv.i18n import t

log = logging.getLogger("offconv.gui.options_form")

RADIO_LIMIT = 4                 # at most this many choices become segmented buttons
# ... and only while they fit the narrowest pane: characters of all texts plus 4 per segment.
# Counted in characters, not pixels, so the choice does not depend on the fonts installed.
SEGMENT_BUDGET = 40
SLIDER_STEPS = 1000             # resolution of the float slider; also the widest range given a slider

# Offered by the encoding combo; the field stays editable so any codec name can be typed.
COMMON_ENCODINGS: tuple[str, ...] = (
    "auto", "utf-8", "utf-8-sig", "utf-16", "cp1254", "cp1252", "iso-8859-9", "iso-8859-1", "cp437", "ascii",
)


def _translated(key: str) -> str:
    """``t(key)``, or ``""`` when the key has no text (a missing help string)."""
    if not key:
        return ""
    text = t(key)
    return "" if text == key else text


def _mark_invalid(widget: QWidget, invalid: bool) -> None:
    theme.set_property(widget, "invalid", bool(invalid))


# --------------------------------------------------------------------------- #
# Fields
# --------------------------------------------------------------------------- #

class _Field:
    """One option row: label, editor, help line, and the editor's value access."""

    inline = False              # True: the editor sits on the label's line (compact editors)
    unit_in_editor = False      # True: the editor shows the unit itself (spin box suffix)

    def __init__(self, spec: OptionSpec, on_change: Callable[[], None]) -> None:
        self.spec = spec
        self._on_change = on_change
        self._muted = False
        self.valid = True
        self.error = ""
        self.label = QLabel()
        self.label.setObjectName("optionLabel")
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.help_label = label("", "caption", wrap=True)
        self.help_label.setObjectName("optionHelp")
        self.editor: QWidget = self.build()
        self.row = self._make_row()

    # ------------------------------------------------------------- building
    def build(self) -> QWidget:                     # pragma: no cover - overridden
        raise NotImplementedError

    def _make_row(self) -> QWidget:
        row = QWidget()
        row.setObjectName("optionRow")
        column = QVBoxLayout(row)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(space(1.5))
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(space(3))
        top.addWidget(self.label, 1)
        if self.inline:
            top.addWidget(self.editor, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(top)
        if not self.inline:
            column.addWidget(self.editor)
        column.addWidget(self.help_label)
        self.label.setBuddy(self.editor)
        return row

    def notify(self) -> None:
        """Tell the form that the user changed this field (silent while values are loaded)."""
        if not self._muted:
            self._on_change()

    def load(self, value: Any) -> None:
        """Write *value* into the editor without emitting ``valuesChanged``."""
        self._muted = True
        try:
            self.set_value(value)
        finally:
            self._muted = False

    # ---------------------------------------------------------------- values
    def value(self) -> Any:                         # pragma: no cover - overridden
        raise NotImplementedError

    def set_value(self, value: Any) -> None:        # pragma: no cover - overridden
        raise NotImplementedError

    # ----------------------------------------------------------- appearance
    def help_text(self) -> str:
        return _translated(self.spec.help)

    def set_error(self, message: str) -> None:
        """Show *message* in place of the help text (``""`` restores the help text)."""
        self.error = message
        self._refresh_help()

    def _refresh_help(self) -> None:
        text = self.error or self.help_text()
        self.help_label.setText(text)
        self.help_label.setVisible(bool(text))
        set_role(self.help_label, "error" if self.error else "caption")

    def retranslate(self) -> None:
        text = t(self.spec.label)
        if self.spec.unit and not self.unit_in_editor and f"({self.spec.unit})" not in text:
            text = f"{text} ({self.spec.unit})"
        self.label.setText(text)
        tip = self.help_text()
        self.editor.setToolTip(self.error or tip)
        self.label.setToolTip(tip)
        self._refresh_help()


class _SpinField(_Field):
    """Shared int/float behaviour: a spin box, plus a slider when the range is small enough."""

    unit_in_editor = True

    def __init__(self, spec: OptionSpec, on_change: Callable[[], None]) -> None:
        self.inline = not self._wants_slider(spec)
        super().__init__(spec, on_change)

    @staticmethod
    def _wants_slider(spec: OptionSpec) -> bool:                  # pragma: no cover - overridden
        raise NotImplementedError

    def build(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(space(3))
        self.spin = self._make_spin()
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider: QSlider | None = None
        if self._wants_slider(self.spec):
            self.slider = QSlider(Qt.Orientation.Horizontal)
            self.slider.setRange(0, self._slider_max())
            self.slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.slider.valueChanged.connect(self._slider_moved)
            row.addWidget(self.slider, 1)
            # Next to a slider the spin box is the value label: no arrows, just the number + unit.
            self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        row.addWidget(self.spin)
        self.spin.setFixedWidth(self._spin_width())
        self.spin.valueChanged.connect(self._spin_moved)
        return box

    def _spin_width(self) -> int:
        metrics = self.spin.fontMetrics()
        texts = [self.spin.textFromValue(self.spin.minimum()), self.spin.textFromValue(self.spin.maximum())]
        widest = max(metrics.horizontalAdvance(text + self.spin.suffix()) for text in texts)
        extra = space(8) if self.slider is not None else space(12)
        return max(space(16), min(widest + extra, space(40)))

    def _make_spin(self) -> QSpinBox | QDoubleSpinBox:   # pragma: no cover - overridden
        raise NotImplementedError

    def _slider_max(self) -> int:                        # pragma: no cover - overridden
        raise NotImplementedError

    def _to_slider(self, value: float) -> int:           # pragma: no cover - overridden
        raise NotImplementedError

    def _from_slider(self, position: int) -> float:      # pragma: no cover - overridden
        raise NotImplementedError

    def _spin_moved(self, _value: Any) -> None:
        if self.slider is not None:
            with _blocked(self.slider):
                self.slider.setValue(self._to_slider(self.spin.value()))
        self.notify()

    def _slider_moved(self, position: int) -> None:
        with _blocked(self.spin):
            self.spin.setValue(self._from_slider(position))
        self.notify()

    def value(self) -> Any:
        return self.spin.value()

    def set_value(self, value: Any) -> None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = float(self.spec.default or 0)
        with _blocked(self.spin):
            self.spin.setValue(number)
        if self.slider is not None:
            with _blocked(self.slider):
                self.slider.setValue(self._to_slider(self.spin.value()))


class _IntField(_SpinField):
    @staticmethod
    def _wants_slider(spec: OptionSpec) -> bool:
        return (spec.min is not None and spec.max is not None and spec.max > spec.min
                and spec.max - spec.min <= SLIDER_STEPS)

    def _make_spin(self) -> QSpinBox:
        spec = self.spec
        spin = QSpinBox()
        spin.setRange(int(spec.min) if spec.min is not None else -1_000_000_000,
                      int(spec.max) if spec.max is not None else 1_000_000_000)
        spin.setSingleStep(max(1, int(spec.step or 1)))
        if spec.unit:
            spin.setSuffix(("" if spec.unit == "%" else " ") + spec.unit)
        return spin

    def _slider_max(self) -> int:
        return int(self.spec.max) - int(self.spec.min)

    def _to_slider(self, value: float) -> int:
        return int(value) - int(self.spec.min)

    def _from_slider(self, position: int) -> float:
        return position + int(self.spec.min)

    def value(self) -> int:
        return int(self.spin.value())

    def set_value(self, value: Any) -> None:
        if isinstance(value, bool):
            value = int(value)
        super().set_value(value)


class _FloatField(_SpinField):
    @staticmethod
    def _wants_slider(spec: OptionSpec) -> bool:
        if spec.min is None or spec.max is None or spec.max <= spec.min:
            return False
        return (spec.max - spec.min) / float(spec.step or 0.1) <= SLIDER_STEPS

    def _make_spin(self) -> QDoubleSpinBox:
        spec = self.spec
        spin = QDoubleSpinBox()
        spin.setRange(float(spec.min) if spec.min is not None else -1e9,
                      float(spec.max) if spec.max is not None else 1e9)
        step = float(spec.step or 0.1)
        spin.setSingleStep(step)
        spin.setDecimals(3 if step < 0.01 else 2 if step < 1 else 1)
        if spec.unit:
            spin.setSuffix(("" if spec.unit == "%" else " ") + spec.unit)
        return spin

    def _slider_max(self) -> int:
        return SLIDER_STEPS

    def _to_slider(self, value: float) -> int:
        low, high = float(self.spec.min), float(self.spec.max)
        return round((float(value) - low) / (high - low) * SLIDER_STEPS)

    def _from_slider(self, position: int) -> float:
        low, high = float(self.spec.min), float(self.spec.max)
        return low + (high - low) * position / SLIDER_STEPS

    def value(self) -> float:
        return float(self.spin.value())


class _BoolField(_Field):
    """An on/off switch at the end of the label's line."""

    inline = True

    def build(self) -> QWidget:
        self.check = ToggleSwitch()
        self.check.toggled.connect(lambda _checked: self.notify())
        return self.check

    def retranslate(self) -> None:
        super().retranslate()
        self.check.setAccessibleName(self.label.text())

    def value(self) -> bool:
        return bool(self.check.isChecked())

    def set_value(self, value: Any) -> None:
        with _blocked(self.check):
            self.check.setChecked(bool(value))
        self.check.setProperty("offset", 1.0 if self.check.isChecked() else 0.0)


class _ChoiceField(_Field):
    """Segmented buttons for at most :data:`RADIO_LIMIT` short choices, otherwise a combo box."""

    def build(self) -> QWidget:
        self.radios: list[QToolButton] = []
        if self._wants_segments():
            self.segments = SegmentedControl()
            self.segments.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            for value, label_key in self.spec.choices:
                button = self.segments.add_segment(t(label_key), value)
                button.setProperty("option_value", value)
                self.radios.append(button)
            self.segments.currentChanged.connect(lambda _index: self.notify())
            return self.segments
        self.combo = QComboBox()
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(8)
        for value, _label in self.spec.choices:
            self.combo.addItem("", userData=value)
        self.combo.currentIndexChanged.connect(lambda _index: self.notify())
        return self.combo

    def _wants_segments(self) -> bool:
        choices = self.spec.choices
        if not 2 <= len(choices) <= RADIO_LIMIT:
            return False
        return sum(len(t(key)) + 4 for _value, key in choices) <= SEGMENT_BUDGET

    def retranslate(self) -> None:
        super().retranslate()
        texts = [t(label_key) for _value, label_key in self.spec.choices]
        if self.radios:
            self.segments.set_texts(texts)
        else:
            for index, text in enumerate(texts):
                self.combo.setItemText(index, text)

    def value(self) -> Any:
        if self.radios:
            for radio in self.radios:
                if radio.isChecked():
                    return radio.property("option_value")
            return self.spec.default
        return self.combo.currentData()

    def set_value(self, value: Any) -> None:
        try:
            value = core_options.coerce(self.spec, value)
        except (TypeError, ValueError):
            value = self.spec.default
        if self.radios:
            with _blocked(self.segments):
                for radio in self.radios:
                    if radio.property("option_value") == value:
                        radio.setChecked(True)
                        return
                self.radios[0].setChecked(True)
            return
        index = self.combo.findData(value)
        with _blocked(self.combo):
            self.combo.setCurrentIndex(max(index, 0))


class _MultiChoiceField(_Field):
    def build(self) -> QWidget:
        self.list = QListWidget()
        self.list.setObjectName("optionChecklist")
        self.list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        for value, _label in self.spec.choices:
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(item)
        rows = min(6, max(2, self.list.count()))
        self.list.setFixedHeight(rows * (self.list.fontMetrics().height() + space(3)) + space(2))
        self.list.itemChanged.connect(lambda _item: self.notify())
        return self.list

    def retranslate(self) -> None:
        super().retranslate()
        with _blocked(self.list):           # setText would look like a user edit otherwise
            for index, (_value, label_key) in enumerate(self.spec.choices):
                self.list.item(index).setText(t(label_key))

    def value(self) -> list[Any]:
        picked: list[Any] = []
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.checkState() is Qt.CheckState.Checked:
                picked.append(item.data(Qt.ItemDataRole.UserRole))
        return picked

    def set_value(self, value: Any) -> None:
        try:
            wanted = set(core_options.coerce(self.spec, value))
        except (TypeError, ValueError):
            wanted = set(self.spec.default or ())
        with _blocked(self.list):
            for index in range(self.list.count()):
                item = self.list.item(index)
                checked = item.data(Qt.ItemDataRole.UserRole) in wanted
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)


class _PathField(_Field):
    """Line edit plus a "Gözat…" button; ``dir`` opens a folder chooser."""

    def build(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(space(2))
        self.edit = QLineEdit()
        self.button = QPushButton()
        self.button.setObjectName("browseButton")
        set_variant(self.button, "secondary")
        theme.set_icon(self.button, "open-folder" if self.spec.type == "dir" else "file", "muted", 16)
        self.button.clicked.connect(self._browse)
        row.addWidget(self.edit, 1)
        row.addWidget(self.button)
        self.edit.textChanged.connect(lambda _text: self.notify())
        return box

    def _browse(self) -> None:
        if self.spec.type == "dir":
            chosen = QFileDialog.getExistingDirectory(self.editor, t("forms.choose_folder"), self.edit.text())
        else:
            chosen, _filter = QFileDialog.getOpenFileName(self.editor, t("forms.choose_file"), self.edit.text())
        if chosen:
            self.edit.setText(chosen)

    def retranslate(self) -> None:
        super().retranslate()
        self.button.setText(t("forms.browse"))
        self.button.setToolTip(t("forms.choose_folder" if self.spec.type == "dir" else "forms.choose_file"))

    def value(self) -> str:
        return self.edit.text()

    def set_value(self, value: Any) -> None:
        with _blocked(self.edit):
            self.edit.setText(str(value or ""))


class _ColorField(_Field):
    inline = True

    def build(self) -> QWidget:
        self._color = str(self.spec.default or "")
        self.button = QPushButton()
        self.button.setObjectName("colorButton")
        self.button.clicked.connect(self._pick)
        return self.button

    def _pick(self) -> None:
        initial = QColor(self._color) if QColor.isValidColorName(self._color) else QColor("#ffffff")
        chosen = QColorDialog.getColor(initial, self.editor, t("forms.choose_color"))
        if chosen.isValid():
            self.set_value(chosen.name())
            self.notify()

    def _refresh(self) -> None:
        color = QColor(self._color) if QColor.isValidColorName(self._color) else QColor()
        self.button.setText(self._color or t("forms.color_none"))
        self.button.setIcon(_swatch(color, 16))

    def retranslate(self) -> None:
        super().retranslate()
        self._refresh()

    def value(self) -> str:
        return self._color

    def set_value(self, value: Any) -> None:
        try:
            self._color = core_options.coerce(self.spec, value)
        except (TypeError, ValueError):
            self._color = str(self.spec.default or "")
        self._refresh()


def _swatch(color: QColor, size: int) -> QIcon:
    """A rounded colour square with a hairline border (a hatched one for "no colour")."""
    ratio = 2.0
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(theme.color("border_strong"))
        if color.isValid():
            painter.setBrush(color)
        else:
            painter.setBrush(Qt.BrushStyle.DiagCrossPattern)
        painter.drawRoundedRect(0.5, 0.5, size - 1, size - 1, 4, 4)
    finally:
        painter.end()
    return QIcon(pixmap)


class _TextField(_Field):
    """Plain ``str`` option."""

    def build(self) -> QWidget:
        self.edit = QLineEdit()
        self.edit.textChanged.connect(lambda _text: self.notify())
        return self.edit

    def value(self) -> str:
        return self.edit.text()

    def set_value(self, value: Any) -> None:
        with _blocked(self.edit):
            self.edit.setText("" if value is None else str(value))


class _ValidatedTextField(_TextField):
    """Line edit marked ``invalid`` (red border + error line) while ``coerce`` rejects the text."""

    def build(self) -> QWidget:
        editor = super().build()
        self._last_good: Any = self.spec.default
        return editor

    def _validate(self) -> Any:
        try:
            value = core_options.coerce(self.spec, self.edit.text())
        except (TypeError, ValueError):
            self.valid = False
            _mark_invalid(self.edit, True)
            self.edit.setToolTip(self.invalid_hint())
            if self.error != self.invalid_hint():
                self.set_error(self.invalid_hint())
            return self._last_good
        self.valid = True
        _mark_invalid(self.edit, False)
        self.edit.setToolTip(self.help_text())
        if self.error:
            self.set_error("")
        self._last_good = value
        return value

    def invalid_hint(self) -> str:                  # pragma: no cover - overridden
        return ""

    def value(self) -> Any:
        return self._validate()

    def set_value(self, value: Any) -> None:
        try:
            coerced = core_options.coerce(self.spec, value)
        except (TypeError, ValueError):
            coerced = self.spec.default
        self._last_good = coerced
        with _blocked(self.edit):
            self.edit.setText("" if coerced is None else str(coerced))
        self.valid = True
        _mark_invalid(self.edit, False)
        if self.error:
            self.set_error("")


class _PagesField(_ValidatedTextField):
    def build(self) -> QWidget:
        editor = super().build()
        self.edit.setPlaceholderText(t("forms.pages_placeholder"))
        return editor

    def invalid_hint(self) -> str:
        return t("forms.pages_invalid")

    def retranslate(self) -> None:
        if self.error:
            self.error = self.invalid_hint()
        super().retranslate()
        self.edit.setPlaceholderText(t("forms.pages_placeholder"))
        if not self.valid:
            self.edit.setToolTip(self.invalid_hint())


class _SizeField(_Field):
    def build(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(space(2))
        self.width = QSpinBox()
        self.height = QSpinBox()
        for spin in (self.width, self.height):
            spin.setRange(0, 100_000)
            spin.setSingleStep(max(1, int(self.spec.step or 1)))
            spin.setSuffix(" " + (self.spec.unit or "px"))
            spin.setMinimumWidth(space(24))
            spin.valueChanged.connect(lambda _value: self.notify())
        self.cross = label("×", "muted")
        row.addWidget(self.width)
        row.addWidget(self.cross)
        row.addWidget(self.height)
        row.addStretch(1)
        return box

    def retranslate(self) -> None:
        super().retranslate()
        self.width.setToolTip(t("forms.width"))
        self.height.setToolTip(t("forms.height"))

    def value(self) -> tuple[int, int]:
        return (int(self.width.value()), int(self.height.value()))

    def set_value(self, value: Any) -> None:
        try:
            width, height = core_options.coerce(self.spec, value)
        except (TypeError, ValueError):
            width, height = self.spec.default if isinstance(self.spec.default, (list, tuple)) else (0, 0)
        with _blocked(self.width):
            self.width.setValue(int(width))
        with _blocked(self.height):
            self.height.setValue(int(height))


class _EncodingField(_Field):
    def build(self) -> QWidget:
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.addItems(list(COMMON_ENCODINGS))
        self.combo.currentTextChanged.connect(lambda _text: self._changed())
        self._last_good: Any = self.spec.default
        return self.combo

    def _changed(self) -> None:
        self.value()
        self.notify()

    def value(self) -> Any:
        try:
            value = core_options.coerce(self.spec, self.combo.currentText())
        except (TypeError, ValueError):
            self.valid = False
            _mark_invalid(self.combo, True)
            if not self.error:
                self.set_error(t("forms.encoding_invalid"))
            return self._last_good
        self.valid = True
        _mark_invalid(self.combo, False)
        if self.error:
            self.set_error("")
        self._last_good = value
        return value

    def set_value(self, value: Any) -> None:
        try:
            coerced = core_options.coerce(self.spec, value)
        except (TypeError, ValueError):
            coerced = self.spec.default
        self._last_good = coerced
        with _blocked(self.combo):
            self.combo.setCurrentText(str(coerced))
        self.valid = True
        _mark_invalid(self.combo, False)
        if self.error:
            self.set_error("")


_FIELD_TYPES: dict[str, type[_Field]] = {
    "int": _IntField,
    "float": _FloatField,
    "bool": _BoolField,
    "choice": _ChoiceField,
    "multichoice": _MultiChoiceField,
    "path": _PathField,
    "dir": _PathField,
    "color": _ColorField,
    "pages": _PagesField,
    "size": _SizeField,
    "encoding": _EncodingField,
    "str": _TextField,
}


class _blocked:
    """``with _blocked(widget):`` - suppress the widget's own signals for one assignment."""

    def __init__(self, widget: QWidget) -> None:
        self.widget = widget
        self.previous = False

    def __enter__(self) -> QWidget:
        self.previous = self.widget.blockSignals(True)
        return self.widget

    def __exit__(self, *exc: object) -> None:
        self.widget.blockSignals(self.previous)


# --------------------------------------------------------------------------- #
# The form
# --------------------------------------------------------------------------- #

def _rows_layout(parent: QWidget) -> QFormLayout:
    """A form layout whose rows each hold one full-width option row widget."""
    form = QFormLayout(parent)
    form.setContentsMargins(0, 0, 0, 0)
    form.setVerticalSpacing(space(4))
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
    return form


class OptionsForm(QWidget):
    """Editor for one route's options (Section 6.3).

    ``valuesChanged`` carries the complete, coerced option dict and fires only while every field
    is valid; ``is_valid()`` reports the state and ``validityChanged`` tracks its transitions.
    ``set_heading_visible(True)`` shows the "Seçenekler" title (the options pane does; dialogs that
    label the form themselves do not).
    """

    valuesChanged = Signal(dict)
    saveAsPresetRequested = Signal(dict)
    validityChanged = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("optionsForm")
        self._schema = OptionsSchema(())
        self._fields: dict[str, _Field] = {}
        self._groups: dict[str, str] = {}            # option key -> group key
        self._valid = True
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(space(4))

        self._heading = SectionHeader("", "", self)
        self._heading.setVisible(False)
        outer.addWidget(self._heading)

        self._empty = EmptyState("sliders", "", "", self)
        self._empty.layout().setContentsMargins(space(2), space(4), space(2), space(4))
        outer.addWidget(self._empty)

        self._basic = QWidget(self)
        self._basic_form = _rows_layout(self._basic)
        outer.addWidget(self._basic)

        self._advanced_rule = Divider(self)
        outer.addWidget(self._advanced_rule)
        self._toggle = QToolButton(self)
        self._toggle.setObjectName("advancedToggle")
        self._toggle.setCheckable(True)
        self._toggle.setChecked(False)
        self._toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        set_variant(self._toggle, "ghost")
        theme.set_icon(self._toggle, "chevron-right", "muted", 16)
        self._toggle.toggled.connect(self._toggle_advanced)
        outer.addWidget(self._toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self._advanced = QWidget(self)
        self._advanced_form = _rows_layout(self._advanced)
        self._advanced.setVisible(False)
        outer.addWidget(self._advanced)

        self._buttons_rule = Divider(self)
        outer.addWidget(self._buttons_rule)
        self._buttons = QWidget(self)
        buttons = QHBoxLayout(self._buttons)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(space(2))
        self._reset_button = QPushButton(self._buttons)
        self._reset_button.setObjectName("resetOptions")
        set_variant(self._reset_button, "secondary", "small")
        theme.set_icon(self._reset_button, "retry", "muted", 14)
        self._reset_button.clicked.connect(self.reset)
        self._preset_button = QPushButton(self._buttons)
        self._preset_button.setObjectName("saveAsPreset")
        set_variant(self._preset_button, "secondary", "small")
        theme.set_icon(self._preset_button, "star", "muted", 14)
        self._preset_button.clicked.connect(self._request_preset)
        buttons.addWidget(self._reset_button)
        buttons.addStretch(1)
        buttons.addWidget(self._preset_button)
        outer.addWidget(self._buttons)

        self.set_schema(OptionsSchema(()), {})
        self.retranslate()

    # ------------------------------------------------------------- building
    def set_heading_visible(self, visible: bool) -> None:
        self._heading.setVisible(bool(visible))

    def set_schema(self, schema: OptionsSchema, values: dict | None = None) -> None:
        """Rebuild the form for *schema* and load *values* (missing keys fall back to the defaults)."""
        self._loading = True
        try:
            self._clear()
            self._schema = schema
            for group in schema.to_form_model():
                target = self._advanced_form if group.key != "basic" else self._basic_form
                for spec in group.specs:
                    field = self._make_field(spec)
                    if field is None:
                        continue
                    self._fields[spec.key] = field
                    self._groups[spec.key] = group.key
                    target.addRow(field.row)
            loaded = schema.validate(values or {})
            for key, field in self._fields.items():
                field.load(loaded.get(key, field.spec.default))
        finally:
            self._loading = False
        has_basic = self._basic_form.rowCount() > 0
        has_advanced = self._advanced_form.rowCount() > 0
        self._basic.setVisible(has_basic)
        self._advanced_rule.setVisible(has_basic and has_advanced)
        self._toggle.setVisible(has_advanced)
        self._advanced.setVisible(has_advanced and self._toggle.isChecked())
        self._empty.setVisible(not self._fields)
        self._buttons_rule.setVisible(bool(self._fields))
        self._buttons.setVisible(bool(self._fields))
        self._reset_button.setEnabled(bool(self._fields))
        self._preset_button.setEnabled(bool(self._fields))
        self.retranslate()
        self._apply_visibility()
        self._refresh_validity()

    def _make_field(self, spec: OptionSpec) -> _Field | None:
        factory = _FIELD_TYPES.get(spec.type)
        if factory is None:                                     # pragma: no cover - guarded by OPTION_TYPES
            log.warning("no editor for option %r of type %r", spec.key, spec.type)
            return None
        return factory(spec, self._on_field_changed)

    def _clear(self) -> None:
        for form in (self._basic_form, self._advanced_form):
            while form.rowCount():
                form.removeRow(0)
        self._fields.clear()
        self._groups.clear()

    # --------------------------------------------------------------- values
    def values(self) -> dict:
        """Every option of the current schema, coerced to its declared type."""
        return {key: field.value() for key, field in self._fields.items()}

    def set_values(self, values: dict) -> None:
        """Load *values* without emitting ``valuesChanged`` (the shell re-selecting a group)."""
        self._loading = True
        try:
            loaded = self._schema.validate(values or {})
            for key, field in self._fields.items():
                field.load(loaded.get(key, field.spec.default))
        finally:
            self._loading = False
        self._apply_visibility()
        self._refresh_validity()

    def reset(self) -> None:
        """Restore the schema defaults and announce them."""
        self.set_values(self._schema.defaults())
        self._emit()

    def is_valid(self) -> bool:
        return self._valid

    def schema(self) -> OptionsSchema:
        return self._schema

    def editor(self, key: str) -> QWidget | None:
        """The editor widget of one option (used by the shell for focus and by the tests)."""
        field = self._fields.get(key)
        return field.editor if field is not None else None

    def row(self, key: str) -> QWidget | None:
        """The whole row (label, editor, help line) of one option."""
        field = self._fields.get(key)
        return field.row if field is not None else None

    def is_row_visible(self, key: str) -> bool:
        """Whether the row of *key* is currently shown (``visible_if`` plus its group)."""
        field = self._fields.get(key)
        if field is None:
            return False
        form = self._advanced_form if self._groups.get(key) != "basic" else self._basic_form
        index, _role = form.getWidgetPosition(field.row)
        return index >= 0 and form.isRowVisible(index)

    def advanced_expanded(self) -> bool:
        return self._toggle.isChecked()

    def set_advanced_expanded(self, expanded: bool) -> None:
        self._toggle.setChecked(bool(expanded))

    # --------------------------------------------------------------- events
    def _on_field_changed(self) -> None:
        if self._loading:
            return
        self._apply_visibility()
        self._refresh_validity()
        if self._valid:
            self._emit()

    def _emit(self) -> None:
        self.valuesChanged.emit(self.values())

    def _request_preset(self) -> None:
        self.saveAsPresetRequested.emit(self.values())

    def _toggle_advanced(self, checked: bool) -> None:
        self._advanced.setVisible(checked and self._advanced_form.rowCount() > 0)
        theme.set_icon(self._toggle, "chevron-down" if checked else "chevron-right", "muted", 16)

    def _apply_visibility(self) -> None:
        values = self.values()
        for key, field in self._fields.items():
            form = self._advanced_form if self._groups.get(key) != "basic" else self._basic_form
            index, _role = form.getWidgetPosition(field.row)
            if index >= 0:
                form.setRowVisible(index, field.spec.is_visible(values))

    def _refresh_validity(self) -> None:
        valid = all(field.valid for field in self._fields.values())
        if valid != self._valid:
            self._valid = valid
            self.validityChanged.emit(valid)
        else:
            self._valid = valid

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self._loading = True                # relabelling a widget is never a user edit
        try:
            self._heading.set_title(t("forms.options.title"))
            self._empty.set_texts("", t("forms.no_options"))
            advanced = sum(1 for group in self._groups.values() if group != "basic")
            self._toggle.setText(t("forms.options.more", count=advanced))
            self._reset_button.setText(t("forms.reset"))
            self._reset_button.setToolTip(t("forms.reset_tip"))
            self._preset_button.setText(t("forms.save_preset"))
            self._preset_button.setToolTip(t("forms.save_preset_tip"))
            for field in self._fields.values():
                field.retranslate()
        finally:
            self._loading = False
