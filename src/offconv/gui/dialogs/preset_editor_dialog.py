"""Preset editor (Section 6.6): name TR/EN, icon, categories, target/op, options, output, hotkey.

Round-tripping the 26 built-ins without loss is a hard requirement, so the dialog is careful in two
places: the category list keeps the preset's own order, and ``preset.options`` is only rewritten for
the converter the user actually edited.  A preset whose options form was never touched therefore
comes back byte-identical - including the option keys of converters that are not part of the route
the editor resolved.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER, Category
from offconv.core.naming import OutputPolicy
from offconv.core.options import OptionsSchema
from offconv.core.presets import Preset
from offconv.core.routes import Route
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.widgets.options_form import OptionsForm
from offconv.gui.widgets.output_panel import OutputPanel
from offconv.i18n import t

if TYPE_CHECKING:
    from offconv.core.registry import ConverterRegistry

log = logging.getLogger("offconv.gui.preset_editor")

# The operations a preset may carry, in the order the combo shows them.
OPS: tuple[str, ...] = ("compress", "merge", "split", "extract", "remux", "reencode", "rotate", "protect",
                        "unlock", "strip", "metadata", "pages", "resize", "stamp", "flatten", "reformat")


def route_for(registry: ConverterRegistry, target: str, op: str | None,
              categories: list[str] | None = None) -> Route | None:
    """A representative route to *target*: the first source format of the preset's categories."""
    wanted = [Category(c) for c in (categories or []) if c in {c.value for c in Category}]
    for category in wanted or list(CATEGORY_ORDER):
        for source in F.ids_in(category):
            if source == target and op is None:
                continue
            route = registry.resolve(source, target, op=op, include_unavailable=True)
            if route is not None:
                return route
    return None


class PresetEditorDialog(FormsDialog):
    """``PresetEditorDialog.open(parent, session, preset=...)`` -> the edited :class:`Preset`."""

    title_key = "forms.preset_editor.title"

    def __init__(self, parent: QWidget | None = None, session=None, preset: Preset | None = None) -> None:
        super().__init__(parent, session)
        self._original = preset
        self._converter_id = ""
        self._options_dirty = False

        layout = QVBoxLayout(self)
        area = QScrollArea(self)
        area.setWidgetResizable(True)
        body = QWidget(area)
        area.setWidget(body)
        layout.addWidget(area, 1)

        form = QFormLayout(body)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self._id_edit = QLineEdit(body)
        self._name_tr = QLineEdit(body)
        self._name_en = QLineEdit(body)
        self._icon = QLineEdit(body)
        self._id_label = QLabel(body)
        self._name_tr_label = QLabel(body)
        self._name_en_label = QLabel(body)
        self._icon_label = QLabel(body)
        form.addRow(self._id_label, self._id_edit)
        form.addRow(self._name_tr_label, self._name_tr)
        form.addRow(self._name_en_label, self._name_en)
        form.addRow(self._icon_label, self._icon)

        self._categories = QListWidget(body)
        self._categories.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        for category in CATEGORY_ORDER:
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, category.value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self._categories.addItem(item)
        self._categories.setMaximumHeight(self.fontMetrics().height() * 8)
        self._categories_label = QLabel(body)
        form.addRow(self._categories_label, self._categories)

        self._target = QComboBox(body)
        for category in CATEGORY_ORDER:
            for fmt in F.formats_in(category):
                self._target.addItem("", userData=fmt.id)
        self._target.currentIndexChanged.connect(lambda _index: self._reload_options())
        self._target_label = QLabel(body)
        form.addRow(self._target_label, self._target)

        self._op = QComboBox(body)
        self._op.addItem("", userData="")
        for op in OPS:
            self._op.addItem("", userData=op)
        self._op.currentIndexChanged.connect(lambda _index: self._reload_options())
        self._op_label = QLabel(body)
        form.addRow(self._op_label, self._op)

        self._combine = QCheckBox(body)
        self._pinned = QCheckBox(body)
        form.addRow("", self._combine)
        form.addRow("", self._pinned)

        self._hotkey = QComboBox(body)
        self._hotkey.addItem("", userData=0)
        for number in range(1, 10):
            self._hotkey.addItem(f"Ctrl+{number}", userData=number)
        self._hotkey_label = QLabel(body)
        form.addRow(self._hotkey_label, self._hotkey)

        self._options_label = QLabel(body)
        self._options = OptionsForm(body)
        self._options.valuesChanged.connect(self._options_changed)
        form.addRow(self._options_label, self._options)
        self._no_route = QLabel(body)
        self._no_route.setEnabled(False)
        form.addRow("", self._no_route)

        self._output_override = QCheckBox(body)
        self._output_override.toggled.connect(self._output_toggled)
        self._output = OutputPanel(body)
        form.addRow("", self._output_override)
        form.addRow("", self._output)

        self._note = QLabel(self)
        self._note.setWordWrap(True)
        self._note.setEnabled(False)
        layout.addWidget(self._note)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Save
                                         | QDialogButtonBox.StandardButton.Cancel))

        self.load(preset)
        self.resize(self.fontMetrics().averageCharWidth() * 90, self.fontMetrics().height() * 40)
        self.retranslate()

    # ------------------------------------------------------------- loading
    def load(self, preset: Preset | None) -> None:
        """Fill every widget from *preset* (``None`` = a blank user preset)."""
        self._original = preset
        self._options_dirty = False
        blank = preset is None
        self._id_edit.setText("" if blank else preset.id)
        self._name_tr.setText("" if blank else preset.name.get("tr", ""))
        self._name_en.setText("" if blank else preset.name.get("en", ""))
        self._icon.setText("" if blank else preset.icon)
        wanted = set() if blank else set(preset.categories)
        for row in range(self._categories.count()):
            item = self._categories.item(row)
            checked = item.data(Qt.ItemDataRole.UserRole) in wanted
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        index = self._target.findData("pdf" if blank else preset.target)
        self._target.setCurrentIndex(max(0, index))
        index = self._op.findData("" if blank or not preset.op else preset.op)
        self._op.setCurrentIndex(max(0, index))
        self._combine.setChecked(False if blank else bool(preset.combine))
        self._pinned.setChecked(False if blank else bool(preset.pinned))
        index = self._hotkey.findData(0 if blank or not preset.hotkey else preset.hotkey)
        self._hotkey.setCurrentIndex(max(0, index))
        override = not blank and preset.output is not None
        self._output_override.setChecked(override)
        self._output.setVisible(override)
        self._output.set_policy(preset.output if override else self._default_policy())
        self._note.setVisible(not blank and bool(preset.builtin))
        self._reload_options()

    def _default_policy(self) -> OutputPolicy:
        settings = getattr(self.session, "settings", None)
        return settings.output if settings is not None else OutputPolicy()

    def _reload_options(self) -> None:
        """Resolve a route for the current target/op and rebuild the options form for it."""
        registry = getattr(self.session, "registry", None)
        target = str(self._target.currentData() or "")
        op = str(self._op.currentData() or "") or None
        route = route_for(registry, target, op, self.categories()) if registry is not None else None
        schema: OptionsSchema = OptionsSchema(())
        self._converter_id = ""
        if route is not None:
            self._converter_id = route.last.converter_id
            schema = registry.get(self._converter_id).options
        values = dict((self._original.options if self._original else {}).get(self._converter_id, {}))
        self._options.set_schema(schema, values)
        self._options.setVisible(bool(len(schema)))
        self._no_route.setVisible(not len(schema))
        self._options_dirty = False

    def _options_changed(self, _values: dict) -> None:
        self._options_dirty = True

    def _output_toggled(self, checked: bool) -> None:
        self._output.setVisible(bool(checked))
        if checked and self._original is not None and self._original.output is None:
            self._output.set_policy(self._default_policy())

    # ---------------------------------------------------------------- result
    def categories(self) -> list[str]:
        """Checked categories, keeping the order the loaded preset used."""
        checked = {self._categories.item(row).data(Qt.ItemDataRole.UserRole)
                   for row in range(self._categories.count())
                   if self._categories.item(row).checkState() is Qt.CheckState.Checked}
        ordered = [c for c in (self._original.categories if self._original else []) if c in checked]
        for row in range(self._categories.count()):
            value = self._categories.item(row).data(Qt.ItemDataRole.UserRole)
            if value in checked and value not in ordered:
                ordered.append(value)
        return ordered

    def options(self) -> dict[str, dict[str, Any]]:
        """The preset's options: untouched unless the user actually edited the form.

        An edit rewrites one converter's block, and even then as little as possible: the keys the
        preset already pinned keep their place (with the edited value), keys the form does not know
        are carried over verbatim, and everything the user moved away from its default is added.
        """
        options = {cid: dict(values) for cid, values in (self._original.options if self._original else {}).items()}
        if not (self._options_dirty and self._converter_id):
            return options
        schema = self._options.schema()
        values = self._options.values()
        previous = options.get(self._converter_id, {})
        block = {key: value for key, value in previous.items() if key not in schema}
        block.update({key: values[key] for key in previous if key in values})
        block.update(schema.diff_from_defaults(values))
        options[self._converter_id] = block
        return options

    def preset(self) -> Preset:
        """The preset the widgets describe."""
        hotkey = int(self._hotkey.currentData() or 0)
        original = self._original
        return Preset(
            id=self._id_edit.text().strip(),
            name={"tr": self._name_tr.text(), "en": self._name_en.text()},
            target=str(self._target.currentData() or ""),
            op=str(self._op.currentData() or "") or None,
            icon=self._icon.text().strip(),
            categories=self.categories(),
            options=self.options(),
            output=self._output.policy() if self._output_override.isChecked() else None,
            combine=bool(self._combine.isChecked()),
            builtin=bool(original.builtin) if original is not None else False,
            pinned=bool(self._pinned.isChecked()),
            hotkey=hotkey or None,
        )

    def result_value(self) -> Preset:
        return self.preset()

    def accept(self) -> None:
        """Refuse to close with an unusable id."""
        preset = self.preset()
        try:
            Preset.from_dict(preset.to_dict())
        except ValueError as exc:
            log.info("preset rejected: %s", exc)
            self._note.setVisible(True)
            self._note.setText(t("forms.preset_editor.bad_id"))
            return
        super().accept()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        self._id_label.setText(t("forms.preset_editor.id"))
        self._name_tr_label.setText(t("forms.preset_editor.name_tr"))
        self._name_en_label.setText(t("forms.preset_editor.name_en"))
        self._icon_label.setText(t("forms.preset_editor.icon"))
        self._categories_label.setText(t("forms.preset_editor.categories"))
        self._target_label.setText(t("forms.preset_editor.target"))
        self._op_label.setText(t("forms.preset_editor.op"))
        self._hotkey_label.setText(t("forms.preset_editor.hotkey"))
        self._options_label.setText(t("forms.preset_editor.options"))
        self._no_route.setText(t("forms.preset_editor.no_route"))
        self._combine.setText(t("forms.preset_editor.combine"))
        self._pinned.setText(t("forms.preset_editor.pinned"))
        self._output_override.setText(t("forms.preset_editor.output_override"))
        self._hotkey.setItemText(0, t("forms.preset_editor.hotkey_none"))
        self._op.setItemText(0, t("forms.preset_editor.op_none"))
        for index, op in enumerate(OPS, start=1):
            self._op.setItemText(index, t(f"op.{op}"))
        for row in range(self._categories.count()):
            item = self._categories.item(row)
            item.setText(t(f"cat.{item.data(Qt.ItemDataRole.UserRole)}"))
        target = self._target.currentData()
        self._target.blockSignals(True)
        try:
            for index in range(self._target.count()):
                fid = str(self._target.itemData(index))
                self._target.setItemText(index, f"{F.label_of(fid)} ({fid})")
            restored = self._target.findData(target)
            if restored >= 0:
                self._target.setCurrentIndex(restored)
        finally:
            self._target.blockSignals(False)
        if self._original is not None and self._original.builtin:
            self._note.setText(t("forms.preset_editor.builtin_note"))
        self._options.retranslate()
        self._output.retranslate()
