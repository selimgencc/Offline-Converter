"""Output panel: where the results go and what they are called (Section 6.3, UI_REFRESH 5.2).

"Nereye kaydedilsin?": a three-way segmented control (same folder / chosen folder / subfolder) with
the folder field and its browse button, or the subfolder name, shown only for the mode that uses
them; the name template with a live example; the collision policy in plain words; and the toggles
for the folder structure and the two completion actions.

The live example is not a re-implementation of the naming rules: it runs the real
:func:`offconv.core.naming.plan_outputs` with an ``exists`` probe that never reports a collision,
so what the panel shows is exactly what the engine would write.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core import naming
from offconv.core.converter import Arity
from offconv.core.naming import Collision, OutputMode, OutputPolicy, PlanContext
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import (
    Divider,
    SectionHeader,
    SegmentedControl,
    ToggleSwitch,
    label,
    set_variant,
    space,
)
from offconv.i18n import t

log = logging.getLogger("offconv.gui.output_panel")

# Offered by the template combo before the user's own history is added.
DEFAULT_TEMPLATES: tuple[str, ...] = ("{stem}", "{stem}_{target}", "{stem}-{date}", "{parent}_{stem}")

_MODES: tuple[OutputMode, ...] = (OutputMode.SAME_DIR, OutputMode.FIXED_DIR, OutputMode.SUBDIR)
_MODE_KEYS: tuple[tuple[str, str], ...] = (
    ("forms.output.same_dir", "forms.output.same_dir_help"),
    ("forms.output.fixed_dir", "forms.output.fixed_dir_help"),
    ("forms.output.subdir", "forms.output.subdir_help"),
)
_COLLISIONS: tuple[tuple[Collision, str], ...] = (
    (Collision.RENAME, "forms.output.collision_rename"),
    (Collision.OVERWRITE, "forms.output.collision_overwrite"),
    (Collision.SKIP, "forms.output.collision_skip"),
)

#: ``(source path or name, target, op, arity)`` of the job the example is computed for.
PreviewSource = tuple[str, str, str | None, Arity]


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


def _field_label(parent: QWidget) -> QLabel:
    widget = QLabel(parent)
    widget.setObjectName("optionLabel")
    widget.setWordWrap(True)
    return widget


class OutputPanel(QWidget):
    """Editor for an :class:`~offconv.core.naming.OutputPolicy` plus the two completion toggles."""

    policyChanged = Signal(object)                   # OutputPolicy
    togglesChanged = Signal(bool, bool)              # open folder when done, sound when done

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("outputPanel")
        self._policy = OutputPolicy()
        self._preview_source = ""
        self._preview_target = ""
        self._preview_op: str | None = None
        self._preview_arity = Arity.ONE_TO_ONE
        self._preview_provider: Callable[[], PreviewSource | None] | None = None
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(space(4))

        self._heading = SectionHeader("", "", self)
        self._title = self._heading.title_label
        outer.addWidget(self._heading)

        # ---- where: mode + the field the mode needs
        where = QVBoxLayout()
        where.setSpacing(space(2))
        self._modes = SegmentedControl(self)
        self._modes.setObjectName("outputModes")
        self._modes.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._same_dir = self._modes.add_segment("", OutputMode.SAME_DIR.value)
        self._fixed_dir = self._modes.add_segment("", OutputMode.FIXED_DIR.value)
        self._subdir = self._modes.add_segment("", OutputMode.SUBDIR.value)
        where.addWidget(self._modes)
        self._mode_help = label("", "caption", self, wrap=True)
        self._mode_help.setObjectName("modeHelp")
        where.addWidget(self._mode_help)

        self._dir_row = QWidget(self)
        dir_row = QHBoxLayout(self._dir_row)
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.setSpacing(space(2))
        self._dir_edit = QLineEdit(self._dir_row)
        self._dir_edit.setObjectName("outputFolder")
        self._dir_edit.setClearButtonEnabled(True)
        self._dir_button = QPushButton(self._dir_row)
        self._dir_button.setObjectName("browseButton")
        set_variant(self._dir_button, "secondary")
        theme.set_icon(self._dir_button, "open-folder", "muted", 16)
        self._dir_button.clicked.connect(self._browse)
        dir_row.addWidget(self._dir_edit, 1)
        dir_row.addWidget(self._dir_button)
        where.addWidget(self._dir_row)

        self._subdir_row = QWidget(self)
        subdir_row = QHBoxLayout(self._subdir_row)
        subdir_row.setContentsMargins(0, 0, 0, 0)
        subdir_row.setSpacing(space(3))
        self._subdir_label = _field_label(self._subdir_row)
        self._subdir_edit = QLineEdit(self._subdir_row)
        self._subdir_edit.setObjectName("subfolderName")
        subdir_row.addWidget(self._subdir_label)
        subdir_row.addWidget(self._subdir_edit, 1)
        where.addWidget(self._subdir_row)
        outer.addLayout(where)

        # ---- name: template + live example
        name = QVBoxLayout()
        name.setSpacing(space(1.5))
        self._name_label = _field_label(self)
        name.addWidget(self._name_label)
        self._template = QComboBox(self)
        self._template.setObjectName("nameTemplate")
        self._template.setEditable(True)
        self._template.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._template.addItems(list(DEFAULT_TEMPLATES))
        self._name_label.setBuddy(self._template)
        name.addWidget(self._template)
        example = QHBoxLayout()
        example.setSpacing(space(1.5))
        self._example_label = label("", "caption", self)
        self._preview = QLabel(self)
        self._preview.setObjectName("outputExample")
        self._preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        example.addWidget(self._example_label)
        example.addWidget(self._preview, 1)
        name.addLayout(example)
        self._name_help = label("", "caption", self, wrap=True)
        self._name_help.setObjectName("nameHelp")
        name.addWidget(self._name_help)
        outer.addLayout(name)

        # ---- collisions
        collision = QVBoxLayout()
        collision.setSpacing(space(1.5))
        self._collision_label = _field_label(self)
        collision.addWidget(self._collision_label)
        self._collision = QComboBox(self)
        self._collision.setObjectName("collisionPolicy")
        for value, _key in _COLLISIONS:
            self._collision.addItem("", userData=value.value)
        self._collision_label.setBuddy(self._collision)
        collision.addWidget(self._collision)
        outer.addLayout(collision)

        outer.addWidget(Divider(self))

        # ---- toggles
        self._mirror = ToggleSwitch(parent=self)
        self._mirror_label = _field_label(self)
        self._mirror_help = label("", "caption", self, wrap=True)
        outer.addLayout(self._toggle_row(self._mirror, self._mirror_label, self._mirror_help))
        self._open_when_done = ToggleSwitch(parent=self)
        self._open_label = _field_label(self)
        outer.addLayout(self._toggle_row(self._open_when_done, self._open_label))
        self._sound_when_done = ToggleSwitch(parent=self)
        self._sound_label = _field_label(self)
        outer.addLayout(self._toggle_row(self._sound_when_done, self._sound_label))

        self._modes.currentChanged.connect(self._changed)
        self._dir_edit.textChanged.connect(self._changed)
        self._subdir_edit.textChanged.connect(self._changed)
        self._template.currentTextChanged.connect(self._changed)
        self._collision.currentIndexChanged.connect(self._changed)
        self._mirror.toggled.connect(self._changed)
        self._open_when_done.toggled.connect(self._toggles_changed)
        self._sound_when_done.toggled.connect(self._toggles_changed)

        self.set_policy(OutputPolicy())
        self.retranslate()

    @staticmethod
    def _toggle_row(switch: QAbstractButton, text: QLabel, help_label: QLabel | None = None) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(space(1))
        row = QHBoxLayout()
        row.setSpacing(space(3))
        text.setBuddy(switch)
        row.addWidget(text, 1)
        row.addWidget(switch, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(row)
        if help_label is not None:
            column.addWidget(help_label)
        return column

    def set_heading_visible(self, visible: bool) -> None:
        """Show or hide the "Nereye kaydedilsin?" title (a dialog tab may have its own)."""
        self._heading.setVisible(bool(visible))

    # ---------------------------------------------------------------- policy
    def set_policy(self, policy: OutputPolicy) -> None:
        """Load *policy* into the widgets without emitting ``policyChanged``."""
        self._loading = True
        try:
            self._policy = policy
            self._modes.set_current_index(_MODES.index(policy.mode) if policy.mode in _MODES else 0)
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
        mode = _MODES[max(0, self._modes.current_index())]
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

    def mode(self) -> OutputMode:
        return _MODES[max(0, self._modes.current_index())]

    # --------------------------------------------------------------- preview
    def set_preview(self, name: str, target: str = "", *, op: str | None = None,
                    arity: Arity = Arity.ONE_TO_ONE) -> None:
        """Name (or full path) of the first job's input and the target it converts to."""
        self._preview_source = str(name or "")
        self._preview_target = str(target or "")
        self._preview_op = op
        self._preview_arity = arity
        self._update_preview()

    def set_preview_provider(self, provider: Callable[[], PreviewSource | None] | None) -> None:
        """Ask *provider* for ``(source, target, op, arity)`` whenever the example is refreshed.

        The shell's group selection knows the real input and target; a provider keeps the example
        right however (and in whatever order) the shell feeds the panel.  ``None`` from the
        provider falls back to what :meth:`set_preview` stored.
        """
        self._preview_provider = provider
        self._update_preview()

    def refresh_preview(self) -> None:
        self._update_preview()

    def _preview_args(self) -> PreviewSource | None:
        if self._preview_provider is not None:
            try:
                provided = self._preview_provider()
            except Exception as exc:  # pragma: no cover - a broken provider must not break the panel
                log.debug("output preview provider failed: %s", exc)
                provided = None
            if provided is not None:
                return provided
        if not self._preview_source or not self._preview_target:
            # Nothing queued yet (or the Settings / preset editor copy): still show what the template
            # does, on an illustrative file, instead of a bare dash.
            return (t("forms.output.sample_source"), "pdf", None, Arity.ONE_TO_ONE)
        return (self._preview_source, self._preview_target, self._preview_op, self._preview_arity)

    def preview_text(self) -> str:
        """The previewed final name (``""`` when there is nothing to preview)."""
        args = self._preview_args()
        if args is None:
            return ""
        source, target, op, arity = args
        if not source or not target:
            return ""
        return preview_name(self.policy(), source, target, op=op, arity=arity)

    def _update_preview(self) -> None:
        name = self.preview_text()
        shown = name
        if name and self.mode() is OutputMode.SUBDIR:
            # the subfolder is part of what the user is choosing here, so show it in the example
            shown = f"{self.policy().subdir_name}/{name}"
        self._preview.setText(shown or t("forms.output.no_preview"))
        theme.set_property(self._preview, "empty", not name)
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
        """Only the field of the chosen mode is shown (and enabled); its help line follows."""
        mode = self.mode()
        fixed = mode is OutputMode.FIXED_DIR
        subdir = mode is OutputMode.SUBDIR
        self._dir_edit.setEnabled(fixed)
        self._dir_button.setEnabled(fixed)
        self._dir_row.setVisible(fixed)
        self._subdir_edit.setEnabled(subdir)
        self._subdir_row.setVisible(subdir)
        theme.set_property(self._dir_edit, "invalid", fixed and not self._dir_edit.text().strip())
        self._mode_help.setText(t(_MODE_KEYS[_MODES.index(mode)][1]))

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, t("forms.choose_folder"), self._dir_edit.text())
        if chosen:
            self._dir_edit.setText(str(Path(chosen)))

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self._heading.set_title(t("forms.output.title"))
        self._modes.set_texts([t(key) for key, _help in _MODE_KEYS])
        self._dir_edit.setPlaceholderText(t("forms.output.folder_placeholder"))
        self._dir_button.setText(t("forms.browse"))
        self._dir_button.setToolTip(t("forms.choose_folder"))
        self._subdir_label.setText(t("forms.output.subdir_name"))
        self._name_label.setText(t("forms.output.name"))
        self._template.setToolTip(t("forms.output.name_help"))
        self._name_help.setText(t("forms.output.name_help"))
        self._example_label.setText(t("forms.output.example"))
        self._collision_label.setText(t("forms.output.collision"))
        for index, (_value, key) in enumerate(_COLLISIONS):
            self._collision.setItemText(index, t(key))
        self._mirror_label.setText(t("forms.output.mirror_tree"))
        self._mirror_help.setText(t("forms.output.mirror_tree_help"))
        self._open_label.setText(t("forms.output.open_when_done"))
        self._sound_label.setText(t("forms.output.sound_when_done"))
        for switch, text in ((self._mirror, self._mirror_label), (self._open_when_done, self._open_label),
                             (self._sound_when_done, self._sound_label)):
            switch.setAccessibleName(text.text())
        self._update_enabled()
        self._update_preview()
