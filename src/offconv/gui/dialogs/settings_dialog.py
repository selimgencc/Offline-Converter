"""Settings dialog (Ctrl+,): six pages behind a left navigation list (Section 6.6, UI_REFRESH 5.3).

General / Output / Performance / Tools / Integration / Advanced.  Every page has a title, a short
description and option rows with help text.  Everything is written back into ``session.settings``
(and saved) only on Apply or OK; the language is the one exception - it applies live, exactly as
the spec asks, so the dialog retranslates itself while the combo is used.

Integration is *reported*, not performed: the dialog owns the switches and emits
``integrationChanged`` / ``integrationRemoveAllRequested`` for ``gui.integration`` to act on.  The
shell pre-fills (and, after Apply, refreshes) the switches through :meth:`set_integration`, which is
also what the live "Kurulu" / "Kurulu değil" status of each row shows.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from offconv import APP_NAME, i18n, paths
from offconv.core.settings import AppSettings
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import (
    LANGUAGE_NAMES,
    Callout,
    OptionRow,
    PageHeader,
    PathField,
    button,
    scroll_page,
)
from offconv.gui.dialogs.backends_dialog import BackendsTable
from offconv.gui.dialogs.first_run_dialog import INTEGRATION_KEYS
from offconv.gui.widgets.output_panel import OutputPanel
from offconv.gui.widgets.ui_kit import Card, Divider, Pill, ToggleSwitch, space
from offconv.i18n import t

log = logging.getLogger("offconv.gui.settings_dialog")

THEMES: tuple[tuple[str, str], ...] = (("system", "forms.settings.theme_system"),
                                       ("light", "forms.settings.theme_light"),
                                       ("dark", "forms.settings.theme_dark"))
HW_MODES: tuple[tuple[str, str], ...] = (("auto", "forms.settings.hw_auto"), ("off", "forms.settings.hw_off"))
LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR")
# Integration switches of the Integration page: the first-run set plus the two extras of Section 6.10.
ALL_INTEGRATION_KEYS: tuple[tuple[str, str], ...] = (
    *INTEGRATION_KEYS,
    ("preset_send_to", "forms.settings.integration_preset_send_to"),
    ("app_paths", "forms.settings.integration_app_paths"),
)
INTEGRATION_ICONS: dict[str, str] = {"start_menu": "app", "desktop": "monitor", "send_to": "arrow-right",
                                     "context_menu": "more", "preset_send_to": "star", "app_paths": "keyboard"}

# (page id, title key, icon) in navigation order.
PAGES: tuple[tuple[str, str, str], ...] = (
    ("general", "forms.settings.tab_general", "settings"),
    ("output", "forms.settings.tab_output", "folder"),
    ("performance", "forms.settings.tab_performance", "sliders"),
    ("tools", "forms.settings.tab_tools", "package"),
    ("integration", "forms.settings.tab_integration", "layers"),
    ("advanced", "forms.settings.tab_advanced", "terminal"),
)
NAV_ICON_SIZE = 18


class SettingsDialog(FormsDialog):
    """Ctrl+, - the whole settings surface in one dialog."""

    title_key = "forms.settings.title"

    settingsApplied = Signal()
    integrationChanged = Signal(dict)
    integrationRemoveAllRequested = Signal()

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        self.setObjectName("settingsDialog")
        self._rows: list[tuple[OptionRow, str, str]] = []       # (row, title key, help key)
        self._cards: list[tuple[Card, str, str]] = []           # (card, title key, subtitle key)
        self._headers: dict[str, PageHeader] = {}
        self._installed: dict[str, bool] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        outer.addLayout(body, 1)

        self.nav = QListWidget(self)
        self.nav.setObjectName("settingsNav")
        self.nav.setIconSize(QSize(NAV_ICON_SIZE, NAV_ICON_SIZE))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setFixedWidth(space(52))
        self.nav.setSpacing(1)
        body.addWidget(self.nav)

        self.pages = QStackedWidget(self)
        self.pages.setObjectName("settingsPages")
        body.addWidget(self.pages, 1)

        self._build_general()
        self._build_output()
        self._build_performance()
        self._build_tools()
        self._build_integration()
        self._build_advanced()
        for page_id, _key, _icon in PAGES:
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, page_id)
            item.setSizeHint(QSize(0, space(10)))
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        theme.manager().changed.connect(self._refresh_nav_icons)
        self._refresh_nav_icons()

        footer = QWidget(self)
        footer.setObjectName("dialogFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(space(5), space(3), space(5), space(3))
        box = self.button_box(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
                              | QDialogButtonBox.StandardButton.Apply)
        apply_button = box.button(QDialogButtonBox.StandardButton.Apply)
        if apply_button is not None:
            apply_button.clicked.connect(self.apply)
        footer_layout.addWidget(box)
        outer.addWidget(footer)

        self.load()
        self.resize(940, 740)   # the Integration page fits without scrolling
        self.setMinimumSize(760, 520)
        self.retranslate()

    # ------------------------------------------------------------- building
    def _page(self, page_id: str) -> QVBoxLayout:
        """A scrolling page with its header; returns the layout the cards go into."""
        area, column = scroll_page(self.pages)
        area.setObjectName(f"settingsPage_{page_id}")
        area.widget().setContentsMargins(space(6), space(5), space(4), space(5))
        header = PageHeader(parent=area.widget())
        column.addWidget(header)
        self._headers[page_id] = header
        self.pages.addWidget(area)
        return column

    def _card(self, column: QVBoxLayout, title_key: str, subtitle_key: str = "", *, icon: str = "") -> Card:
        card = Card(" ", " " if subtitle_key else "", icon=icon)
        card.body.setSpacing(space(1))
        column.addWidget(card)
        self._cards.append((card, title_key, subtitle_key))
        return card

    def _row(self, card: Card, control: Any, title_key: str, help_key: str = "", *, wide: bool = False,
             icon: str = "", divider: bool = True) -> OptionRow:
        if divider and card.body.count():
            card.body.addWidget(Divider(card))
        row = OptionRow(control, card, wide=wide, icon=icon)
        card.body.addWidget(row)
        self._rows.append((row, title_key, help_key))
        return row

    @staticmethod
    def _combo_width(combo: QComboBox, chars: int = 22) -> QComboBox:
        combo.setMinimumWidth(combo.fontMetrics().averageCharWidth() * chars)
        return combo

    @staticmethod
    def _spin_width(spin: QSpinBox) -> QSpinBox:
        spin.setMinimumWidth(spin.fontMetrics().averageCharWidth() * 16)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        return spin

    def _build_general(self) -> None:
        column = self._page("general")
        card = self._card(column, "forms.settings.card_appearance", icon="sun")
        self.language = self._combo_width(QComboBox(card))
        for code in i18n.available_languages() or i18n.LANGUAGES:
            self.language.addItem(LANGUAGE_NAMES.get(code, code.upper()), userData=code)
        self.language.currentIndexChanged.connect(self._language_changed)
        self._row(card, self.language, "forms.settings.language", "forms.settings.language_help")
        self.theme = self._combo_width(QComboBox(card))
        for value, _key in THEMES:
            self.theme.addItem("", userData=value)
        self._row(card, self.theme, "forms.settings.theme", "forms.settings.theme_help")

        card = self._card(column, "forms.settings.card_done", icon="check-circle")
        self.sound = ToggleSwitch(parent=card)
        self.toast = ToggleSwitch(parent=card)
        self.taskbar = ToggleSwitch(parent=card)
        self._row(card, self.sound, "forms.settings.sound", "forms.settings.sound_help")
        self._row(card, self.toast, "forms.settings.toast", "forms.settings.toast_help")
        self._row(card, self.taskbar, "forms.settings.taskbar", "forms.settings.taskbar_help")

        card = self._card(column, "forms.settings.card_queue", icon="files")
        self.confirm_close = ToggleSwitch(parent=card)
        self.recurse = ToggleSwitch(parent=card)
        self.clear_done = ToggleSwitch(parent=card)
        self._row(card, self.confirm_close, "forms.settings.confirm_close", "forms.settings.confirm_close_help")
        self._row(card, self.recurse, "forms.settings.recurse", "forms.settings.recurse_help")
        self._row(card, self.clear_done, "forms.settings.clear_done", "forms.settings.clear_done_help")
        column.addStretch(1)

    def _build_output(self) -> None:
        column = self._page("output")
        card = self._card(column, "forms.settings.card_output", icon="open-folder")
        self.output = OutputPanel(card)
        self.output.set_heading_visible(False)     # the card already says what this is
        card.body.addWidget(self.output)
        card = self._card(column, "forms.settings.template_help", icon="info")
        self.template_help = QLabel(card)
        self.template_help.setWordWrap(True)
        self.template_help.setProperty("role", "muted")
        self.template_help.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.body.addWidget(self.template_help)
        column.addStretch(1)

    def _build_performance(self) -> None:
        column = self._page("performance")
        card = self._card(column, "forms.settings.card_parallel", icon="layers")
        self.cpu_workers = self._spin_width(QSpinBox(card))
        self.cpu_workers.setRange(0, 64)
        self._row(card, self.cpu_workers, "forms.settings.cpu_workers", "forms.settings.cpu_workers_help")
        self.media_workers = self._spin_width(QSpinBox(card))
        self.media_workers.setRange(1, 32)
        self._row(card, self.media_workers, "forms.settings.media_workers", "forms.settings.media_workers_help")

        card = self._card(column, "forms.settings.card_office", icon="presentation")
        self.office_timeout = self._spin_width(QSpinBox(card))
        self.office_timeout.setRange(30, 3600)
        self.office_timeout.setSuffix(" s")
        self._row(card, self.office_timeout, "forms.settings.office_timeout",
                  "forms.settings.office_timeout_help")
        self.office_idle = self._spin_width(QSpinBox(card))
        self.office_idle.setRange(0, 3600)
        self.office_idle.setSuffix(" s")
        self._row(card, self.office_idle, "forms.settings.office_idle", "forms.settings.office_idle_help")
        self.minimize_office = ToggleSwitch(parent=card)
        self._row(card, self.minimize_office, "forms.settings.minimize_office",
                  "forms.settings.minimize_office_help")

        card = self._card(column, "forms.settings.card_media", icon="video")
        self.hw_encoding = self._combo_width(QComboBox(card))
        for value, _key in HW_MODES:
            self.hw_encoding.addItem("", userData=value)
        self._row(card, self.hw_encoding, "forms.settings.hw_encoding", "forms.settings.hw_encoding_help")
        self.temp_dir = QLineEdit(card)
        self.temp_dir.setReadOnly(True)
        self.temp_dir.setVisible(False)          # kept for callers; the page shows the copyable path
        self.temp_path = PathField("", card)
        self._row(card, self.temp_path, "forms.settings.temp_dir", "forms.settings.temp_dir_help", wide=True)
        column.addStretch(1)

    def _build_tools(self) -> None:
        column = self._page("tools")
        backends = getattr(self.session, "backends", None)
        self.backends_table = None
        if backends is not None:
            card = self._card(column, "forms.settings.card_backends", "forms.settings.card_backends_help",
                              icon="package")
            self.backends_table = BackendsTable(backends, card, columns=1)
            card.body.addWidget(self.backends_table)
        card = self._card(column, "forms.settings.card_paths", icon="folder")
        self.ffmpeg_path = QLineEdit(card)
        self.soffice_path = QLineEdit(card)
        self._browse_buttons: list[QPushButton] = []
        for key, edit in (("forms.settings.ffmpeg_path", self.ffmpeg_path),
                          ("forms.settings.soffice_path", self.soffice_path)):
            row = QHBoxLayout()
            row.setSpacing(space(2))
            edit.setClearButtonEnabled(True)
            browse = button("", None, card, icon="open-folder")
            browse.clicked.connect(lambda _checked=False, target=edit: self._browse_into(target))
            self._browse_buttons.append(browse)
            row.addWidget(edit, 1)
            row.addWidget(browse)
            self._row(card, row, key, key + "_help", wide=True)
        column.addStretch(1)

    def _build_integration(self) -> None:
        column = self._page("integration")
        self.store_notice = Callout("warning", "", self.pages)
        column.addWidget(self.store_notice)
        card = self._card(column, "forms.settings.card_integration", "forms.settings.card_integration_help",
                          icon="monitor")
        self.integration_group = card
        self.integration_checks: dict[str, ToggleSwitch] = {}
        self.integration_status: dict[str, Pill] = {}
        for key, _label_key in ALL_INTEGRATION_KEYS:
            switch = ToggleSwitch(parent=card)
            switch.toggled.connect(self._integration_toggled)
            status = Pill("", "neutral", card)
            controls = QHBoxLayout()
            controls.setSpacing(space(3))
            controls.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)
            controls.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
            self._row(card, controls, _label_key, f"forms.settings.integration_{key}_help",
                      icon=INTEGRATION_ICONS.get(key, ""))
            switch.setAccessibleName(t(_label_key))
            self.integration_checks[key] = switch
            self.integration_status[key] = status
        actions = QHBoxLayout()
        actions.setContentsMargins(0, space(2), 0, 0)
        self.remove_all = button("", "danger", card, icon="trash")
        self.remove_all.clicked.connect(self.integrationRemoveAllRequested)
        self.integration_note = QLabel(card)
        self.integration_note.setProperty("role", "caption")
        self.integration_note.setWordWrap(True)
        actions.addWidget(self.integration_note, 1)
        actions.addWidget(self.remove_all, 0, Qt.AlignmentFlag.AlignTop)
        card.body.addWidget(Divider(card))
        card.body.addLayout(actions)
        self.pin_hint = Callout("info", "", self.pages)
        column.addWidget(self.pin_hint)
        column.addStretch(1)
        if paths.is_store_python():
            for check in self.integration_checks.values():
                check.setEnabled(False)
            self.remove_all.setEnabled(False)
        else:
            self.store_notice.setVisible(False)

    def _build_advanced(self) -> None:
        column = self._page("advanced")
        card = self._card(column, "forms.settings.card_diagnostics", icon="log")
        self.log_level = self._combo_width(QComboBox(card), 14)
        self.log_level.addItems(list(LOG_LEVELS))
        self._row(card, self.log_level, "forms.settings.log_level", "forms.settings.log_level_help")
        self.keep_temp = ToggleSwitch(parent=card)
        self._row(card, self.keep_temp, "forms.settings.keep_temp", "forms.settings.keep_temp_help")
        folders = QHBoxLayout()
        folders.setSpacing(space(2))
        self.open_config = button("", None, card, icon="open-folder")
        self.open_config.clicked.connect(lambda: self.reveal(paths.config_dir()))
        self.open_logs = button("", None, card, icon="log")
        self.open_logs.clicked.connect(lambda: self.reveal(paths.logs_dir()))
        folders.addWidget(self.open_config)
        folders.addWidget(self.open_logs)
        folders.addStretch(1)
        self._row(card, folders, "forms.settings.folders", "forms.settings.folders_help", wide=True)

        card = self._card(column, "forms.settings.card_presets", icon="star")
        presets = QHBoxLayout()
        presets.setSpacing(space(2))
        self.export_presets = button("", None, card, icon="upload")
        self.export_presets.clicked.connect(self._export_preset)
        self.import_presets = button("", None, card, icon="download")
        self.import_presets.clicked.connect(self._import_preset)
        presets.addWidget(self.export_presets)
        presets.addWidget(self.import_presets)
        presets.addStretch(1)
        self._row(card, presets, "forms.settings.presets_transfer", "forms.settings.presets_transfer_help",
                  wide=True)

        card = self._card(column, "forms.settings.card_reset", icon="retry")
        self.portable = Pill("", "neutral", card)
        self._row(card, self.portable, "forms.settings.portable", "forms.settings.portable_help")
        self.reset_button = button("", "danger", card, icon="retry")
        self.reset_button.clicked.connect(self.reset_settings)
        self._row(card, self.reset_button, "forms.settings.reset", "forms.settings.reset_help")
        column.addStretch(1)

    def _refresh_nav_icons(self) -> None:
        """Line icons for the navigation, muted normally and accent when selected (re-tinted per theme)."""
        manager = theme.manager()
        for row, (_page_id, _key, icon_name) in enumerate(PAGES):
            item = self.nav.item(row)
            if item is None:
                continue
            icon = QIcon()
            ratio = self.devicePixelRatioF() or 1.0
            icon.addPixmap(manager.pixmap(icon_name, "muted", NAV_ICON_SIZE, ratio), QIcon.Mode.Normal)
            icon.addPixmap(manager.pixmap(icon_name, "accent", NAV_ICON_SIZE, ratio), QIcon.Mode.Selected)
            item.setIcon(icon)

    def show_page(self, page_id: str) -> None:
        """Select a page by id (``"integration"`` ...)."""
        for row, (pid, _key, _icon) in enumerate(PAGES):
            if pid == page_id:
                self.nav.setCurrentRow(row)
                return

    def page_ids(self) -> list[str]:
        return [pid for pid, _key, _icon in PAGES]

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
        self.temp_path.set_path(self.temp_dir.text())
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
        """Pre-fill the Integration page from ``integration.json`` (the shell reads that file).

        *state* is what is installed right now, so it is also what the status pills report.
        """
        self._installed = {key: bool(state.get(key)) for key in self.integration_checks}
        for key, check in self.integration_checks.items():
            check.blockSignals(True)
            try:
                check.setChecked(self._installed[key])
            finally:
                check.blockSignals(False)
            check._set_offset(1.0 if check.isChecked() else 0.0)
        self._update_integration_status()

    def _integration_toggled(self, _checked: bool) -> None:
        self._update_integration_status()
        self.integrationChanged.emit(self.integration())

    def _update_integration_status(self) -> None:
        """"Kurulu" / "Kurulu değil", or what Apply will do when the switch differs from the system."""
        pending = False
        for key, pill in self.integration_status.items():
            installed = self._installed.get(key, False)
            wanted = self.integration_checks[key].isChecked()
            if wanted == installed:
                state, text_key = ("success", "forms.settings.integration_installed") if installed else (
                    "neutral", "forms.settings.integration_not_installed")
            else:
                pending = True
                state, text_key = ("accent", "forms.settings.integration_will_install") if wanted else (
                    "warning", "forms.settings.integration_will_remove")
            pill.set_state(state, t(text_key))
        self.integration_note.setText(t("forms.settings.integration_pending" if pending
                                        else "forms.settings.integration_note"))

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
    def row_title(self, control: QWidget) -> str:
        """The title of the option row that holds *control* (handy for tests and accessibility)."""
        for row, _title, _help in self._rows:
            if row.isAncestorOf(control):
                return row.title_label.text()
        return ""

    def retranslate(self) -> None:
        super().retranslate()
        for row, (page_id, key, _icon) in enumerate(PAGES):
            item = self.nav.item(row)
            if item is not None:
                item.setText(t(key))
            self._headers[page_id].set_texts(t(key), t(f"forms.settings.page_{page_id}_desc"))
        for card, title_key, subtitle_key in self._cards:
            if card.header is not None:
                card.header.set_title(t(title_key))
                card.header.set_subtitle(t(subtitle_key) if subtitle_key else "")
        for row, title_key, help_key in self._rows:
            row.set_texts(t(title_key), t(help_key) if help_key else "")
        for index, (_value, key) in enumerate(THEMES):
            self.theme.setItemText(index, t(key))
        for index, (_value, key) in enumerate(HW_MODES):
            self.hw_encoding.setItemText(index, t(key))
        self.cpu_workers.setSpecialValueText(t("forms.settings.workers_auto_short"))
        self.template_help.setText(t("forms.output.name_help"))
        for key, label_key in ALL_INTEGRATION_KEYS:
            self.integration_checks[key].setAccessibleName(t(label_key))
        self._update_integration_status()
        self.remove_all.setText(t("forms.settings.integration_remove_all"))
        self.store_notice.setText(t("integration.store_python_notice"))
        self.pin_hint.setText(t("forms.settings.pin_hint", name=APP_NAME))
        self.open_config.setText(t("forms.settings.open_config"))
        self.open_logs.setText(t("forms.settings.open_logs"))
        self.export_presets.setText(t("forms.settings.export_presets"))
        self.import_presets.setText(t("forms.settings.import_presets"))
        self.reset_button.setText(t("forms.settings.reset"))
        for browse in self._browse_buttons:
            browse.setText(t("forms.browse"))
        portable = paths.is_portable()
        self.portable.set_state("accent" if portable else "neutral", t("forms.yes") if portable else t("forms.no"))
        self.temp_path.retranslate()
        self.output.retranslate()
        if self.backends_table is not None:
            self.backends_table.retranslate()


__all__ = ["ALL_INTEGRATION_KEYS", "HW_MODES", "LOG_LEVELS", "PAGES", "THEMES", "SettingsDialog"]
