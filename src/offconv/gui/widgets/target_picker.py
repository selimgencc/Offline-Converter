"""Target pickers: the searchable combo of Section 6.3 and the options pane's tile picker.

The combo lists "Önerilen" (what ``registry.suggest`` returned), then "Tümü" grouped by category,
then "Kullanılamaz": entries whose route misses a backend stay in the list but are greyed and carry
the reason in their tooltip.  Choosing one of those does not change the target - it emits
:attr:`TargetPicker.unavailableClicked` so the shell can open the Backends dialog.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QFont,
    QFontMetrics,
    QIcon,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QResizeEvent,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QCompleter,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER
from offconv.core.routes import TargetInfo
from offconv.gui import theme
from offconv.gui.widgets.ui_kit import RADIUS_CARD, SectionHeader, label, set_variant, space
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


# --------------------------------------------------------------------------- #
# The options pane's picker: suggested targets as tiles + a searchable list
# --------------------------------------------------------------------------- #

#: At most this many tiles; the rest is one click away in "Tüm biçimler…".
TILE_LIMIT = 6
#: Fewer suggestions than this are topped up from :data:`POPULAR_TARGETS`.
TILE_MINIMUM = 4
#: Targets people reach for most, used to top up a short suggestion list (in this order).
POPULAR_TARGETS: tuple[str, ...] = ("pdf", "docx", "png", "jpg", "xlsx", "csv", "mp4", "mp3", "txt",
                                    "webp", "html", "json", "m4a", "epub", "zip")


def tile_keys(targets: Sequence[TargetInfo], current: tuple[str, str | None] | None = None,
              suggested: Iterable[tuple[str, str | None]] = ()) -> list[tuple[str, str | None]]:
    """The ``(target, op)`` keys shown as tiles, in display order.

    Explicit *suggested* keys come first, then the source's default target and its category's usual
    targets (``core.registry`` tables), topped up with popular formats to :data:`TILE_MINIMUM`.
    Only working targets become tiles; *current* is always included, so the choice stays visible
    even when it was picked from the full list.
    """
    from offconv.core.registry import CATEGORY_SUGGESTIONS, default_target

    available = {info.key: info for info in targets if info.available}
    ordered: list[tuple[str, str | None]] = [tuple(key) for key in suggested]   # type: ignore[misc]
    if targets:
        source = targets[0].route.source
        ordered.append(default_target(source))
        category = _category_of(source)
        if category is not None:
            ordered.extend(CATEGORY_SUGGESTIONS.get(category, ()))
    keys: list[tuple[str, str | None]] = []
    for key in ordered:
        if key in available and key not in keys:
            keys.append(key)
    for fid in POPULAR_TARGETS:
        if len(keys) >= TILE_MINIMUM:
            break
        if (fid, None) in available and (fid, None) not in keys:
            keys.append((fid, None))
    for key in available:                       # a source with only exotic targets
        if len(keys) >= TILE_MINIMUM:
            break
        if key not in keys:
            keys.append(key)
    keys = keys[:TILE_LIMIT]
    if current is not None and tuple(current) not in keys and any(i.key == tuple(current) for i in targets):
        if len(keys) >= TILE_LIMIT:
            keys.pop()
        keys.insert(0, tuple(current))          # type: ignore[arg-type]
    return keys


def tile_caption(info: TargetInfo) -> str:
    """Second line of a tile: the operation ("Sıkıştır") or the format's name ("Word belgesi")."""
    if info.op:
        key = f"op.{info.op}"
        text = t(key) if has_key(key) or has_key(key, "en") else info.op
    else:
        text = F.label_of(info.target)
    return text[:1].upper() + text[1:]


class TargetTile(QAbstractButton):
    """One selectable target: file badge, format, caption; accent border and check when chosen."""

    BADGE = 28
    HEIGHT = 52
    MIN_WIDTH = 120

    def __init__(self, info: TargetInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info
        self.caption = ""
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.retranslate()
        theme.manager().changed.connect(self.update)

    def retranslate(self) -> None:
        self.setText(self.info.target.upper())
        self.caption = tile_caption(self.info)
        self.setToolTip(target_tooltip(self.info))
        self.setAccessibleName(f"{self.text()} - {self.caption}")
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.MIN_WIDTH + space(6), self.HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.MIN_WIDTH, self.HEIGHT)

    def paintEvent(self, _event: QPaintEvent) -> None:
        manager = theme.manager()
        checked = self.isChecked()
        hover = self.underMouse() and self.isEnabled()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if not self.info.available:
                painter.setOpacity(0.55)
            rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            fill = manager.color("accent_soft" if checked else "surface2" if hover else "surface")
            border = manager.color("accent" if checked or self.hasFocus()
                                   else "border_strong" if hover else "border")
            painter.setPen(QPen(border, 1.5 if checked else 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, RADIUS_CARD, RADIUS_CARD)

            left = space(3)
            top = (self.height() - self.BADGE) / 2
            painter.drawPixmap(QPointF(left, top), theme.file_badge(self.info.target, self.BADGE))

            text_left = left + self.BADGE + space(2.5)
            right_pad = space(9) if checked else space(3)
            width = max(0, self.width() - text_left - right_pad)
            title_font = QFont(self.font())
            title_font.setWeight(QFont.Weight.DemiBold)
            caption_font = QFont(self.font())
            caption_font.setPointSizeF(max(7.0, self.font().pointSizeF() - 1))
            title_metrics = QFontMetrics(title_font)
            caption_metrics = QFontMetrics(caption_font)
            block = title_metrics.height() + caption_metrics.height()
            y = (self.height() - block) / 2
            painter.setFont(title_font)
            painter.setPen(manager.color("accent" if checked else "text"))
            painter.drawText(QRectF(text_left, y, width, title_metrics.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             title_metrics.elidedText(self.text(), Qt.TextElideMode.ElideRight, int(width)))
            painter.setFont(caption_font)
            painter.setPen(manager.color("muted"))
            painter.drawText(QRectF(text_left, y + title_metrics.height(), width, caption_metrics.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             caption_metrics.elidedText(self.caption, Qt.TextElideMode.ElideRight, int(width)))

            if checked:
                diameter = 18.0
                circle = QRectF(self.width() - space(3) - diameter, (self.height() - diameter) / 2,
                                diameter, diameter)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(manager.color("accent"))
                painter.drawEllipse(circle)
                mark = manager.pixmap("check", "accent_text", 12, self.devicePixelRatioF())
                painter.drawPixmap(QPointF(circle.center().x() - 6, circle.center().y() - 6), mark)
        finally:
            painter.end()


class _SearchEdit(QLineEdit):
    """The popup's search field: Up/Down move through the list, Enter picks the current row.

    Handled in the field's own ``keyPressEvent`` rather than with an event filter: a Python filter
    on a child is still called while Qt tears the popup down, after its wrapper is gone.
    """

    stepped = Signal(int)
    accepted = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.stepped.emit(1 if key == Qt.Key.Key_Down else -1)
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accepted.emit()
            return
        super().keyPressEvent(event)


class _TargetListPopup(QFrame):
    """The "Tüm biçimler…" list: a search field over every target, in sections."""

    chosen = Signal(int)                       # index into the picker's target list

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("targetListPopup")
        self.setProperty("role", "card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(space(2), space(2), space(2), space(2))
        layout.setSpacing(space(2))
        self.search = _SearchEdit(self)
        self.search.setObjectName("targetSearch")
        self.search.setClearButtonEnabled(True)
        self._search_icon = self.search.addAction(theme.icon("search", "muted", 16),
                                                  QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._filter)
        self.search.stepped.connect(self._step)
        self.search.accepted.connect(self._accept_current)
        layout.addWidget(self.search)
        self.list = QListWidget(self)
        self.list.setObjectName("targetList")
        self.list.setIconSize(QSize(20, 20))
        self.list.itemActivated.connect(self._activate)
        self.list.itemClicked.connect(self._activate)
        layout.addWidget(self.list, 1)

    def fill(self, targets: Sequence[TargetInfo], texts: Sequence[str],
             suggested: Sequence[tuple[str, str | None]], current: tuple[str, str | None] | None) -> None:
        self._search_icon.setIcon(theme.icon("search", "muted", 16))
        self.list.clear()
        self.search.clear()
        self.search.setPlaceholderText(t("forms.picker.search"))
        by_key = {info.key: index for index, info in enumerate(targets)}
        shown: set[int] = set()
        sections: list[tuple[str, list[int]]] = []
        first = [by_key[key] for key in suggested if key in by_key and targets[by_key[key]].available]
        if first:
            sections.append((t("forms.picker.recommended"), first))
            shown.update(first)
        for category in CATEGORY_ORDER:
            members = [i for i, info in enumerate(targets) if info.available and i not in shown
                       and _category_of(info.target) is category]
            if members:
                sections.append((t(category.label_key), members))
                shown.update(members)
        rest = [i for i, info in enumerate(targets) if info.available and i not in shown]
        if rest:
            sections.append((t("forms.picker.all"), rest))
        missing = [i for i, info in enumerate(targets) if not info.available]
        if missing:
            sections.append((t("forms.picker.unavailable"), missing))
        current_item: QListWidgetItem | None = None
        for title, members in sections:
            header = QListWidgetItem(title.upper())
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setData(_ROLE_KIND, KIND_HEADER)
            font = QFont(self.list.font())
            font.setPointSizeF(max(7.0, font.pointSizeF() - 1))
            font.setWeight(QFont.Weight.DemiBold)
            header.setFont(font)
            header.setForeground(QBrush(theme.color("muted")))
            self.list.addItem(header)
            for index in members:
                info = targets[index]
                item = QListWidgetItem(_badge_icon(info.target, 20), texts[index])
                item.setData(_ROLE_KIND, KIND_ENTRY)
                item.setData(_ROLE_INDEX, index)
                item.setToolTip(target_tooltip(info))
                if not info.available:
                    item.setForeground(QBrush(theme.color("faint")))
                    item.setText(f"{texts[index]}  ·  {unavailable_reason(info)}")
                self.list.addItem(item)
                if info.key == current:
                    current_item = item
        self.list.scrollToTop()
        if current_item is not None:
            self.list.setCurrentItem(current_item)
            if self.list.row(current_item) > 8:
                self.list.scrollToItem(current_item, QListWidget.ScrollHint.PositionAtCenter)

    def entries(self, *, visible_only: bool = True) -> list[QListWidgetItem]:
        """The selectable rows (the tests and keyboard navigation use them)."""
        items = [self.list.item(row) for row in range(self.list.count())]
        return [item for item in items if item.data(_ROLE_KIND) == KIND_ENTRY
                and not (visible_only and item.isHidden())]

    def _filter(self, text: str) -> None:
        needle = text.strip().lower()
        header: QListWidgetItem | None = None
        header_used = False
        first_match: QListWidgetItem | None = None
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(_ROLE_KIND) == KIND_HEADER:
                if header is not None:
                    header.setHidden(not header_used)
                header, header_used = item, False
                continue
            match = not needle or needle in item.text().lower() or needle in item.toolTip().lower()
            item.setHidden(not match)
            if match:
                header_used = True
                if first_match is None:
                    first_match = item
        if header is not None:
            header.setHidden(not header_used)
        if needle and first_match is not None:
            self.list.setCurrentItem(first_match)

    def _accept_current(self) -> None:
        item = self.list.currentItem()
        if item is not None and not item.isHidden():
            self._activate(item)

    def _step(self, direction: int) -> None:
        entries = self.entries()
        if not entries:
            return
        current = self.list.currentItem()
        position = entries.index(current) if current in entries else -1
        position = max(0, min(len(entries) - 1, position + direction))
        self.list.setCurrentItem(entries[position])

    def _activate(self, item: QListWidgetItem) -> None:
        if item.data(_ROLE_KIND) != KIND_ENTRY:
            return
        index = item.data(_ROLE_INDEX)
        self.hide()
        self.chosen.emit(int(index))


def _badge_icon(format_id: str, size: int) -> QIcon:
    """A file badge that keeps its colour on the selected row (no "selected" tint)."""
    pixmap = theme.file_badge(format_id, size)
    icon = QIcon()
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Selected, QIcon.Mode.Active):
        icon.addPixmap(pixmap, mode)
    return icon


class TargetTiles(QWidget):
    """"Neye dönüştürülsün?": suggested targets as tiles plus "Tüm biçimler…" (UI_REFRESH 5.2).

    Speaks the :class:`TargetPicker` contract (``set_targets``, ``set_current``, ``current``,
    ``current_info``, ``targetChanged``, ``unavailableClicked``, ``retranslate``), so the shell can
    use either.
    """

    targetChanged = Signal(str, object)          # target id, op or None
    unavailableClicked = Signal(str)             # target id of an unavailable entry that was chosen

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("targetTiles")
        self._targets: list[TargetInfo] = []
        self._texts: list[str] = []
        self._suggested: list[tuple[str, str | None]] = []
        self._current: tuple[str, str | None] | None = None
        self._tiles: list[TargetTile] = []
        self._retired: list[TargetTile] = []
        self._columns = 0
        self._popup: _TargetListPopup | None = None

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(space(3))
        self.header = SectionHeader("", "", self)
        self.all_button = QPushButton(self)
        self.all_button.setObjectName("allTargetsButton")
        set_variant(self.all_button, "ghost", "small")
        theme.set_icon(self.all_button, "search", "accent", 14)
        self.all_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.all_button.clicked.connect(self.open_all)
        self.header.add_action(self.all_button)
        column.addWidget(self.header)

        self._grid_host = QWidget(self)
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(space(2))
        self._grid.setVerticalSpacing(space(2))
        column.addWidget(self._grid_host)

        self.description = label("", "caption", self, wrap=True)
        self.description.setObjectName("targetDescription")
        column.addWidget(self.description)
        self.empty = label("", "caption", self, wrap=True)
        self.empty.setObjectName("targetEmpty")
        column.addWidget(self.empty)
        self.retranslate()

    # ----------------------------------------------------------------- model
    def set_targets(self, targets: Sequence[TargetInfo], current: tuple[str, str | None] | None = None, *,
                    suggested: Iterable[tuple[str, str | None]] | None = None) -> None:
        """Fill the tiles; *current* (else the first suggestion) is selected without a signal."""
        self._targets = list(targets)
        self._texts = entry_texts(self._targets)
        self._suggested = [tuple(key) for key in (suggested or ())]   # type: ignore[misc]
        key = tuple(current) if current is not None else None
        if key is None or not any(info.key == key for info in self._targets):
            key = self._first_available()
        self._current = key                                           # type: ignore[assignment]
        self._rebuild()

    def _first_available(self) -> tuple[str, str | None] | None:
        keys = tile_keys(self._targets, None, self._suggested)
        if keys:
            return keys[0]
        return self._targets[0].key if self._targets else None

    def targets(self) -> list[TargetInfo]:
        return list(self._targets)

    def tiles(self) -> list[TargetTile]:
        return list(self._tiles)

    def _rebuild(self) -> None:
        # Old tiles are unparented and kept until the next rebuild, then freed by Python.  Not
        # deleteLater(): their Python wrappers would go first, and a later application-wide
        # restyle would call the Python overrides (sizeHint, paintEvent) of a dead wrapper.
        # Not freed right away either: the rebuild may run inside one of their own signals.
        self._retired = []
        for tile in self._tiles:
            self._grid.removeWidget(tile)
            tile.hide()
            tile.setParent(None)
            self._retired.append(tile)
        self._tiles = []
        by_key = {info.key: info for info in self._targets}
        for key in tile_keys(self._targets, self._current, self._suggested):
            tile = TargetTile(by_key[key], self._grid_host)
            tile.clicked.connect(lambda _checked=False, k=key: self._tile_clicked(k))
            self._tiles.append(tile)
        self._columns = 0
        self._place_tiles()
        self._sync()

    def _column_count(self) -> int:
        width = max(0, self.width())
        gap = space(2)
        fits = (width + gap) // (TargetTile.MIN_WIDTH + space(10) + gap) if width else 2
        return max(2, min(3, fits))

    def _place_tiles(self) -> None:
        columns = self._column_count()
        if columns == self._columns:
            return
        self._columns = columns
        for tile in self._tiles:
            self._grid.removeWidget(tile)
        for index, tile in enumerate(self._tiles):
            self._grid.addWidget(tile, index // columns, index % columns)
        for col in range(3):
            self._grid.setColumnStretch(col, 1 if col < columns else 0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_tiles()

    def _sync(self) -> None:
        """Check marks, the description line, the count on "Tüm biçimler…" and the empty hint."""
        for tile in self._tiles:
            tile.setChecked(tile.info.key == self._current)
        info = self.current_info()
        self.description.setText(info.label if info is not None else "")
        self.description.setVisible(info is not None and bool(info.label))
        count = sum(1 for i in self._targets if i.available)
        self.all_button.setText(t("forms.target.all", count=count))
        self.all_button.setVisible(bool(self._targets))
        self._grid_host.setVisible(bool(self._tiles))
        self.empty.setVisible(not self._targets)

    # --------------------------------------------------------------- current
    def current(self) -> tuple[str, str | None] | None:
        """The selected ``(target, op)``, or ``None`` when there are no targets."""
        return self._current

    def current_info(self) -> TargetInfo | None:
        for info in self._targets:
            if info.key == self._current:
                return info
        return None

    def set_current(self, key: tuple[str, str | None] | None, *, notify: bool = False) -> None:
        """Select *key* without emitting ``targetChanged`` (unless *notify*)."""
        wanted = tuple(key) if key is not None else None
        if wanted is not None and not any(info.key == wanted for info in self._targets):
            wanted = None
        self._current = wanted                                        # type: ignore[assignment]
        if wanted is not None and not any(tile.info.key == wanted for tile in self._tiles):
            self._rebuild()                     # picked from the full list: give it a tile
        else:
            self._sync()
        if notify and self._current is not None:
            self.targetChanged.emit(self._current[0], self._current[1])

    # ---------------------------------------------------------------- events
    def _tile_clicked(self, key: tuple[str, str | None]) -> None:
        for index, info in enumerate(self._targets):
            if info.key == key:
                self._choose(index)
                return

    def _choose(self, index: int) -> None:
        info = self._targets[index]
        if not info.available:
            self._sync()                         # keep the working target selected
            self.unavailableClicked.emit(info.target)
            return
        if info.key == self._current:
            self._sync()
            return
        self.set_current(info.key)
        self.targetChanged.emit(info.target, info.op)

    def popup(self) -> _TargetListPopup | None:
        return self._popup

    def open_all(self) -> None:
        """Show the searchable list of every target below the header."""
        if not self._targets:
            return
        if self._popup is None:
            self._popup = _TargetListPopup(self)
            self._popup.chosen.connect(self._choose)
        popup = self._popup
        popup.fill(self._targets, self._texts, tile_keys(self._targets, None, self._suggested), self._current)
        width = max(self.width(), 340)
        height = 440
        origin = self.mapToGlobal(QPoint(0, self.header.geometry().bottom() + space(1)))
        screen = self.screen()
        if screen is not None:
            area = screen.availableGeometry()
            origin.setX(max(area.left(), min(origin.x(), area.right() - width)))
            if origin.y() + height > area.bottom():
                origin.setY(max(area.top(), area.bottom() - height))
        popup.setGeometry(origin.x(), origin.y(), width, height)
        popup.show()
        popup.search.setFocus()

    # ------------------------------------------------------------------ i18n
    def retranslate(self) -> None:
        self.header.set_title(t("forms.target.title"))
        self.empty.setText(t("forms.target.empty"))
        self.all_button.setToolTip(t("forms.target.all_tip"))
        self._texts = entry_texts(self._targets)
        for tile in self._tiles:
            tile.retranslate()
        self._sync()
