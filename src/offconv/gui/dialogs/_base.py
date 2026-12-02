"""Shared plumbing for the gui-forms dialogs (Section 6.6).

Every dialog of this package is a :class:`QDialog` with a ``open(parent, session, **kw)`` class
method and a ``retranslate()``.  ``open`` builds the dialog, runs it modally and returns whatever
:meth:`FormsDialog.result_value` yields on accept (``None`` on reject), so callers never have to
know how the dialog was constructed.

Note that ``open`` deliberately shadows ``QDialog.open``: the widget contract of this project names
it, and no dialog here uses Qt's window-modal ``open()`` slot.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QWidget

from offconv.gui.widgets.ui_kit import set_variant
from offconv.i18n import t

if TYPE_CHECKING:
    from offconv.core.session import Session

log = logging.getLogger("offconv.gui.dialogs")


class FormsDialog(QDialog):
    """Base of every dialog in this package."""

    title_key: str = ""

    def __init__(self, parent: QWidget | None = None, session: Session | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.setModal(True)
        self.setSizeGripEnabled(True)

    # ------------------------------------------------------------- lifecycle
    @classmethod
    def open(cls, parent: QWidget | None, session: Session | None = None, **kw: Any) -> Any:
        """Build, run modally and return :meth:`result_value` (``None`` when rejected)."""
        dialog = cls(parent, session, **kw)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            return dialog.result_value() if accepted else None
        finally:
            dialog.deleteLater()

    def result_value(self) -> Any:
        """What :meth:`open` returns when the dialog was accepted."""
        return True

    # ---------------------------------------------------------------- helpers
    def button_box(self, buttons: QDialogButtonBox.StandardButton) -> QDialogButtonBox:
        """A button box wired to accept/reject; :meth:`retranslate_buttons` names the buttons."""
        box = QDialogButtonBox(buttons, self)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        # The accepting button is the dialog's main action: give it the primary look.
        for standard in (QDialogButtonBox.StandardButton.Ok, QDialogButtonBox.StandardButton.Save):
            main = box.button(standard)
            if main is not None:
                set_variant(main, "primary")
                main.setDefault(True)
        self._box = box
        return box

    def retranslate_buttons(self) -> None:
        """Qt ships no Turkish translation here, so the standard buttons get our own strings."""
        box = getattr(self, "_box", None)
        if box is None:
            return
        labels = {
            QDialogButtonBox.StandardButton.Ok: "forms.ok",
            QDialogButtonBox.StandardButton.Cancel: "forms.cancel",
            QDialogButtonBox.StandardButton.Close: "forms.close",
            QDialogButtonBox.StandardButton.Apply: "forms.apply",
            QDialogButtonBox.StandardButton.Save: "forms.save",
        }
        for standard, key in labels.items():
            button = box.button(standard)
            if button is not None:
                button.setText(t(key))

    def retranslate(self) -> None:
        """Re-apply every user-visible string (the language switch calls this on open windows)."""
        if self.title_key:
            self.setWindowTitle(t(self.title_key))
        self.retranslate_buttons()

    # ------------------------------------------------------------ small acts
    @staticmethod
    def copy_text(text: str) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)

    @staticmethod
    def reveal(path: Path | str) -> None:
        """Open a file or folder with the shell (never called from the tests)."""
        target = Path(path)
        folder = target if target.is_dir() else target.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
