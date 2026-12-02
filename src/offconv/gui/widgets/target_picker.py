"""Searchable target picker with the three sections of Section 6.3.

The combo lists "Önerilen" (what ``registry.suggest`` returned), then "Tümü" grouped by category,
then "Kullanılamaz": entries whose route misses a backend stay in the list but are greyed and carry
the reason in their tooltip.  Choosing one of those does not change the target - it emits
:attr:`TargetPicker.unavailableClicked` so the shell can open the Backends dialog.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QPalette, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QComboBox, QCompleter, QHBoxLayout, QStyle, QWidget

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER
from offconv.core.routes import TargetInfo
from offconv.gui import theme
from offconv.i18n import has_key, t

log = logging.getLogger("offconv.gui.target_picker")

_ROLE_KIND = Qt.ItemDataRole.UserRole + 1        # "header" | "entry"
_ROLE_INDEX = Qt.ItemDataRole.UserRole + 2       # index into the picker's target list

KIND_HEADER = "header"
KIND_ENTRY = "entry"


def unavailable_reason(info: TargetInfo) -> str:
    """"needs Microsoft Word, ffmpeg" - the tooltip of a greyed row."""
    if info.available or not info.missing_backends:
        return ""
    names = ", ".join(t(f"backend.label.{bid}") for bid in info.missing_backends)
    return t("forms.picker.needs", backends=names)


def entry_text(info: TargetInfo) -> str:
    """The row text: ``"MP4 · yeniden paketle (hızlı)"``, ``"PDF - küçült"``.

    ``TargetInfo.label`` is the capability's own label whenever the converter defines one, and those
    describe the *action* ("Sesi çıkar", "Yeniden kodla") - a dozen targets share the very same
    label.  The format is therefore put in front unless the label already names it.
    """
    label = info.label
    tag = info.target.upper()
    if info.target.lower() in label.lower():
        return label
    return f"{tag} · {label}"


def entry_texts(targets: Sequence[TargetInfo]) -> list[str]:
    """:func:`entry_text` for every target, with the (rare) remaining duplicates disambiguated."""
    texts = [entry_text(info) for info in targets]
    seen: dict[str, int] = {}
    for text in texts:
        seen[text] = seen.get(text, 0) + 1
    return [f"{text} [{info.op}]" if seen[text] > 1 and info.op else text
            for text, info in zip(texts, targets, strict=True)]


def short_text(info: TargetInfo) -> str:
    """The *closed* combo caption: ``"PDF"``, ``"MP4 · yeniden paketle (hızlı)"``.

    :func:`entry_text` falls back to the capability's own label, and those describe the whole
    conversion ("PDF - slayt, dinleyici notu veya not sayfası", 43 characters).  A group header
    combo is ~250 px wide, so that label is guaranteed to be cut off mid-word; the description
    belongs in the dropdown row and in the tooltip, and the closed combo shows the format only
    (plus the operation, which is what actually distinguishes two rows of the same format).
    """
    tag = info.target.upper()
    if not info.op:
        return tag
    key = f"op.{info.op}"
    return f"{tag} · {t(key) if has_key(key) or has_key(key, 'en') else info.op}"


def target_tooltip(info: TargetInfo) -> str:
    """Full name, route, fidelity and (when it applies) why the target cannot be used."""
    lines = [entry_text(info),
             t("forms.picker.route", route=info.route.describe()),
             t("forms.picker.fidelity", fidelity=t(info.fidelity.label_key))]
    reason = unavailable_reason(info)
    if reason:
        lines.append(reason)
    return "\n".join(lines)


class TargetPicker(QWidget):
    """Editable combo over a list of :class:`~offconv.core.routes.TargetInfo`."""

    targetChanged = Signal(str, object)          # target id, op or None
    unavailableClicked = Signal(str)             # target id of the greyed row that was chosen

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._targets: list[TargetInfo] = []
        self._texts: list[str] = []               # display text per target, duplicates resolved
        self._rows: dict[int, int] = {}           # combo row -> index into _targets
        self._suggested: list[tuple[str, str | None]] = []
        self._current: tuple[str, str | None] | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._combo = QComboBox(self)
        self._combo.setEditable(True)
        self._combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._combo.setModel(QStandardItemModel(self._combo))
        # The closed combo only ever shows ``short_text`` ("PDF"), so it must not size itself to
        # the longest row - that is what stretched the group header combo to 265 px and clipped it.
        self._combo.setMinimumContentsLength(14)
        self._combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        completer = QCompleter(self._combo.model(), self._combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._combo.setCompleter(completer)
        self._combo.activated.connect(self._activated)
        edit = self._combo.lineEdit()
        if edit is not None:
            edit.editingFinished.connect(self._editing_finished)
        layout.addWidget(self._combo, 1)
        self.retranslate()

    # ---------------------------------------------------------------- widget
    @property
    def combo(self) -> QComboBox:
        """The underlying combo (the shell embeds it in the group header)."""
        return self._combo

    # ----------------------------------------------------------------- model
    def set_targets(self, targets: Sequence[TargetInfo], current: tuple[str, str | None] | None = None, *,
                    suggested: Iterable[tuple[str, str | None]] | None = None) -> None:
        """Fill the picker.

        *suggested* names the ``(target, op)`` keys of the "Önerilen" section (what
        ``registry.suggest`` returned for the group); everything else lands under "Tümü" or,
        when its route misses a backend, under "Kullanılamaz".
        """
        self._targets = list(targets)
        self._suggested = [tuple(key) for key in (suggested or ())]   # type: ignore[misc]
        self._rebuild()
        self.set_current(current if current is not None else self._first_available())

    def _first_available(self) -> tuple[str, str | None] | None:
        """The first suggestion that works, else the first working target, else nothing."""
        by_key = {info.key: info for info in self._targets}
        for key in self._suggested:
            info = by_key.get(key)
            if info is not None and info.available:
                return info.key
        for info in self._targets:
            if info.available:
                return info.key
        return self._targets[0].key if self._targets else None

    def _rebuild(self) -> None:
        model: QStandardItemModel = self._combo.model()
        self._combo.blockSignals(True)
        try:
            model.clear()
            self._rows.clear()
            self._texts = entry_texts(self._targets)
            by_key = {info.key: index for index, info in enumerate(self._targets)}
            suggested = [key for key in self._suggested if key in by_key and self._targets[by_key[key]].available]
            used = set(suggested)

            if suggested:
                self._add_header(t("forms.picker.recommended"))
                for key in suggested:
                    self._add_entry(by_key[key])

            available = [i for i, info in enumerate(self._targets) if info.available and info.key not in used]
            if available:
                self._add_header(t("forms.picker.all"))
                for category in CATEGORY_ORDER:
                    members = [i for i in available if _category_of(self._targets[i].target) is category]
                    if not members:
                        continue
                    if len(CATEGORY_ORDER) > 1:
                        self._add_header("  " + t(category.label_key), sub=True)
                    for index in members:
                        self._add_entry(index)
                for index in available:
                    if _category_of(self._targets[index].target) is None:
                        self._add_entry(index)

            missing = [i for i, info in enumerate(self._targets) if not info.available]
            if missing:
                self._add_header(t("forms.picker.unavailable"))
                for index in missing:
                    self._add_entry(index, greyed=True)
        finally:
            self._combo.blockSignals(False)
        self._widen_popup()

    def _widen_popup(self) -> None:
        """The dropdown carries the long descriptions, so it must not inherit the combo's width."""
        view = self._combo.view()
        if view is None or not self._texts:
            return
        metrics = view.fontMetrics()
        widest = max(metrics.horizontalAdvance(text) for text in self._texts)
        frame = 2 * view.frameWidth() + self._combo.style().pixelMetric(
            QStyle.PixelMetric.PM_ScrollBarExtent)
        view.setMinimumWidth(min(widest + frame + 12, 640))

    def _add_header(self, text: str, *, sub: bool = False) -> None:
        model: QStandardItemModel = self._combo.model()
        item = QStandardItem(text)
        item.setData(KIND_HEADER, _ROLE_KIND)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = item.font()
        font.setBold(not sub)
        item.setFont(font)
        model.appendRow(item)

    def _add_entry(self, index: int, *, greyed: bool = False) -> None:
        model: QStandardItemModel = self._combo.model()
        info = self._targets[index]
        item = QStandardItem(self._texts[index])
        item.setData(KIND_ENTRY, _ROLE_KIND)
        item.setData(index, _ROLE_INDEX)
        item.setToolTip(target_tooltip(info))
        item.setIcon(theme.file_badge_icon(info.target, 16))
        if greyed:
            item.setForeground(QBrush(self.palette().color(QPalette.ColorGroup.Disabled,
                                                           QPalette.ColorRole.Text)))
        model.appendRow(item)
        self._rows[model.rowCount() - 1] = index

    # --------------------------------------------------------------- current
    def current(self) -> tuple[str, str | None] | None:
        """The selected ``(target, op)``, or ``None`` when the picker is empty."""
        return self._current

    def current_info(self) -> TargetInfo | None:
        for info in self._targets:
            if info.key == self._current:
                return info
        return None

    def set_current(self, key: tuple[str, str | None] | None, *, notify: bool = False) -> None:
        """Select *key* without emitting ``targetChanged`` (unless *notify*)."""
        row = self._row_of(key) if key is not None else -1
        self._current = key if row >= 0 else None
        info = self.current_info()
        self._combo.blockSignals(True)
        try:
            self._combo.setCurrentIndex(row)
            edit = self._combo.lineEdit()
            if edit is not None:
                # The closed combo shows the short caption; the row keeps the long one.
                edit.setText(short_text(info) if info is not None else "")
                edit.setCursorPosition(0)
        finally:
            self._combo.blockSignals(False)
        self._combo.setToolTip(target_tooltip(info) if info is not None
                               else t("forms.picker.search"))
        if notify and self._current is not None:
            self.targetChanged.emit(self._current[0], self._current[1])

    def _row_of(self, key: tuple[str, str | None]) -> int:
        for row, index in self._rows.items():
            if self._targets[index].key == tuple(key):
                return row
        return -1

    # ---------------------------------------------------------------- events
    def _activated(self, row: int) -> None:
        index = self._rows.get(row)
        if index is None:
            self.set_current(self._current)
            return
        info = self._targets[index]
        if not info.available:
            self.set_current(self._current)          # keep the working target selected
            self.unavailableClicked.emit(info.target)
            return
        if info.key == self._current:
            self.set_current(info.key)
            return
        self.set_current(info.key)
        self.targetChanged.emit(info.target, info.op)

    def _editing_finished(self) -> None:
        """Typed text either matches an entry (choose it) or is discarded."""
        edit = self._combo.lineEdit()
        if edit is None:
            return
        text = edit.text().strip()
        if not text:
            self.set_current(self._current)
            return
        for row in self._rows:
            if self._combo.itemText(row).strip().lower() == text.lower():
                self._activated(row)
                return
        self.set_current(self._current)

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        edit = self._combo.lineEdit()
        if edit is not None:
            edit.setPlaceholderText(t("forms.picker.search"))
        self._combo.setToolTip(t("forms.picker.search"))
        if self._targets:
            current = self._current
            self._rebuild()
            self.set_current(current)
        else:
            self._combo.setToolTip(t("forms.picker.empty"))


def _category_of(target: str):
    fmt = F.FORMATS.get(target)
    return fmt.category if fmt is not None else None
