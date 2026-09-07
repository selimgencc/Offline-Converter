"""First-run dialog: language, Windows integration and the pin-to-taskbar hint (Section 6.6).

The dialog only *collects* choices - it never writes to the registry or creates a shortcut.
:meth:`FirstRunDialog.open` returns ``{"language": ..., "integration": {...}}`` and the shell hands
that to ``gui.integration``; on a Store Python installation the integration block is disabled and
the store notice from the base catalog is shown instead.
"""
from __future__ import annotations

import logging
from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from offconv import APP_NAME, i18n, paths
from offconv.gui.dialogs._base import FormsDialog
from offconv.i18n import t

log = logging.getLogger("offconv.gui.first_run")

# Integration switches offered on first run (``gui.integration`` owns the keys).
INTEGRATION_KEYS: tuple[tuple[str, str], ...] = (
    ("start_menu", "forms.settings.integration_start_menu"),
    ("desktop", "forms.settings.integration_desktop"),
    ("send_to", "forms.settings.integration_send_to"),
    ("context_menu", "forms.settings.integration_context_menu"),
)
DEFAULT_ON: frozenset[str] = frozenset({"start_menu", "send_to"})


class FirstRunDialog(FormsDialog):
    """``FirstRunDialog.open(parent, session)`` -> ``{"language", "integration"}`` or ``None``."""

    title_key = "forms.first_run.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        layout = QVBoxLayout(self)

        self._intro = QLabel(self)
        self._intro.setWordWrap(True)
        layout.addWidget(self._intro)

        form = QFormLayout()
        self._language = QComboBox(self)
        for code in i18n.available_languages() or i18n.LANGUAGES:
            self._language.addItem(code.upper(), userData=code)
        settings = getattr(session, "settings", None)
        current = self._language.findData(getattr(settings, "language", i18n.get_language()))
        self._language.setCurrentIndex(max(0, current))
        self._language.currentIndexChanged.connect(self._language_changed)
        self._language_label = QLabel(self)
        form.addRow(self._language_label, self._language)
        layout.addLayout(form)

        self._group = QGroupBox(self)
        group_layout = QVBoxLayout(self._group)
        self._checks: dict[str, QCheckBox] = {}
        for key, _label_key in INTEGRATION_KEYS:
            check = QCheckBox(self._group)
            check.setChecked(key in DEFAULT_ON)
            group_layout.addWidget(check)
            self._checks[key] = check
        self._store_notice = QLabel(self._group)
        self._store_notice.setWordWrap(True)
        group_layout.addWidget(self._store_notice)
        layout.addWidget(self._group)

        self._pin_hint = QLabel(self)
        self._pin_hint.setWordWrap(True)
        layout.addWidget(self._pin_hint)
        layout.addStretch(1)
        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Ok
                                         | QDialogButtonBox.StandardButton.Cancel))

        self._apply_store_python()
        self.retranslate()

    # ---------------------------------------------------------------- values
    def _apply_store_python(self) -> None:
        """Store Python cannot write shortcuts or registry keys, so the switches are disabled."""
        store = paths.is_store_python()
        self._store_notice.setVisible(store)
        for check in self._checks.values():
            check.setEnabled(not store)
            if store:
                check.setChecked(False)

    def language(self) -> str:
        return str(self._language.currentData() or i18n.get_language())

    def integration(self) -> dict[str, bool]:
        return {key: bool(check.isChecked()) for key, check in self._checks.items()}

    def result_value(self) -> dict[str, Any]:
        return {"language": self.language(), "integration": self.integration()}

    def _language_changed(self, _index: int) -> None:
        """The language applies live, exactly like the setting in the Settings dialog."""
        i18n.set_language(self.language())
        self.retranslate()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        self._intro.setText(t("forms.first_run.intro"))
        self._language_label.setText(t("forms.first_run.language"))
        self._group.setTitle(t("forms.first_run.integration"))
        for key, label_key in INTEGRATION_KEYS:
            self._checks[key].setText(t(label_key))
        self._store_notice.setText(t("integration.store_python_notice"))
        self._pin_hint.setText(t("forms.settings.pin_hint", name=APP_NAME))
        button = getattr(self, "_box", None)
        if button is not None:
            ok = button.button(QDialogButtonBox.StandardButton.Ok)
            if ok is not None:
                ok.setText(t("forms.first_run.start"))
