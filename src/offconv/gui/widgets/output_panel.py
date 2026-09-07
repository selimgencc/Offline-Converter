"""Output panel: where the results go and what they are called (Section 6.3).

Mode radios, folder browse, subfolder name, the name template with its history, the collision
policy and the two completion toggles.  The live preview is not a re-implementation of the naming
rules: it runs the real :func:`offconv.core.naming.plan_outputs` with a ``exists`` probe that never
reports a collision, so what the panel shows is exactly what the engine would write.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core import naming
from offconv.core.converter import Arity
from offconv.core.naming import Collision, OutputMode, OutputPolicy, PlanContext
from offconv.i18n import t

log = logging.getLogger("offconv.gui.output_panel")

# Offered by the template combo before the user's own history is added.
DEFAULT_TEMPLATES: tuple[str, ...] = ("{stem}", "{stem}_{target}", "{stem}-{date}", "{parent}_{stem}")

_MODES: tuple[OutputMode, ...] = (OutputMode.SAME_DIR, OutputMode.FIXED_DIR, OutputMode.SUBDIR)
_COLLISIONS: tuple[tuple[Collision, str], ...] = (
    (Collision.RENAME, "forms.output.collision_rename"),
    (Collision.OVERWRITE, "forms.output.collision_overwrite"),
    (Collision.SKIP, "forms.output.collision_skip"),
)


def preview_name(policy: OutputPolicy, source: Path | str, target: str, *, op: str | None = None,
                 arity: Arity = Arity.ONE_TO_ONE) -> str:
    """The final file name *source* would get under *policy* (no disk access, no collisions)."""
    source = Path(source)
    if not source.name or not target:
        return ""
    fmt = F.by_extension(source)
    ctx = PlanContext(inputs=[source], source_format=fmt.id if fmt else "", target=target, op=op,
                      arity=arity, policy=policy, exists=lambda _path: False)
    try:
        plan = naming.plan_outputs(ctx)
    except (ValueError, OSError) as exc:
        log.debug("output preview failed for %s -> %s: %s", source, target, exc)
        return ""
    if plan.arity is Arity.ONE_TO_MANY:
        return f"{plan.primary.name}/{plan.multi_name(1)}"
    return plan.primary.name


class OutputPanel(QWidget):
    """Editor for an :class:`~offconv.core.naming.OutputPolicy` plus the two completion toggles."""

    policyChanged = Signal(object)                   # OutputPolicy
    togglesChanged = Signal(bool, bool)              # open folder when done, sound when done

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._policy = OutputPolicy()
        self._preview_source = ""
        self._preview_target = ""
        self._preview_arity = Arity.ONE_TO_ONE
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._title = QLabel(self)
        font = self._title.font()
        font.setBold(True)
        self._title.setFont(font)
        outer.addWidget(self._title)

        modes = QGridLayout()
        modes.setContentsMargins(0, 0, 0, 0)
        self._mode_group = QButtonGroup(self)
        self._same_dir = QRadioButton(self)
        self._fixed_dir = QRadioButton(self)
        self._subdir = QRadioButton(self)
        for index, radio in enumerate((self._same_dir, self._fixed_dir, self._subdir)):
            self._mode_group.addButton(radio, index)
        modes.addWidget(self._same_dir, 0, 0, 1, 3)

        self._dir_edit = QLineEdit(self)
        self._dir_button = QToolButton(self)
        self._dir_button.setText("...")
        self._dir_button.clicked.connect(self._browse)
        modes.addWidget(self._fixed_dir, 1, 0)
        modes.addWidget(self._dir_edit, 1, 1)
        modes.addWidget(self._dir_button, 1, 2)

        self._subdir_edit = QLineEdit(self)
        modes.addWidget(self._subdir, 2, 0)
        modes.addWidget(self._subdir_edit, 2, 1, 1, 2)
        modes.setColumnStretch(1, 1)
        outer.addLayout(modes)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        name_row = QHBoxLayout()
        self._template = QComboBox(self)
        self._template.setEditable(True)
        self._template.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._template.addItems(list(DEFAULT_TEMPLATES))
        self._preview = QLabel(self)
        self._preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        name_row.addWidget(self._template, 1)
        name_row.addWidget(self._preview, 1)
        self._name_label = QLabel(self)
        form.addRow(self._name_label, name_row)

        self._collision = QComboBox(self)
        for value, _key in _COLLISIONS:
            self._collision.addItem("", userData=value.value)
        self._collision_label = QLabel(self)
        form.addRow(self._collision_label, self._collision)
        outer.addLayout(form)

        self._mirror = QCheckBox(self)
        outer.addWidget(self._mirror)

        toggles = QHBoxLayout()
        self._open_when_done = QCheckBox(self)
        self._sound_when_done = QCheckBox(self)
        toggles.addWidget(self._open_when_done)
        toggles.addWidget(self._sound_when_done)
        toggles.addStretch(1)
        outer.addLayout(toggles)

        self._mode_group.idToggled.connect(self._mode_toggled)
        self._dir_edit.textChanged.connect(self._changed)
        self._subdir_edit.textChanged.connect(self._changed)
        self._template.currentTextChanged.connect(self._changed)
        self._collision.currentIndexChanged.connect(self._changed)
        self._mirror.toggled.connect(self._changed)
        self._open_when_done.toggled.connect(self._toggles_changed)
        self._sound_when_done.toggled.connect(self._toggles_changed)

        self.set_policy(OutputPolicy())
        self.retranslate()

    # ---------------------------------------------------------------- policy
    def set_policy(self, policy: OutputPolicy) -> None:
        """Load *policy* into the widgets without emitting ``policyChanged``."""
        self._loading = True
        try:
            self._policy = policy
            radios = {OutputMode.SAME_DIR: self._same_dir, OutputMode.FIXED_DIR: self._fixed_dir,
                      OutputMode.SUBDIR: self._subdir}
            radios.get(policy.mode, self._same_dir).setChecked(True)
            self._dir_edit.setText(str(policy.base_dir) if policy.base_dir else "")
            self._subdir_edit.setText(policy.subdir_name)
            self._template.setCurrentText(policy.template)
            index = self._collision.findData(policy.collision.value)
            self._collision.setCurrentIndex(max(index, 0))
            self._mirror.setChecked(bool(policy.mirror_tree))
        finally:
            self._loading = False
        self._update_enabled()
        self._update_preview()

    def policy(self) -> OutputPolicy:
        """The policy the widgets currently describe (templates the panel does not edit are kept)."""
        mode = _MODES[max(0, self._mode_group.checkedId())]
        base = self._dir_edit.text().strip()
        collision = self._collision.currentData() or Collision.RENAME.value
        return self._policy.with_overrides(
            mode=mode,
            base_dir=Path(base) if base else None,
            subdir_name=self._subdir_edit.text().strip() or OutputPolicy().subdir_name,
            template=self._template.currentText().strip() or OutputPolicy().template,
            collision=Collision(collision),
            mirror_tree=bool(self._mirror.isChecked()),
        )

    # --------------------------------------------------------------- preview
    def set_preview(self, name: str, target: str = "", *, arity: Arity = Arity.ONE_TO_ONE) -> None:
        """Name (or full path) of the first job's input and the target it converts to."""
        self._preview_source = str(name or "")
        self._preview_target = str(target or "")
        self._preview_arity = arity
        self._update_preview()

    def preview_text(self) -> str:
        """The previewed final name (``""`` when there is nothing to preview)."""
        if not self._preview_source or not self._preview_target:
            return ""
        return preview_name(self.policy(), self._preview_source, self._preview_target,
                            arity=self._preview_arity)

    def _update_preview(self) -> None:
        name = self.preview_text()
        self._preview.setText(f"→ {name}" if name else t("forms.output.no_preview"))
        self._preview.setToolTip(name)

    # -------------------------------------------------------------- template
    def set_template_history(self, templates: Iterable[str]) -> None:
        """Seed the template combo with the user's recent templates (defaults stay first)."""
        wanted = list(DEFAULT_TEMPLATES) + [tpl for tpl in templates if tpl and tpl not in DEFAULT_TEMPLATES]
        current = self._template.currentText()
        self._loading = True
        try:
            self._template.clear()
            self._template.addItems(wanted)
            self._template.setCurrentText(current)
        finally:
            self._loading = False

    # --------------------------------------------------------------- toggles
    def set_toggles(self, open_when_done: bool, sound_when_done: bool) -> None:
        self._loading = True
        try:
            self._open_when_done.setChecked(bool(open_when_done))
            self._sound_when_done.setChecked(bool(sound_when_done))
        finally:
            self._loading = False

    def open_when_done(self) -> bool:
        return bool(self._open_when_done.isChecked())

    def sound_when_done(self) -> bool:
        return bool(self._sound_when_done.isChecked())

    # ---------------------------------------------------------------- events
    def _mode_toggled(self, _index: int, checked: bool) -> None:
        if checked:
            self._changed()

    def _changed(self, *_args: object) -> None:
        if self._loading:
            return
        self._update_enabled()
        self._update_preview()
        self._policy = self.policy()
        self.policyChanged.emit(self._policy)

    def _toggles_changed(self, *_args: object) -> None:
        if self._loading:
            return
        self.togglesChanged.emit(self.open_when_done(), self.sound_when_done())

    def _update_enabled(self) -> None:
        self._dir_edit.setEnabled(self._fixed_dir.isChecked())
        self._dir_button.setEnabled(self._fixed_dir.isChecked())
        self._subdir_edit.setEnabled(self._subdir.isChecked())

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, t("forms.choose_folder"), self._dir_edit.text())
        if chosen:
            self._dir_edit.setText(chosen)

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self._title.setText(t("forms.output.title"))
        self._same_dir.setText(t("forms.output.same_dir"))
        self._fixed_dir.setText(t("forms.output.fixed_dir"))
        self._subdir.setText(t("forms.output.subdir"))
        self._name_label.setText(t("forms.output.name"))
        self._template.setToolTip(t("forms.output.name_help"))
        self._collision_label.setText(t("forms.output.collision"))
        for index, (_value, key) in enumerate(_COLLISIONS):
            self._collision.setItemText(index, t(key))
        self._mirror.setText(t("forms.output.mirror_tree"))
        self._open_when_done.setText(t("forms.output.open_when_done"))
        self._sound_when_done.setText(t("forms.output.sound_when_done"))
        self._dir_button.setToolTip(t("forms.browse"))
        self._update_preview()
