"""TargetPicker: the three sections, the greyed rows and the two signals."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from offconv import i18n
from offconv.core.registry import ConverterRegistry
from offconv.gui.widgets.target_picker import (
    KIND_ENTRY,
    KIND_HEADER,
    TargetPicker,
    entry_text,
    unavailable_reason,
)

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _turkish():
    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


@pytest.fixture
def registry(fake_backends) -> ConverterRegistry:
    """The real converter registry with every backend forced available."""
    reg = ConverterRegistry(fake_backends)
    reg.load()
    return reg


@pytest.fixture
def picker(qtbot) -> TargetPicker:
    widget = TargetPicker()
    qtbot.addWidget(widget)
    return widget


def item_kinds(picker: TargetPicker) -> list[tuple[str, str]]:
    """``[(kind, text)]`` of every combo row, in display order."""
    model = picker.combo.model()
    return [(model.item(row).data(Qt.ItemDataRole.UserRole + 1), model.item(row).text())
            for row in range(model.rowCount())]


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #

def test_the_three_sections_appear_in_order(registry, picker, fake_backends):
    fake_backends.force("office.word", False)
    fake_backends.force("libreoffice", False)
    targets = registry.targets_for("docx")
    assert any(not info.available for info in targets), "no Word means some docx route is unavailable"
    suggested = [info.key for info in registry.suggest("docx", None)]
    picker.set_targets(targets, None, suggested=suggested)

    headers = [text for kind, text in item_kinds(picker) if kind == KIND_HEADER]
    assert headers[0] == i18n.t("forms.picker.recommended")
    assert i18n.t("forms.picker.all") in headers
    assert headers[-1] == i18n.t("forms.picker.unavailable")
    assert headers.index(i18n.t("forms.picker.all")) < headers.index(i18n.t("forms.picker.unavailable"))


def test_headers_are_not_selectable(registry, picker):
    picker.set_targets(registry.targets_for("png"), None)
    model = picker.combo.model()
    for row in range(model.rowCount()):
        item = model.item(row)
        if item.data(Qt.ItemDataRole.UserRole + 1) == KIND_HEADER:
            assert not item.isEnabled()


def test_every_available_target_is_listed_once(registry, picker):
    targets = registry.targets_for("mp4")
    suggested = [info.key for info in registry.suggest("mp4", None)]
    picker.set_targets(targets, None, suggested=suggested)
    entries = [text for kind, text in item_kinds(picker) if kind == KIND_ENTRY]
    assert len(entries) == len(targets)
    assert len(set(entries)) == len(entries)


def test_same_format_ops_are_named_after_the_format(registry, picker):
    """"PDF - kucult", "MP4 - Hizli - yeniden kodlamadan": the format always leads the row."""
    picker.set_targets(registry.targets_for("pdf"), None)
    texts = [text for kind, text in item_kinds(picker) if kind == KIND_ENTRY]
    compress = next(info for info in registry.targets_for("pdf") if info.key == ("pdf", "compress"))
    assert entry_text(compress) in texts
    assert entry_text(compress).upper().startswith("PDF")

    picker.set_targets(registry.targets_for("mp4"), None)
    remux = next(info for info in registry.targets_for("mp4") if info.key == ("mkv", "remux"))
    assert entry_text(remux).startswith("MKV · ")
    assert entry_text(remux).endswith(remux.label)


def test_a_label_shared_by_many_targets_is_disambiguated(registry, picker):
    """Converters label the *action* ("Sesi donustur"), so the format has to be added."""
    targets = registry.targets_for("mp4")
    duplicates = [info for info in targets if info.label == "Sesi dönüştür"]
    assert len(duplicates) > 1, "the media converter labels every audio target the same way"
    picker.set_targets(targets, None)
    texts = [text for kind, text in item_kinds(picker) if kind == KIND_ENTRY]
    assert len(set(texts)) == len(texts)
    assert any(text.startswith("MP3 · ") for text in texts)


def test_the_default_selection_prefers_a_suggestion(registry, picker):
    suggested = [info.key for info in registry.suggest("docx", None)]
    picker.set_targets(registry.targets_for("docx"), None, suggested=suggested)
    assert picker.current() == ("pdf", None)


def test_an_explicit_current_wins(registry, picker):
    picker.set_targets(registry.targets_for("docx"), ("txt", None))
    assert picker.current() == ("txt", None)


# --------------------------------------------------------------------------- #
# Unavailable rows
# --------------------------------------------------------------------------- #

def test_an_unavailable_row_is_greyed_and_explains_itself(registry, picker, fake_backends):
    fake_backends.force("ffmpeg", False)
    targets = registry.targets_for("mp4")
    picker.set_targets(targets, None)
    missing = [info for info in targets if not info.available]
    assert missing, "forcing ffmpeg off must make some mp4 route unavailable"

    reason = unavailable_reason(missing[0])
    assert i18n.t("backend.label.ffmpeg") in reason
    model = picker.combo.model()
    row = next(row for row, index in picker._rows.items() if picker._targets[index] is missing[0])
    assert reason in model.item(row).toolTip()


def test_choosing_an_unavailable_row_only_asks_for_the_backends_dialog(registry, picker, fake_backends,
                                                                      qtbot):
    fake_backends.force("ffmpeg", False)
    targets = registry.targets_for("mp4")
    available = next(info for info in targets if info.available)
    picker.set_targets(targets, available.key)
    missing = next(info for info in targets if not info.available)
    row = next(row for row, index in picker._rows.items() if picker._targets[index] is missing)

    with qtbot.assertNotEmitted(picker.targetChanged), \
            qtbot.waitSignal(picker.unavailableClicked, timeout=1000) as blocker:
        picker._activated(row)
    assert blocker.args[0] == missing.target
    assert picker.current() == available.key          # the working target is kept


# --------------------------------------------------------------------------- #
# Choosing
# --------------------------------------------------------------------------- #

def test_choosing_a_target_emits_target_changed(registry, picker, qtbot):
    targets = registry.targets_for("docx")
    picker.set_targets(targets, ("pdf", None))
    wanted = next(info for info in targets if info.available and info.key != ("pdf", None))
    row = next(row for row, index in picker._rows.items() if picker._targets[index] is wanted)

    with qtbot.waitSignal(picker.targetChanged, timeout=1000) as blocker:
        picker._activated(row)
    assert blocker.args == [wanted.target, wanted.op]
    assert picker.current() == wanted.key


def test_choosing_the_current_target_again_is_silent(registry, picker, qtbot):
    picker.set_targets(registry.targets_for("docx"), ("pdf", None))
    row = next(row for row, index in picker._rows.items() if picker._targets[index].key == ("pdf", None))
    with qtbot.assertNotEmitted(picker.targetChanged):
        picker._activated(row)


def test_typing_a_label_selects_that_entry(registry, picker, qtbot):
    targets = registry.targets_for("docx")
    picker.set_targets(targets, ("pdf", None))
    wanted = next(info for info in targets if info.available and info.key != ("pdf", None))
    row = next(row for row, index in picker._rows.items() if picker._targets[index] is wanted)
    picker.combo.lineEdit().setText(picker.combo.itemText(row))
    with qtbot.waitSignal(picker.targetChanged, timeout=1000):
        picker.combo.lineEdit().editingFinished.emit()
    assert picker.current() == wanted.key


def test_typing_nonsense_falls_back_to_the_current_target(registry, picker, qtbot):
    picker.set_targets(registry.targets_for("docx"), ("pdf", None))
    picker.combo.lineEdit().setText("no such target")
    with qtbot.assertNotEmitted(picker.targetChanged):
        picker.combo.lineEdit().editingFinished.emit()
    assert picker.current() == ("pdf", None)
    assert picker.combo.currentText() != "no such target"


def test_an_empty_picker_has_no_current(picker):
    picker.set_targets([], None)
    assert picker.current() is None


# --------------------------------------------------------------------------- #
# i18n
# --------------------------------------------------------------------------- #

def test_retranslate_relabels_and_keeps_the_selection(registry, picker):
    picker.set_targets(registry.targets_for("docx"), ("pdf", None))
    turkish = [text for _kind, text in item_kinds(picker)]
    i18n.set_language("en")
    picker.retranslate()
    english = [text for _kind, text in item_kinds(picker)]
    assert picker.current() == ("pdf", None)
    assert turkish != english
    assert i18n.t("forms.picker.recommended") in english or i18n.t("forms.picker.all") in english
