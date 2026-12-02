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

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER, Category
from offconv.core.naming import OutputPolicy
from offconv.core.options import OptionsSchema
from offconv.core.presets import Preset
from offconv.core.routes import Route
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import Callout, OptionRow, scroll_page, setup_layout
from offconv.gui.widgets.options_form import OptionsForm
from offconv.gui.widgets.output_panel import OutputPanel
from offconv.gui.widgets.ui_kit import Card, Divider, EmptyState, ToggleSwitch, label, space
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

        layout = setup_layout(QVBoxLayout(self))
        area, column = scroll_page(self)
        body = area.widget()
        layout.addWidget(area, 1)
        self._cards: list[tuple[Card, str, str]] = []

        def card(title_key: str, subtitle_key: str = "", icon: str = "") -> Card:
            widget = Card(" ", " " if subtitle_key else "", body, icon=icon)
            column.addWidget(widget)
            self._cards.append((widget, title_key, subtitle_key))
            return widget

        def form_in(widget: Card) -> QFormLayout:
            form = QFormLayout()
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            form.setHorizontalSpacing(space(4))
            form.setVerticalSpacing(space(2))
            widget.body.addLayout(form)
            return form

        # --- identity
        identity = card("forms.preset_editor.card_identity", "forms.preset_editor.card_identity_help", "star")
        form = form_in(identity)
        self._id_edit = QLineEdit(identity)
        self._name_tr = QLineEdit(identity)
        self._name_en = QLineEdit(identity)
        self._icon = QLineEdit(identity)
        self._id_label = QLabel(identity)
        self._name_tr_label = QLabel(identity)
        self._name_en_label = QLabel(identity)
        self._icon_label = QLabel(identity)
        form.addRow(self._name_tr_label, self._name_tr)
        form.addRow(self._name_en_label, self._name_en)
        form.addRow(self._id_label, self._id_edit)
        form.addRow(self._icon_label, self._icon)

        # --- what it does
        what = card("forms.preset_editor.card_what", "forms.preset_editor.card_what_help", "convert")
        self._categories_label = label("", "section", what)
        what.body.addWidget(self._categories_label)
        chips = QGridLayout()
        chips.setHorizontalSpacing(space(2))
        chips.setVerticalSpacing(space(2))
        self._category_buttons: dict[str, QToolButton] = {}
        for index, category in enumerate(CATEGORY_ORDER):
            chip = QToolButton(what)
            chip.setProperty("chip", "true")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            chip.setIcon(theme.file_badge_icon(category, 16))
            chip.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            chips.addWidget(chip, index // 4, index % 4)
            self._category_buttons[category.value] = chip
        what.body.addLayout(chips)
        what.body.addSpacing(space(2))
        form = form_in(what)
        self._target = QComboBox(what)
        self._target.setIconSize(QSize(16, 16))
        self._target.setMaxVisibleItems(18)
        for category in CATEGORY_ORDER:
            for fmt in F.formats_in(category):
                self._target.addItem(theme.file_badge_icon(fmt.id, 16), "", userData=fmt.id)
        self._target.currentIndexChanged.connect(lambda _index: self._reload_options())
        self._target_label = QLabel(what)
        form.addRow(self._target_label, self._target)

        self._op = QComboBox(what)
        self._op.addItem("", userData="")
        for op in OPS:
            self._op.addItem("", userData=op)
        self._op.currentIndexChanged.connect(lambda _index: self._reload_options())
        self._op_label = QLabel(what)
        form.addRow(self._op_label, self._op)
        self._combine = ToggleSwitch(parent=what)
        self._combine_row = OptionRow(self._combine, what)
        what.body.addWidget(Divider(what))
        what.body.addWidget(self._combine_row)

        # --- options
        options = card("forms.preset_editor.options", "forms.preset_editor.card_options_help", "sliders")
        self._options_label = options.header.title_label if options.header else QLabel(options)
        self._options = OptionsForm(options)
        self._options.valuesChanged.connect(self._options_changed)
        options.body.addWidget(self._options)
        self._no_route = EmptyState("sliders", "", "", options)
        options.body.addWidget(self._no_route)

        # --- output
        output = card("forms.preset_editor.output", "", "open-folder")
        self._output_override = ToggleSwitch(parent=output)
        self._output_override.toggled.connect(self._output_toggled)
        self._output_row = OptionRow(self._output_override, output)
        output.body.addWidget(self._output_row)
        self._output = OutputPanel(output)
        self._output.set_heading_visible(False)
        output.body.addWidget(self._output)

        # --- access
        access = card("forms.preset_editor.card_access", "", "pin")
        self._pinned = ToggleSwitch(parent=access)
        self._pinned_row = OptionRow(self._pinned, access)
        access.body.addWidget(self._pinned_row)
        access.body.addWidget(Divider(access))
        self._hotkey = QComboBox(access)
        self._hotkey.addItem("", userData=0)
        for number in range(1, 10):
            self._hotkey.addItem(f"Ctrl+{number}", userData=number)
        self._hotkey.setMinimumWidth(self._hotkey.fontMetrics().averageCharWidth() * 16)
        self._hotkey_label = QLabel(access)
        self._hotkey_label.hide()
        self._hotkey_row = OptionRow(self._hotkey, access)
        access.body.addWidget(self._hotkey_row)
        column.addStretch(1)

        self._note = Callout("info", "", self)
        layout.addWidget(self._note)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Save
                                         | QDialogButtonBox.StandardButton.Cancel))

        self.load(preset)
        self.resize(780, 840)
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
        for value, chip in self._category_buttons.items():
            chip.setChecked(value in wanted)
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
        self._note.set_tone("info")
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
        checked = {value for value, chip in self._category_buttons.items() if chip.isChecked()}
        ordered = [c for c in (self._original.categories if self._original else []) if c in checked]
        for value in self._category_buttons:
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
            self._note.set_tone("danger")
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
        for card, title_key, subtitle_key in self._cards:
            if card.header is not None:
                card.header.set_title(t(title_key))
                card.header.set_subtitle(t(subtitle_key) if subtitle_key else "")
        self._no_route.set_texts("", t("forms.preset_editor.no_route"))
        self._combine_row.set_texts(t("forms.preset_editor.combine"), t("forms.preset_editor.combine_help"))
        self._pinned_row.set_texts(t("forms.preset_editor.pinned"), t("forms.preset_editor.pinned_help"))
        self._hotkey_row.set_texts(t("forms.preset_editor.hotkey"), t("forms.preset_editor.hotkey_help"))
        self._output_row.set_texts(t("forms.preset_editor.output_override"),
                                   t("forms.preset_editor.output_override_help"))
        self._hotkey.setItemText(0, t("forms.preset_editor.hotkey_none"))
        self._op.setItemText(0, t("forms.preset_editor.op_none"))
        for index, op in enumerate(OPS, start=1):
            self._op.setItemText(index, t(f"op.{op}"))
        for value, chip in self._category_buttons.items():
            chip.setText(t(f"cat.{value}"))
        target = self._target.currentData()
        self._target.blockSignals(True)
        try:
            for index in range(self._target.count()):
                fid = str(self._target.itemData(index))
                self._target.setItemText(index, f"{F.label_of(fid)}  ·  .{fid}")
            restored = self._target.findData(target)
            if restored >= 0:
                self._target.setCurrentIndex(restored)
        finally:
            self._target.blockSignals(False)
        if self._original is not None and self._original.builtin:
            self._note.setText(t("forms.preset_editor.builtin_note"))
        self._options.retranslate()
        self._output.retranslate()
