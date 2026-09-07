"""Options form generated from an :class:`~offconv.core.options.OptionsSchema` (Section 6.3).

One editor per :class:`~offconv.core.options.OptionSpec`:

===============  ==========================================================
``int``          ``QSpinBox`` (plus a slider when both ``min`` and ``max`` exist)
``float``        ``QDoubleSpinBox`` (plus a slider when both bounds exist)
``bool``         ``QCheckBox`` spanning the row
``choice``       radio row for at most four choices, otherwise a ``QComboBox``
``multichoice``  checkable ``QListWidget``
``path``/``dir`` line edit plus a browse button
``color``        colour button (swatch + ``QColorDialog``)
``pages``        validated line edit, red while the range is invalid
``size``         two spin boxes
``encoding``     editable combo of the usual codecs
``str``          line edit
===============  ==========================================================

``basic`` options are always visible, ``advanced`` ones live under a collapsible
"Daha fazla seçenek" toggle, and ``visible_if`` is re-evaluated on every edit.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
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
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv.core import options as core_options
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.i18n import t

log = logging.getLogger("offconv.gui.options_form")

RADIO_LIMIT = 4                 # at most this many choices become a radio row
SLIDER_STEPS = 1000             # resolution of the float slider
INVALID_STYLE = "border: 1px solid #c0392b;"

# Offered by the encoding combo; the field stays editable so any codec name can be typed.
COMMON_ENCODINGS: tuple[str, ...] = (
    "auto", "utf-8", "utf-8-sig", "utf-16", "cp1254", "cp1252", "iso-8859-9", "iso-8859-1", "cp437", "ascii",
)


# --------------------------------------------------------------------------- #
# Fields
# --------------------------------------------------------------------------- #

class _Field:
    """One option row: a label (unless the editor carries it), an editor and its value access."""

    spans_row = False           # True when the editor replaces the label column too

    def __init__(self, spec: OptionSpec, on_change: Callable[[], None]) -> None:
        self.spec = spec
        self._on_change = on_change
        self._muted = False
        self.valid = True
        self.label: QLabel | None = None if self.spans_row else QLabel()
        self.editor: QWidget = self.build()

    # ------------------------------------------------------------- building
    def build(self) -> QWidget:                     # pragma: no cover - overridden
        raise NotImplementedError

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
    def retranslate(self) -> None:
        text = t(self.spec.label)
        if self.spec.unit:
            text = f"{text} ({self.spec.unit})"
        if self.label is not None:
            self.label.setText(text)
        tip = t(self.spec.help) if self.spec.help else ""
        if tip and tip != self.spec.help:
            self.editor.setToolTip(tip)
            if self.label is not None:
                self.label.setToolTip(tip)


class _SpinField(_Field):
    """Shared int/float behaviour: a spin box, optionally paired with a slider."""

    def build(self) -> QWidget:
        spec = self.spec
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        self.spin = self._make_spin()
        self.slider: QSlider | None = None
        if spec.min is not None and spec.max is not None and spec.max > spec.min:
            self.slider = QSlider(Qt.Orientation.Horizontal)
            self.slider.setRange(0, self._slider_max())
            self.slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.slider.valueChanged.connect(self._slider_moved)
            row.addWidget(self.slider, 1)
        row.addWidget(self.spin)
        self.spin.valueChanged.connect(self._spin_moved)
        return box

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
    def _make_spin(self) -> QSpinBox:
        spec = self.spec
        spin = QSpinBox()
        spin.setRange(int(spec.min) if spec.min is not None else -1_000_000_000,
                      int(spec.max) if spec.max is not None else 1_000_000_000)
        spin.setSingleStep(max(1, int(spec.step or 1)))
        if spec.unit:
            spin.setSuffix(" " + spec.unit)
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
    def _make_spin(self) -> QDoubleSpinBox:
        spec = self.spec
        spin = QDoubleSpinBox()
        spin.setRange(float(spec.min) if spec.min is not None else -1e9,
                      float(spec.max) if spec.max is not None else 1e9)
        step = float(spec.step or 0.1)
        spin.setSingleStep(step)
        spin.setDecimals(3 if step < 0.01 else 2 if step < 1 else 1)
        if spec.unit:
            spin.setSuffix(" " + spec.unit)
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
    spans_row = True

    def build(self) -> QWidget:
        self.check = QCheckBox()
        self.check.toggled.connect(lambda _checked: self.notify())
        return self.check

    def retranslate(self) -> None:
        self.check.setText(t(self.spec.label))
        tip = t(self.spec.help) if self.spec.help else ""
        if tip and tip != self.spec.help:
            self.check.setToolTip(tip)

    def value(self) -> bool:
        return bool(self.check.isChecked())

    def set_value(self, value: Any) -> None:
        with _blocked(self.check):
            self.check.setChecked(bool(value))


class _ChoiceField(_Field):
    """A combo box, or a radio row when the spec offers at most :data:`RADIO_LIMIT` choices."""

    def build(self) -> QWidget:
        self.radios: list[QRadioButton] = []
        if len(self.spec.choices) <= RADIO_LIMIT:
            box = QWidget()
            row = QHBoxLayout(box)
            row.setContentsMargins(0, 0, 0, 0)
            self.group = QButtonGroup(box)
            self.group.setExclusive(True)
            for index, (value, _label) in enumerate(self.spec.choices):
                radio = QRadioButton()
                radio.setProperty("option_value", value)
                self.group.addButton(radio, index)
                row.addWidget(radio)
                self.radios.append(radio)
            row.addStretch(1)
            self.group.idToggled.connect(self._radio_toggled)
            return box
        self.combo = QComboBox()
        for value, _label in self.spec.choices:
            self.combo.addItem("", userData=value)
        self.combo.currentIndexChanged.connect(lambda _index: self.notify())
        return self.combo

    def _radio_toggled(self, _index: int, checked: bool) -> None:
        if checked:
            self.notify()

    def retranslate(self) -> None:
        super().retranslate()
        for index, (_value, label) in enumerate(self.spec.choices):
            text = t(label)
            if self.radios:
                self.radios[index].setText(text)
            else:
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
            for radio in self.radios:
                if radio.property("option_value") == value:
                    with _blocked(radio):
                        radio.setChecked(True)
                    return
            if self.radios:
                with _blocked(self.radios[0]):
                    self.radios[0].setChecked(True)
            return
        index = self.combo.findData(value)
        with _blocked(self.combo):
            self.combo.setCurrentIndex(max(index, 0))


class _MultiChoiceField(_Field):
    def build(self) -> QWidget:
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        for value, _label in self.spec.choices:
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(item)
        rows = min(6, max(2, self.list.count()))
        self.list.setMaximumHeight(rows * (self.list.fontMetrics().height() + 8) + 8)
        self.list.itemChanged.connect(lambda _item: self.notify())
        return self.list

    def retranslate(self) -> None:
        super().retranslate()
        with _blocked(self.list):           # setText would look like a user edit otherwise
            for index, (_value, label) in enumerate(self.spec.choices):
                self.list.item(index).setText(t(label))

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
    """Line edit plus a browse button; ``dir`` opens a folder chooser."""

    def build(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        self.button = QToolButton()
        self.button.setText("...")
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
        self.button.setToolTip(t("forms.browse"))

    def value(self) -> str:
        return self.edit.text()

    def set_value(self, value: Any) -> None:
        with _blocked(self.edit):
            self.edit.setText(str(value or ""))


class _ColorField(_Field):
    def build(self) -> QWidget:
        self._color = str(self.spec.default or "")
        self.button = QPushButton()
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
        if color.isValid():
            text = "#000000" if color.lightnessF() > 0.5 else "#ffffff"
            self.button.setStyleSheet(f"background-color: {color.name()}; color: {text};")
        else:
            self.button.setStyleSheet("")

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
    """Line edit that turns red when :func:`offconv.core.options.coerce` rejects the text."""

    def build(self) -> QWidget:
        editor = super().build()
        self._last_good: Any = self.spec.default
        return editor

    def _validate(self) -> Any:
        try:
            value = core_options.coerce(self.spec, self.edit.text())
        except (TypeError, ValueError):
            self.valid = False
            self.edit.setStyleSheet(INVALID_STYLE)
            self.edit.setToolTip(self.invalid_hint())
            return self._last_good
        self.valid = True
        self.edit.setStyleSheet("")
        tip = t(self.spec.help) if self.spec.help else ""
        self.edit.setToolTip(tip if tip and tip != self.spec.help else "")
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
        self.edit.setStyleSheet("")


class _PagesField(_ValidatedTextField):
    def build(self) -> QWidget:
        editor = super().build()
        self.edit.setPlaceholderText(t("forms.pages_placeholder"))
        return editor

    def invalid_hint(self) -> str:
        return t("forms.pages_invalid")

    def retranslate(self) -> None:
        super().retranslate()
        self.edit.setPlaceholderText(t("forms.pages_placeholder"))
        if not self.valid:
            self.edit.setToolTip(self.invalid_hint())


class _SizeField(_Field):
    def build(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        self.width = QSpinBox()
        self.height = QSpinBox()
        for spin in (self.width, self.height):
            spin.setRange(0, 100_000)
            spin.setSingleStep(max(1, int(self.spec.step or 1)))
            spin.valueChanged.connect(lambda _value: self.notify())
        self.cross = QLabel("x")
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
            self.combo.setStyleSheet(INVALID_STYLE)
            return self._last_good
        self.valid = True
        self.combo.setStyleSheet("")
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
        self.combo.setStyleSheet("")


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

class OptionsForm(QWidget):
    """Editor for one route's options (Section 6.3).

    ``valuesChanged`` carries the complete, coerced option dict and fires only while every field
    is valid; ``is_valid()`` reports the state and ``validityChanged`` tracks its transitions.
    """

    valuesChanged = Signal(dict)
    saveAsPresetRequested = Signal(dict)
    validityChanged = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._schema = OptionsSchema(())
        self._fields: dict[str, _Field] = {}
        self._groups: dict[str, str] = {}            # option key -> group key
        self._valid = True
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._empty = QLabel()
        self._empty.setWordWrap(True)
        self._empty.setEnabled(False)
        outer.addWidget(self._empty)

        self._basic = QWidget(self)
        self._basic_form = QFormLayout(self._basic)
        self._basic_form.setContentsMargins(0, 0, 0, 0)
        self._basic_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        outer.addWidget(self._basic)

        self._toggle = QToolButton(self)
        self._toggle.setCheckable(True)
        self._toggle.setChecked(False)
        self._toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._toggle.setArrowType(Qt.ArrowType.RightArrow)
        self._toggle.setAutoRaise(True)
        self._toggle.toggled.connect(self._toggle_advanced)
        outer.addWidget(self._toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self._advanced = QWidget(self)
        self._advanced_form = QFormLayout(self._advanced)
        self._advanced_form.setContentsMargins(0, 0, 0, 0)
        self._advanced_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._advanced.setVisible(False)
        outer.addWidget(self._advanced)

        outer.addStretch(1)

        buttons = QHBoxLayout()
        self._reset_button = QPushButton(self)
        self._reset_button.clicked.connect(self.reset)
        self._preset_button = QPushButton(self)
        self._preset_button.clicked.connect(self._request_preset)
        buttons.addWidget(self._reset_button)
        buttons.addStretch(1)
        buttons.addWidget(self._preset_button)
        outer.addLayout(buttons)

        self.set_schema(OptionsSchema(()), {})
        self.retranslate()

    # ------------------------------------------------------------- building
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
                    if field.label is None:
                        target.addRow(field.editor)
                    else:
                        target.addRow(field.label, field.editor)
            loaded = schema.validate(values or {})
            for key, field in self._fields.items():
                field.load(loaded.get(key, field.spec.default))
        finally:
            self._loading = False
        self._basic.setVisible(self._basic_form.rowCount() > 0)
        self._toggle.setVisible(self._advanced_form.rowCount() > 0)
        self._advanced.setVisible(self._advanced_form.rowCount() > 0 and self._toggle.isChecked())
        self._empty.setVisible(not self._fields)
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

    def is_row_visible(self, key: str) -> bool:
        """Whether the row of *key* is currently shown (``visible_if`` plus its group)."""
        field = self._fields.get(key)
        if field is None:
            return False
        form = self._advanced_form if self._groups.get(key) != "basic" else self._basic_form
        index, _role = form.getWidgetPosition(field.editor)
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
        self._toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

    def _apply_visibility(self) -> None:
        values = self.values()
        for key, field in self._fields.items():
            form = self._advanced_form if self._groups.get(key) != "basic" else self._basic_form
            index, _role = form.getWidgetPosition(field.editor)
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
            self._empty.setText(t("forms.no_options"))
            self._toggle.setText(t("opt.group.advanced"))
            self._reset_button.setText(t("forms.reset"))
            self._reset_button.setToolTip(t("forms.reset_tip"))
            self._preset_button.setText(t("forms.save_preset"))
            self._preset_button.setToolTip(t("forms.save_preset_tip"))
            for field in self._fields.values():
                field.retranslate()
        finally:
            self._loading = False
