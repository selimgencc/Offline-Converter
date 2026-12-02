"""First-run dialog: a welcome screen with language, Windows integration and the pin hint (Section 6.6).

The dialog only *collects* choices - it never writes to the registry or creates a shortcut.
:meth:`FirstRunDialog.open` returns ``{"language": ..., "integration": {...}}`` and the shell hands
that to ``gui.integration``; on a Store Python installation the integration switches are disabled
and the store notice from the base catalog is shown instead.

Layout (UI_REFRESH 5.3): app mark, "Offline Converter'a hoş geldiniz", one line on offline privacy,
the language as two big buttons, the integration items as switch rows with a one-line explanation,
and a primary "Başla".
"""
from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from offconv import APP_NAME, i18n, paths
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import (
    LANGUAGE_NAMES,
    Callout,
    ChoiceButtons,
    OptionRow,
    fitted_height,
    setup_layout,
)
from offconv.gui.widgets.ui_kit import Card, Divider, ToggleSwitch, label, set_variant, space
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
FIRST_RUN_ICONS: dict[str, str] = {"start_menu": "app", "desktop": "monitor", "send_to": "arrow-right",
                                   "context_menu": "more"}


class FirstRunDialog(FormsDialog):
    """``FirstRunDialog.open(parent, session)`` -> ``{"language", "integration"}`` or ``None``."""

    title_key = "forms.first_run.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        self.setObjectName("firstRunDialog")
        layout = setup_layout(QVBoxLayout(self), (space(8), space(7), space(8), space(5)), space(4))

        # --- welcome
        hero = QHBoxLayout()
        hero.setSpacing(space(4))
        self._mark = QLabel(self)
        self._mark.setObjectName("appMark")
        self._mark.setFixedSize(space(14), space(14))
        self._mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.set_icon(self._mark, "app", "accent_text", 32)
        hero.addWidget(self._mark, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(space(1))
        self._welcome = label("", "display", self, wrap=True)
        self._intro = label("", "muted", self, wrap=True)
        words.addWidget(self._welcome)
        words.addWidget(self._intro)
        hero.addLayout(words, 1)
        layout.addLayout(hero)

        # --- language
        self._language_label = label("", "section", self)
        layout.addWidget(self._language_label)
        self._language = ChoiceButtons(self)
        for code in i18n.available_languages() or i18n.LANGUAGES:
            self._language.addItem(LANGUAGE_NAMES.get(code, code.upper()), userData=code)
        settings = getattr(session, "settings", None)
        current = self._language.findData(getattr(settings, "language", i18n.get_language()))
        self._language.setCurrentIndex(max(0, current))
        self._language.currentIndexChanged.connect(self._language_changed)
        layout.addWidget(self._language)

        # --- integration
        self._group = Card(" ", " ", self, icon="monitor")
        self._group.body.setSpacing(space(1))
        self._checks: dict[str, ToggleSwitch] = {}
        self._rows: dict[str, OptionRow] = {}
        for index, (key, _label_key) in enumerate(INTEGRATION_KEYS):
            if index:
                self._group.body.addWidget(Divider(self._group))
            check = ToggleSwitch(parent=self._group, checked=key in DEFAULT_ON)
            row = OptionRow(check, self._group, icon=FIRST_RUN_ICONS.get(key, ""))
            self._group.body.addWidget(row)
            self._checks[key] = check
            self._rows[key] = row
        self._store_notice = Callout("warning", "", self._group)
        self._group.body.addWidget(self._store_notice)
        layout.addWidget(self._group)

        self._pin_hint = Callout("info", "", self)
        layout.addWidget(self._pin_hint)
        layout.addStretch(1)

        box = self.button_box(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok = box.button(QDialogButtonBox.StandardButton.Ok)
        if ok is not None:
            set_variant(ok, "primary", "large")
            theme.set_icon(ok, "arrow-right", "accent_text", 18)
            ok.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel is not None:
            set_variant(cancel, "ghost")
        layout.addWidget(box)

        self._apply_store_python()
        self.setMinimumWidth(560)
        self.retranslate()
        self.resize(660, fitted_height(self, 660))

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
        self._welcome.setText(t("forms.first_run.welcome", name=APP_NAME))
        self._intro.setText(t("forms.first_run.intro"))
        self._language_label.setText(t("forms.first_run.language"))
        if self._group.header is not None:
            self._group.header.set_title(t("forms.first_run.integration"))
            self._group.header.set_subtitle(t("forms.first_run.integration_help"))
        for key, label_key in INTEGRATION_KEYS:
            self._rows[key].set_texts(t(label_key), t(f"forms.settings.integration_{key}_help"))
            self._checks[key].setAccessibleName(t(label_key))
        self._store_notice.setText(t("integration.store_python_notice"))
        self._pin_hint.setText(t("forms.settings.pin_hint", name=APP_NAME))
        box = getattr(self, "_box", None)
        if box is not None:
            ok = box.button(QDialogButtonBox.StandardButton.Ok)
            if ok is not None:
                ok.setText(t("forms.first_run.start"))
            cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
            if cancel is not None:
                cancel.setText(t("forms.first_run.later"))
