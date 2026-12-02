"""About dialog: version, licence and the third-party components (Section 6.6).

The project page is rendered as a link, never fetched: the application has no network code at all,
and the link only hands the URL to the browser when the user clicks it.
"""
from __future__ import annotations

import logging
import platform
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from offconv import APP_NAME, __version__
from offconv.core.backends import BackendRegistry
from offconv.gui.dialogs._base import FormsDialog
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
        layout = QVBoxLayout(self)

        self._title = QLabel(self)
        font = self._title.font()
        font.setBold(True)
        self._title.setFont(font)
        layout.addWidget(self._title)

        self._environment = QLabel(self)
        self._environment.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._environment)

        self._license = QLabel(self)
        self._license.setWordWrap(True)
        layout.addWidget(self._license)

        self._third_party_label = QLabel(self)
        layout.addWidget(self._third_party_label)
        self._third_party = QPlainTextEdit(self)
        self._third_party.setReadOnly(True)
        self._third_party.setPlainText("\n".join(f"{name} - {licence}" for name, licence in THIRD_PARTY))
        self._third_party.setMaximumHeight(self.fontMetrics().height() * 12)
        layout.addWidget(self._third_party)

        self._link = QLabel(self)
        self._link.setOpenExternalLinks(True)
        self._link.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self._link)

        self._offline_note = QLabel(self)
        self._offline_note.setWordWrap(True)
        self._offline_note.setEnabled(False)
        layout.addWidget(self._offline_note)

        layout.addWidget(self.button_box(QDialogButtonBox.StandardButton.Close))
        self.retranslate()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        super().retranslate()
        self._title.setText(APP_NAME)
        backends = getattr(self.session, "backends", None)
        self._environment.setText("\n".join(environment_lines(backends)))
        self._license.setText(t("forms.about.license"))
        self._third_party_label.setText(t("forms.about.third_party"))
        self._link.setText(f'<a href="{PROJECT_URL}">{t("forms.about.site")}</a>')
        self._offline_note.setText(t("forms.about.offline_note"))
        self.setWindowTitle(t("forms.about.title") + " - " + t("forms.about.version", version=__version__))
