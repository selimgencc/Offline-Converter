"""About dialog: version, licence and the third-party components (Section 6.6).

The project page is rendered as a link, never fetched: the application has no network code at all,
and the link only hands the URL to the browser when the user clicks it.
"""
from __future__ import annotations

import logging
import platform
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from offconv import APP_NAME, __version__
from offconv.core.backends import BackendRegistry
from offconv.gui import theme
from offconv.gui.dialogs._base import FormsDialog
from offconv.gui.dialogs._kit import Callout, button, fitted_height, setup_layout
from offconv.gui.widgets.ui_kit import Card, Pill, label, space, style_table
from offconv.i18n import t

log = logging.getLogger("offconv.gui.about")

PROJECT_URL = "https://github.com/selimgencc/Offline-Converter"

# Name -> licence of everything shipped with the application (AGPL obliges us to name them).
THIRD_PARTY: tuple[tuple[str, str], ...] = (
    ("PySide6-Essentials (Qt 6)", "LGPL-3.0"),
    ("PyMuPDF", "AGPL-3.0"),
    ("Pillow", "MIT-CMU"),
    ("pillow-heif / libheif", "BSD-3-Clause / LGPL-3.0"),
    ("ffmpeg (external)", "LGPL-2.1 / GPL-2.0"),
    ("comtypes, pywin32", "MIT / PSF"),
    ("python-docx, python-pptx, openpyxl, xlrd", "MIT / BSD-3-Clause"),
    ("mammoth, striprtf, markdown-it-py, markdownify", "BSD-2-Clause / MIT"),
    ("PyYAML, xmltodict, tomli-w, charset-normalizer", "MIT"),
    ("py7zr, fontTools, brotli, pysubs2, Pygments", "LGPL-2.1 / MIT / BSD-3-Clause"),
    ("Lucide icons", "ISC"),
)


def environment_lines(backends: BackendRegistry | None = None) -> list[str]:
    """Version block shown under the title (and handy in a bug report)."""
    lines = [f"{APP_NAME} {__version__}",
             f"Python {sys.version.split()[0]} - {platform.system()} {platform.release()}"]
    if backends is not None:
        for backend_id, result in sorted(backends.all_status().items()):
            if result.available and result.version:
                lines.append(f"{backends.label(backend_id)} {result.version}")
    return lines


class AboutDialog(FormsDialog):
    """Version, licences and the (never fetched) project link."""

    title_key = "forms.about.title"

    def __init__(self, parent: QWidget | None = None, session=None) -> None:
        super().__init__(parent, session)
        layout = setup_layout(QVBoxLayout(self))

        # --- identity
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
        self._title = label("", "display", self)
        words.addWidget(self._title)
        badges = QHBoxLayout()
        badges.setSpacing(space(2))
        self._version = Pill("", "accent", self)
        self._licence_pill = Pill("AGPL-3.0", "neutral", self)
        self._offline_pill = Pill("", "success", self)
        for pill in (self._version, self._licence_pill, self._offline_pill):
            badges.addWidget(pill)
        badges.addStretch(1)
        words.addLayout(badges)
        self._license = label("", "muted", self, wrap=True)
        words.addWidget(self._license)
        hero.addLayout(words, 1)
        layout.addLayout(hero)

        # --- environment
        environment = Card(" ", "", self, icon="monitor", padding=space(4))
        self._environment_card = environment
        self._environment = label("", None, environment)
        self._environment.setObjectName("monoText")
        self._environment.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        environment.body.addWidget(self._environment)
        self._copy_environment = button("", "ghost", environment, icon="copy")
        self._copy_environment.clicked.connect(lambda: self.copy_text(self._environment.text()))
        if environment.header is not None:
            environment.header.add_action(self._copy_environment)
        layout.addWidget(environment)

        # --- third-party components
        components = Card(" ", "", self, icon="package", padding=space(4))
        self._components_card = components
        self._third_party_label = components.header.title_label if components.header else QLabel(self)
        self._third_party = QTableWidget(len(THIRD_PARTY), 2, components)
        self._third_party.setObjectName("thirdPartyTable")
        self._third_party.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._third_party.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._third_party.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        style_table(self._third_party, 30)
        self._third_party.horizontalHeader().setVisible(False)
        self._third_party.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._third_party.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        for row, (name, licence) in enumerate(THIRD_PARTY):
            self._third_party.setItem(row, 0, QTableWidgetItem(name))
            item = QTableWidgetItem(licence)
            item.setForeground(theme.color("muted"))
            self._third_party.setItem(row, 1, item)
        self._third_party.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._third_party.setFixedHeight(30 * len(THIRD_PARTY) + 2)
        components.body.addWidget(self._third_party)
        components.expand_body()
        layout.addWidget(components, 1)

        # --- link and the offline promise
        self._offline_note = Callout("success", "", self)
        layout.addWidget(self._offline_note)
        self._link = QLabel(self)
        self._link.setOpenExternalLinks(True)
        self._link.setTextFormat(Qt.TextFormat.RichText)
        box = self.button_box(QDialogButtonBox.StandardButton.Close)
        footer = QHBoxLayout()
        footer.addWidget(self._link)
        footer.addStretch(1)
        footer.addWidget(box)
        layout.addLayout(footer)

        self.retranslate()
        self.resize(680, fitted_height(self, 680))

    def third_party_text(self) -> str:
        """The component list as plain text, one ``name - licence`` per line."""
        return "\n".join(f"{name} - {licence}" for name, licence in THIRD_PARTY)

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        self._title.setText(APP_NAME)
        self._version.setText(t("forms.about.version", version=__version__))
        self._offline_pill.setText(t("forms.about.offline_pill"))
        backends = getattr(self.session, "backends", None)
        self._environment.setText("\n".join(environment_lines(backends)))
        if self._environment_card.header is not None:
            self._environment_card.header.set_title(t("forms.about.environment"))
        self._copy_environment.setText(t("forms.copy"))
        self._license.setText(t("forms.about.license"))
        self._third_party_label.setText(t("forms.about.third_party"))
        accent = theme.color("accent").name()
        self._link.setText(f'<a href="{PROJECT_URL}" style="color:{accent}; text-decoration:none">'
                           f'{t("forms.about.site")} ↗</a>')
        self._link.setToolTip(PROJECT_URL)
        self._offline_note.setText(t("forms.about.offline_note"))
        self.setWindowTitle(t("forms.about.title") + " - " + t("forms.about.version", version=__version__))
