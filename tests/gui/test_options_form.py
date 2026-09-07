"""OptionsForm: one editor per option type, live ``visible_if``, validation and the two buttons."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSpinBox,
)

from offconv import i18n
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.gui.widgets.options_form import OptionsForm

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _turkish():
    """Turkish is the default UI language; restore whatever the previous test left behind."""
    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


@pytest.fixture
def schema() -> OptionsSchema:
    """One option of every type the form has to render, plus a ``visible_if`` pair."""
    return OptionsSchema([
        OptionSpec("quality", "int", 85, "opt.quality", "opt.quality.help", min=1, max=100, unit="%"),
        OptionSpec("percent", "float", 1.0, "opt.percent", min=0.1, max=4.0, step=0.1),
        OptionSpec("keep_metadata", "bool", True, "opt.keep_metadata"),
        OptionSpec("mode", "choice", "crf", "opt.mode",
                   choices=(("crf", "opt.mode.crf"), ("bitrate", "opt.mode.bitrate"))),
        OptionSpec("level", "choice", "screen", "opt.level",
                   choices=(("screen", "opt.level.screen"), ("email", "opt.level.email"),
                            ("print", "opt.level.print"), ("ebook", "opt.level.ebook"),
                            ("lossless", "opt.level.lossless"))),
        OptionSpec("channels", "multichoice", ["mono"], "opt.channels",
                   choices=(("mono", "opt.channels.mono"), ("stereo", "opt.channels.stereo"))),
        OptionSpec("watermark", "path", "", "opt.sheet"),
        OptionSpec("out_dir", "dir", "", "opt.sheet"),
        OptionSpec("background", "color", "#ffffff", "opt.background"),
        OptionSpec("pages", "pages", "", "opt.pages", "opt.pages.help"),
        OptionSpec("size", "size", (0, 0), "opt.width"),
        OptionSpec("encoding", "encoding", "auto", "opt.encoding"),
        OptionSpec("preset", "str", "", "opt.preset", group="advanced"),
        OptionSpec("crf", "int", 23, "opt.crf", min=0, max=51, visible_if={"mode": "crf"}),
    ])


@pytest.fixture
def form(qtbot, schema) -> OptionsForm:
    widget = OptionsForm()
    qtbot.addWidget(widget)
    widget.set_schema(schema, {})
    return widget


# --------------------------------------------------------------------------- #
# Widget construction
# --------------------------------------------------------------------------- #

def test_every_option_type_gets_its_own_editor(form):
    """The Section 6.3 table, asserted widget by widget."""
    assert form.editor("quality").findChild(QSpinBox) is not None
    assert form.editor("percent").findChild(QDoubleSpinBox) is not None
    assert isinstance(form.editor("keep_metadata"), QCheckBox)
    assert form.editor("mode").findChildren(QComboBox) == []          # <= 4 choices -> radio row
    assert len(form._fields["mode"].radios) == 2
    assert isinstance(form.editor("level"), QComboBox)                # 5 choices -> combo
    assert isinstance(form.editor("channels"), QListWidget)
    assert form.editor("watermark").findChild(QLineEdit) is not None
    assert form.editor("out_dir").findChild(QLineEdit) is not None
    assert isinstance(form.editor("background"), QPushButton)
    assert isinstance(form.editor("pages"), QLineEdit)
    assert len(form.editor("size").findChildren(QSpinBox)) == 2
    assert isinstance(form.editor("encoding"), QComboBox) and form.editor("encoding").isEditable()
    assert isinstance(form.editor("preset"), QLineEdit)


def test_an_int_with_both_bounds_also_gets_a_slider(form):
    field = form._fields["quality"]
    assert field.slider is not None and field.slider.maximum() == 99
    field.slider.setValue(field.slider.maximum())
    assert form.values()["quality"] == 100


def test_the_schema_defaults_are_loaded(form, schema):
    assert form.values() == schema.defaults()


def test_given_values_win_over_the_defaults(qtbot, schema):
    form = OptionsForm()
    qtbot.addWidget(form)
    form.set_schema(schema, {"quality": 60, "pages": "1-3", "channels": ["stereo"]})
    values = form.values()
    assert values["quality"] == 60
    assert values["pages"] == "1-3"
    assert values["channels"] == ["stereo"]


def test_a_schema_without_options_says_so(qtbot):
    form = OptionsForm()
    qtbot.addWidget(form)
    form.set_schema(OptionsSchema(()), {})
    assert form.values() == {}
    assert form._empty.isVisibleTo(form)


def test_basic_is_shown_and_advanced_starts_collapsed(form):
    assert form._basic_form.rowCount() == 13
    assert form._advanced_form.rowCount() == 1
    assert not form.advanced_expanded()
    assert not form._advanced.isVisibleTo(form)
    form.set_advanced_expanded(True)
    assert form._advanced.isVisibleTo(form)


# --------------------------------------------------------------------------- #
# Values flow back
# --------------------------------------------------------------------------- #

def test_edits_are_written_back_through_values_changed(form, qtbot):
    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form._fields["quality"].spin.setValue(42)
    assert blocker.args[0]["quality"] == 42
    assert form.values()["quality"] == 42

    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form._fields["keep_metadata"].check.setChecked(False)
    assert blocker.args[0]["keep_metadata"] is False

    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form._fields["level"].combo.setCurrentIndex(1)
    assert blocker.args[0]["level"] == "email"

    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form._fields["channels"].list.item(1).setCheckState(form._fields["channels"].list.item(1).checkState()
                                                            .Checked)
    assert blocker.args[0]["channels"] == ["mono", "stereo"]

    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form._fields["size"].width.setValue(1920)
    assert blocker.args[0]["size"] == (1920, 0)


def test_the_values_are_coerced_to_the_declared_types(form):
    form._fields["encoding"].combo.setCurrentText("UTF-8")
    form._fields["background"].set_value("#f00")
    values = form.values()
    assert values["encoding"] == "utf-8"
    assert values["background"] == "#ff0000"
    assert isinstance(values["quality"], int) and isinstance(values["percent"], float)


def test_reset_restores_the_defaults_and_announces_them(form, qtbot, schema):
    form._fields["quality"].spin.setValue(10)
    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form.reset()
    assert blocker.args[0] == schema.defaults()
    assert form.values() == schema.defaults()


def test_save_as_preset_hands_over_the_current_values(form, qtbot):
    form._fields["quality"].spin.setValue(55)
    with qtbot.waitSignal(form.saveAsPresetRequested, timeout=1000) as blocker:
        form._preset_button.click()
    assert blocker.args[0]["quality"] == 55


# --------------------------------------------------------------------------- #
# visible_if
# --------------------------------------------------------------------------- #

def test_visible_if_hides_and_shows_the_row_live(form):
    assert form.is_row_visible("crf")
    form._fields["mode"].radios[1].setChecked(True)          # mode = bitrate
    assert not form.is_row_visible("crf")
    form._fields["mode"].radios[0].setChecked(True)          # back to crf
    assert form.is_row_visible("crf")


def test_a_hidden_option_keeps_its_value(form):
    form._fields["crf"].spin.setValue(30)
    form._fields["mode"].radios[1].setChecked(True)
    assert not form.is_row_visible("crf")
    assert form.values()["crf"] == 30


def test_visible_if_is_applied_when_the_schema_is_loaded(qtbot, schema):
    form = OptionsForm()
    qtbot.addWidget(form)
    form.set_schema(schema, {"mode": "bitrate"})
    assert not form.is_row_visible("crf")


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def test_a_bad_page_range_is_rejected_and_marked(form):
    edit = form.editor("pages")
    edit.setText("1-3")
    assert form.is_valid() and form.values()["pages"] == "1-3"

    edit.setText("banana")
    assert not form.is_valid()
    assert "border" in edit.styleSheet()
    assert edit.toolTip() == i18n.t("forms.pages_invalid")
    assert form.values()["pages"] == "1-3"          # the last good value is kept


def test_fixing_the_page_range_clears_the_error(form, qtbot):
    form.editor("pages").setText("nope")
    assert not form.is_valid()
    with qtbot.waitSignal(form.valuesChanged, timeout=1000) as blocker:
        form.editor("pages").setText("2-4,9")
    assert form.is_valid()
    assert form.editor("pages").styleSheet() == ""
    assert blocker.args[0]["pages"] == "2-4,9"


def test_an_invalid_field_stops_values_changed(form, qtbot):
    with qtbot.assertNotEmitted(form.valuesChanged):
        form.editor("pages").setText("1-x")


def test_validity_changed_tracks_the_transitions(form, qtbot):
    with qtbot.waitSignal(form.validityChanged, timeout=1000) as blocker:
        form.editor("pages").setText("???")
    assert blocker.args[0] is False
    with qtbot.waitSignal(form.validityChanged, timeout=1000) as blocker:
        form.editor("pages").setText("")
    assert blocker.args[0] is True


# --------------------------------------------------------------------------- #
# i18n
# --------------------------------------------------------------------------- #

def test_retranslate_switches_the_labels_without_emitting(form, qtbot):
    i18n.set_language("tr")
    form.retranslate()
    turkish = form._fields["quality"].label.text()
    with qtbot.assertNotEmitted(form.valuesChanged):
        i18n.set_language("en")
        form.retranslate()
    english = form._fields["quality"].label.text()
    assert turkish != english
    assert english.startswith("Quality")
    assert form._reset_button.text() == i18n.t("forms.reset")
    i18n.set_language("tr")
    form.retranslate()


def test_the_unit_is_shown_next_to_the_label(form):
    assert "%" in form._fields["quality"].label.text()
