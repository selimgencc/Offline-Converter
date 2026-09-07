"""Settings dialog (Ctrl+,) with the six tabs of Section 6.6.

General / Output / Performance / Tools / Integration / Advanced.  Everything is written back into
``session.settings`` (and saved) only on Apply or OK; the language is the one exception - it applies
live, exactly as the spec asks, so the dialog retranslates itself while the combo is used.

Integration is *reported*, not performed: the dialog owns the checkboxes and emits
``integrationChanged`` / ``integrationRemoveAllRequested`` for ``gui.integration`` to act on.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from offconv import APP_NAME, i18n, paths
from offconv.core.settings import AppSettings
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs.backends_dialog import BackendsTable
from offconv.gui.dialogs.first_run_dialog import INTEGRATION_KEYS
from offconv.gui.widgets.output_panel import OutputPanel
from offconv.i18n import t

log = logging.getLogger("offconv.gui.settings_dialog")

THEMES: tuple[tuple[str, str], ...] = (("system", "forms.settings.theme_system"),
                                       ("light", "forms.settings.theme_light"),
                                       ("dark", "forms.settings.theme_dark"))
HW_MODES: tuple[tuple[str, str], ...] = (("auto", "forms.settings.hw_auto"), ("off", "forms.settings.hw_off"))
LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR")
# Integration switches of the Integration tab: the first-run set plus the two extras of Section 6.10.
ALL_INTEGRATION_KEYS: tuple[tuple[str, str], ...] = (
    *INTEGRATION_KEYS,
    ("preset_send_to", "forms.settings.integration_preset_send_to"),
    ("app_paths", "forms.settings.integration_app_paths"),
)


class SettingsDialog(FormsDialog):
    """Ctrl+, - the whole settings surface in one dialog."""

    title_key = "forms.settings.title"

    settingsApplied = Signal()
    integrationChanged = Signal(dict)
    integrationRemoveAllRequested = Signal()

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        self._labels: list[tuple[QLabel, str]] = []
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs, 1)

        self._build_general()
        self._build_output()
        self._build_performance()
        self._build_tools()
        self._build_integration()
        self._build_advanced()

        box = self.button_box(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
                              | QDialogButtonBox.StandardButton.Apply)
        apply_button = box.button(QDialogButtonBox.StandardButton.Apply)
        if apply_button is not None:
            apply_button.clicked.connect(self.apply)
        layout.addWidget(box)

        self.load()
        self.resize(self.fontMetrics().averageCharWidth() * 100, self.fontMetrics().height() * 34)
        self.retranslate()

    # ------------------------------------------------------------- building
    def _row_label(self, key: str) -> QLabel:
        label = QLabel(self)
        self._labels.append((label, key))
        return label

    def _build_general(self) -> None:
        page = QWidget(self)
        form = QFormLayout(page)
        self.language = QComboBox(page)
        for code in i18n.available_languages() or i18n.LANGUAGES:
            self.language.addItem(code.upper(), userData=code)
        self.language.currentIndexChanged.connect(self._language_changed)
        form.addRow(self._row_label("forms.settings.language"), self.language)

        self.theme = QComboBox(page)
        for value, _key in THEMES:
            self.theme.addItem("", userData=value)
        form.addRow(self._row_label("forms.settings.theme"), self.theme)

        self.sound = QCheckBox(page)
        self.toast = QCheckBox(page)
        self.taskbar = QCheckBox(page)
        self.confirm_close = QCheckBox(page)
        self.recurse = QCheckBox(page)
        self.clear_done = QCheckBox(page)
        for check in (self.sound, self.toast, self.taskbar, self.confirm_close, self.recurse,
                      self.clear_done):
            form.addRow("", check)
        self.tabs.addTab(page, "")

    def _build_output(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        self.output = OutputPanel(page)
        layout.addWidget(self.output)
        self.template_help = QLabel(page)
        self.template_help.setWordWrap(True)
        self.template_help.setEnabled(False)
        layout.addWidget(self.template_help)
        layout.addStretch(1)
        self.tabs.addTab(page, "")

    def _build_performance(self) -> None:
        page = QWidget(self)
        form = QFormLayout(page)
        self.cpu_workers = QSpinBox(page)
        self.cpu_workers.setRange(0, 64)
        self.cpu_workers.setSpecialValueText("")
        form.addRow(self._row_label("forms.settings.cpu_workers"), self.cpu_workers)
        self.media_workers = QSpinBox(page)
        self.media_workers.setRange(1, 32)
        form.addRow(self._row_label("forms.settings.media_workers"), self.media_workers)
        self.office_timeout = QSpinBox(page)
        self.office_timeout.setRange(30, 3600)
        self.office_timeout.setSuffix(" s")
        form.addRow(self._row_label("forms.settings.office_timeout"), self.office_timeout)
        self.office_idle = QSpinBox(page)
        self.office_idle.setRange(0, 3600)
        self.office_idle.setSuffix(" s")
        form.addRow(self._row_label("forms.settings.office_idle"), self.office_idle)
        self.minimize_office = QCheckBox(page)
        form.addRow("", self.minimize_office)
        self.hw_encoding = QComboBox(page)
        for value, _key in HW_MODES:
            self.hw_encoding.addItem("", userData=value)
        form.addRow(self._row_label("forms.settings.hw_encoding"), self.hw_encoding)
        self.temp_dir = QLineEdit(page)
        self.temp_dir.setReadOnly(True)
        form.addRow(self._row_label("forms.settings.temp_dir"), self.temp_dir)
        self.tabs.addTab(page, "")

    def _build_tools(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        backends = getattr(self.session, "backends", None)
        self.backends_table = BackendsTable(backends, page) if backends is not None else None
        if self.backends_table is not None:
            layout.addWidget(self.backends_table, 1)
        form = QFormLayout()
        self.ffmpeg_path = QLineEdit(page)
        self.soffice_path = QLineEdit(page)
        for key, edit in (("forms.settings.ffmpeg_path", self.ffmpeg_path),
                          ("forms.settings.soffice_path", self.soffice_path)):
            row = QHBoxLayout()
            button = QPushButton(page)
            button.setText("...")
            button.clicked.connect(lambda _checked=False, target=edit: self._browse_into(target))
            row.addWidget(edit, 1)
            row.addWidget(button)
            form.addRow(self._row_label(key), row)
        layout.addLayout(form)
        self.tabs.addTab(page, "")

    def _build_integration(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        self.integration_group = QGroupBox(page)
        group = QVBoxLayout(self.integration_group)
        self.integration_checks: dict[str, QCheckBox] = {}
        for key, _label_key in ALL_INTEGRATION_KEYS:
            check = QCheckBox(self.integration_group)
            check.toggled.connect(lambda _checked: self.integrationChanged.emit(self.integration()))
            group.addWidget(check)
            self.integration_checks[key] = check
        layout.addWidget(self.integration_group)
        self.remove_all = QPushButton(page)
        self.remove_all.clicked.connect(self.integrationRemoveAllRequested)
        layout.addWidget(self.remove_all)
        self.store_notice = QLabel(page)
        self.store_notice.setWordWrap(True)
        layout.addWidget(self.store_notice)
        self.pin_hint = QLabel(page)
        self.pin_hint.setWordWrap(True)
        layout.addWidget(self.pin_hint)
        layout.addStretch(1)
        if paths.is_store_python():
            for check in self.integration_checks.values():
                check.setEnabled(False)
            self.remove_all.setEnabled(False)
        else:
            self.store_notice.setVisible(False)
        self.tabs.addTab(page, "")

    def _build_advanced(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.log_level = QComboBox(page)
        self.log_level.addItems(list(LOG_LEVELS))
        form.addRow(self._row_label("forms.settings.log_level"), self.log_level)
        layout.addLayout(form)
        self.keep_temp = QCheckBox(page)
        layout.addWidget(self.keep_temp)

        buttons = QHBoxLayout()
        self.open_config = QPushButton(page)
        self.open_config.clicked.connect(lambda: self.reveal(paths.config_dir()))
        self.open_logs = QPushButton(page)
        self.open_logs.clicked.connect(lambda: self.reveal(paths.logs_dir()))
        self.export_presets = QPushButton(page)
        self.export_presets.clicked.connect(self._export_preset)
        self.import_presets = QPushButton(page)
        self.import_presets.clicked.connect(self._import_preset)
        for button in (self.open_config, self.open_logs, self.export_presets, self.import_presets):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self.reset_button = QPushButton(page)
        self.reset_button.clicked.connect(self.reset_settings)
        layout.addWidget(self.reset_button)
        self.portable = QLabel(page)
        self.portable.setEnabled(False)
        layout.addWidget(self.portable)
        layout.addStretch(1)
        self.tabs.addTab(page, "")

    # ---------------------------------------------------------------- values
    @property
    def settings(self) -> AppSettings:
        settings = getattr(self.session, "settings", None)
        return settings if settings is not None else AppSettings()

    def load(self) -> None:
        """Fill every widget from ``session.settings``."""
        settings = self.settings
        self.language.blockSignals(True)
        try:
            index = self.language.findData(settings.language)
            self.language.setCurrentIndex(max(0, index))
        finally:
            self.language.blockSignals(False)
        self.theme.setCurrentIndex(max(0, self.theme.findData(settings.theme)))
        self.sound.setChecked(settings.sound_when_done)
        self.toast.setChecked(settings.toast_when_done)
        self.taskbar.setChecked(settings.taskbar_progress)
        self.confirm_close.setChecked(settings.confirm_close_while_running)
        self.recurse.setChecked(settings.recurse_folders)
        self.clear_done.setChecked(settings.clear_done_on_start)
        self.output.set_policy(settings.output)
        self.output.set_toggles(settings.open_folder_when_done, settings.sound_when_done)
        self.cpu_workers.setValue(settings.cpu_workers)
        self.media_workers.setValue(max(1, settings.media_workers))
        self.office_timeout.setValue(settings.office_timeout_s)
        self.office_idle.setValue(settings.office_idle_quit_s)
        self.minimize_office.setChecked(settings.minimize_office_windows)
        self.hw_encoding.setCurrentIndex(max(0, self.hw_encoding.findData(settings.hw_encoding)))
        self.temp_dir.setText(str(paths.temp_dir()))
        self.ffmpeg_path.setText(settings.ffmpeg_path)
        self.soffice_path.setText(settings.soffice_path)
        self.log_level.setCurrentText(settings.log_level if settings.log_level in LOG_LEVELS else "INFO")
        self.keep_temp.setChecked(settings.keep_temp)

    def collect(self, settings: AppSettings) -> None:
        """Write the widgets into *settings* (no disk access)."""
        settings.language = str(self.language.currentData() or settings.language)
        settings.theme = str(self.theme.currentData() or "system")
        settings.sound_when_done = self.sound.isChecked()
        settings.toast_when_done = self.toast.isChecked()
        settings.taskbar_progress = self.taskbar.isChecked()
        settings.confirm_close_while_running = self.confirm_close.isChecked()
        settings.recurse_folders = self.recurse.isChecked()
        settings.clear_done_on_start = self.clear_done.isChecked()
        settings.output = self.output.policy()
        settings.open_folder_when_done = self.output.open_when_done()
        settings.cpu_workers = int(self.cpu_workers.value())
        settings.media_workers = int(self.media_workers.value())
        settings.office_timeout_s = int(self.office_timeout.value())
        settings.office_idle_quit_s = int(self.office_idle.value())
        settings.minimize_office_windows = self.minimize_office.isChecked()
        settings.hw_encoding = str(self.hw_encoding.currentData() or "auto")
        settings.ffmpeg_path = self.ffmpeg_path.text().strip()
        settings.soffice_path = self.soffice_path.text().strip()
        settings.log_level = self.log_level.currentText()
        settings.keep_temp = self.keep_temp.isChecked()

    def integration(self) -> dict[str, bool]:
        return {key: bool(check.isChecked()) for key, check in self.integration_checks.items()}

    def set_integration(self, state: dict[str, Any]) -> None:
        """Pre-fill the Integration tab from ``integration.json`` (the shell reads that file)."""
        for key, check in self.integration_checks.items():
            check.blockSignals(True)
            try:
                check.setChecked(bool(state.get(key)))
            finally:
                check.blockSignals(False)

    # --------------------------------------------------------------- actions
    def apply(self) -> None:
        """Write the settings back and tell the shell to re-apply them."""
        session = self.session
        if session is None:
            return
        self.collect(session.settings)
        i18n.set_language(session.settings.language)
        try:
            session.save_settings()
        except OSError as exc:
            log.warning("settings could not be saved: %s", exc)
        self.settingsApplied.emit()

    def accept(self) -> None:
        self.apply()
        super().accept()

    def reset_settings(self) -> None:
        """Restore the defaults (after confirmation) and reload the widgets."""
        session = self.session
        if session is None:
            return
        answer = QMessageBox.question(self, t("forms.settings.reset"), t("forms.settings.reset_confirm"))
        if answer != QMessageBox.StandardButton.Yes:
            return
        fresh = AppSettings(language=session.settings.language)
        for field, value in vars(fresh).items():
            setattr(session.settings, field, value)
        self.load()
        self.settingsApplied.emit()

    def _browse_into(self, edit: QLineEdit) -> None:
        chosen, _filter = QFileDialog.getOpenFileName(self, t("forms.choose_file"), edit.text())
        if chosen:
            edit.setText(chosen)

    def _export_preset(self) -> None:
        presets = getattr(self.session, "presets", None)
        if presets is None or not presets.all():
            return
        target, _filter = QFileDialog.getSaveFileName(self, t("forms.settings.export_presets"),
                                                      str(Path.home() / "presets.json"), "JSON (*.json)")
        if target:
            presets.export_json(presets.all()[0].id, Path(target))

    def _import_preset(self) -> None:
        presets = getattr(self.session, "presets", None)
        if presets is None:
            return
        source, _filter = QFileDialog.getOpenFileName(self, t("forms.settings.import_presets"), "",
                                                      "JSON (*.json)")
        if source:
            try:
                presets.import_json(Path(source))
            except (OSError, ValueError) as exc:
                log.warning("preset import failed: %s", exc)

    def _language_changed(self, _index: int) -> None:
        i18n.set_language(str(self.language.currentData() or i18n.get_language()))
        self.retranslate()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        titles = ("forms.settings.tab_general", "forms.settings.tab_output", "forms.settings.tab_performance",
                  "forms.settings.tab_tools", "forms.settings.tab_integration", "forms.settings.tab_advanced")
        for index, key in enumerate(titles):
            if index < self.tabs.count():
                self.tabs.setTabText(index, t(key))
        for label, key in self._labels:
            label.setText(t(key))
        for index, (_value, key) in enumerate(THEMES):
            self.theme.setItemText(index, t(key))
        for index, (_value, key) in enumerate(HW_MODES):
            self.hw_encoding.setItemText(index, t(key))
        self.sound.setText(t("forms.settings.sound"))
        self.toast.setText(t("forms.settings.toast"))
        self.taskbar.setText(t("forms.settings.taskbar"))
        self.confirm_close.setText(t("forms.settings.confirm_close"))
        self.recurse.setText(t("forms.settings.recurse"))
        self.clear_done.setText(t("forms.settings.clear_done"))
        self.cpu_workers.setSpecialValueText(t("forms.settings.workers_auto"))
        self.minimize_office.setText(t("forms.settings.minimize_office"))
        self.template_help.setText(t("forms.settings.template_help") + ": " + t("forms.output.name_help"))
        self.integration_group.setTitle(t("forms.settings.tab_integration"))
        for key, label_key in ALL_INTEGRATION_KEYS:
            self.integration_checks[key].setText(t(label_key))
        self.remove_all.setText(t("forms.settings.integration_remove_all"))
        self.store_notice.setText(t("integration.store_python_notice"))
        self.pin_hint.setText(t("forms.settings.pin_hint", name=APP_NAME))
        self.keep_temp.setText(t("forms.settings.keep_temp"))
        self.open_config.setText(t("forms.settings.open_config"))
        self.open_logs.setText(t("forms.settings.open_logs"))
        self.export_presets.setText(t("forms.settings.export_presets"))
        self.import_presets.setText(t("forms.settings.import_presets"))
        self.reset_button.setText(t("forms.settings.reset"))
        self.portable.setText(t("forms.settings.portable") + (": " + t("forms.yes") if paths.is_portable()
                                                              else ": " + t("forms.no")))
        self.output.retranslate()
        if self.backends_table is not None:
            self.backends_table.retranslate()
