"""OutputPanel: the policy it edits and the preview it shows must agree with ``core.naming``."""
from __future__ import annotations

from pathlib import Path

import pytest

from offconv import i18n
from offconv.core import naming
from offconv.core.converter import Arity
from offconv.core.naming import Collision, OutputMode, OutputPolicy, PlanContext
from offconv.gui.widgets.output_panel import DEFAULT_TEMPLATES, OutputPanel, preview_name

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _turkish():
    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


@pytest.fixture
def panel(qtbot) -> OutputPanel:
    widget = OutputPanel()
    qtbot.addWidget(widget)
    return widget


def planned(policy: OutputPolicy, source: Path, target: str, arity: Arity = Arity.ONE_TO_ONE) -> str:
    """What ``core.naming`` would name the output - the reference the panel is checked against."""
    ctx = PlanContext(inputs=[source], source_format="docx", target=target, op=None, arity=arity,
                      policy=policy, exists=lambda _path: False)
    plan = naming.plan_outputs(ctx)
    if plan.arity is Arity.ONE_TO_MANY:
        return f"{plan.primary.name}/{plan.multi_name(1)}"
    return plan.primary.name


# --------------------------------------------------------------------------- #
# Preview
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("template", DEFAULT_TEMPLATES)
def test_the_preview_matches_core_naming(panel, tmp_path, template):
    source = tmp_path / "notes.docx"
    panel.set_preview(str(source), "pdf")
    panel._template.setCurrentText(template)
    policy = panel.policy()
    assert policy.template == template
    assert panel.preview_text() == planned(policy, source, "pdf")


def test_the_preview_uses_the_target_extension(panel, tmp_path):
    panel.set_preview(str(tmp_path / "notes.docx"), "pdf")
    assert panel.preview_text() == "notes.pdf"
    panel.set_preview(str(tmp_path / "notes.docx"), "txt")
    assert panel.preview_text() == "notes.txt"


def test_a_one_to_many_preview_shows_the_folder_and_the_first_file(panel, tmp_path):
    source = tmp_path / "book.pdf"
    panel.set_preview(str(source), "png", arity=Arity.ONE_TO_MANY)
    text = panel.preview_text()
    assert "/" in text and text.endswith(".png")
    assert text == planned(panel.policy(), source, "png", Arity.ONE_TO_MANY)


def test_the_preview_label_follows_the_template(panel, tmp_path):
    panel.set_preview(str(tmp_path / "notes.docx"), "pdf")
    assert panel._preview.text().endswith("notes.pdf")
    panel._template.setCurrentText("{stem}_{target}")
    assert panel._preview.text().endswith("notes_pdf.pdf")


def test_without_a_target_the_example_uses_an_illustrative_file(panel):
    """No group selected (or the Settings copy): show what the template does on a sample file."""
    panel.set_preview("notes.docx", "")
    assert panel.preview_text() == "Rapor.pdf"
    panel._template.setCurrentText("{stem}_{target}")
    assert panel._preview.text() == "Rapor_pdf.pdf"


def test_preview_name_is_pure(tmp_path):
    """The helper must not touch the disk: an existing file does not change the answer."""
    source = tmp_path / "notes.docx"
    source.write_text("x", encoding="utf-8")
    (tmp_path / "notes.pdf").write_text("x", encoding="utf-8")
    assert preview_name(OutputPolicy(), source, "pdf") == "notes.pdf"


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #

def test_a_policy_round_trips_through_the_widgets(panel, tmp_path):
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=tmp_path, subdir_name="out",
                          template="{stem}-{date}", collision=Collision.OVERWRITE, mirror_tree=False)
    panel.set_policy(policy)
    assert panel.policy() == policy


def test_set_policy_does_not_emit(panel, qtbot, tmp_path):
    with qtbot.assertNotEmitted(panel.policyChanged):
        panel.set_policy(OutputPolicy(mode=OutputMode.SUBDIR, subdir_name="donusen"))


def test_the_mode_radios_drive_the_policy(panel, qtbot, tmp_path):
    with qtbot.waitSignal(panel.policyChanged, timeout=1000) as blocker:
        panel._subdir.setChecked(True)
    assert blocker.args[0].mode is OutputMode.SUBDIR

    with qtbot.waitSignal(panel.policyChanged, timeout=1000):
        panel._fixed_dir.setChecked(True)
    with qtbot.waitSignal(panel.policyChanged, timeout=1000) as blocker:
        panel._dir_edit.setText(str(tmp_path))
    assert blocker.args[0].mode is OutputMode.FIXED_DIR
    assert blocker.args[0].base_dir == tmp_path


def test_only_the_active_mode_field_is_editable(panel):
    panel.set_policy(OutputPolicy(mode=OutputMode.SAME_DIR))
    assert not panel._dir_edit.isEnabled() and not panel._subdir_edit.isEnabled()
    panel._subdir.setChecked(True)
    assert panel._subdir_edit.isEnabled() and not panel._dir_edit.isEnabled()


def test_the_collision_combo_carries_every_policy(panel, qtbot):
    for index, collision in enumerate((Collision.RENAME, Collision.OVERWRITE, Collision.SKIP)):
        panel._collision.setCurrentIndex(index)
        assert panel.policy().collision is collision


def test_templates_the_panel_does_not_edit_survive(panel):
    policy = OutputPolicy(multi_template="{stem}/page_{index:02d}", combine_template="{first_stem}_hepsi")
    panel.set_policy(policy)
    panel._template.setCurrentText("{stem}_{target}")
    result = panel.policy()
    assert result.multi_template == "{stem}/page_{index:02d}"
    assert result.combine_template == "{first_stem}_hepsi"


def test_an_empty_template_falls_back_to_the_default(panel):
    panel._template.setCurrentText("")
    assert panel.policy().template == OutputPolicy().template


def test_the_template_history_is_offered_after_the_defaults(panel):
    panel.set_template_history(["{parent}-{stem}", "{stem}"])
    items = [panel._template.itemText(i) for i in range(panel._template.count())]
    assert items[:len(DEFAULT_TEMPLATES)] == list(DEFAULT_TEMPLATES)
    assert items[-1] == "{parent}-{stem}"


# --------------------------------------------------------------------------- #
# Toggles
# --------------------------------------------------------------------------- #

def test_the_completion_toggles_have_their_own_signal(panel, qtbot):
    panel.set_toggles(False, False)
    with qtbot.waitSignal(panel.togglesChanged, timeout=1000) as blocker:
        panel._open_when_done.setChecked(True)
    assert blocker.args == [True, False]
    assert panel.open_when_done() and not panel.sound_when_done()


def test_set_toggles_does_not_emit(panel, qtbot):
    with qtbot.assertNotEmitted(panel.togglesChanged):
        panel.set_toggles(True, True)


# --------------------------------------------------------------------------- #
# i18n
# --------------------------------------------------------------------------- #

def test_retranslate_switches_the_labels_and_keeps_the_preview(panel, tmp_path):
    panel.set_preview(str(tmp_path / "notes.docx"), "pdf")
    turkish = panel._same_dir.text()
    i18n.set_language("en")
    panel.retranslate()
    assert panel._same_dir.text() != turkish
    assert panel._same_dir.text() == i18n.t("forms.output.same_dir")
    assert panel.preview_text() == "notes.pdf"


# --------------------------------------------------------------------------- #
# v2.1 layout: only the field of the chosen mode is shown; the example is live
# --------------------------------------------------------------------------- #

def test_only_the_chosen_mode_shows_its_field(panel):
    panel.set_policy(OutputPolicy(mode=OutputMode.SAME_DIR))
    assert not panel._dir_row.isVisibleTo(panel) and not panel._subdir_row.isVisibleTo(panel)
    panel._fixed_dir.setChecked(True)
    assert panel._dir_row.isVisibleTo(panel) and not panel._subdir_row.isVisibleTo(panel)
    assert panel._mode_help.text() == i18n.t("forms.output.fixed_dir_help")
    panel._subdir.setChecked(True)
    assert panel._subdir_row.isVisibleTo(panel) and not panel._dir_row.isVisibleTo(panel)


def test_a_chosen_folder_mode_without_a_folder_is_marked(panel, tmp_path):
    panel._fixed_dir.setChecked(True)
    assert panel._dir_edit.property("invalid") is True
    panel._dir_edit.setText(str(tmp_path))
    assert panel._dir_edit.property("invalid") is False


def test_the_preview_provider_wins_over_set_preview(panel, tmp_path):
    panel.set_preview("ignored.docx", "")
    panel.set_preview_provider(lambda: (str(tmp_path / "Rapor.pptx"), "pdf", None, Arity.ONE_TO_ONE))
    assert panel.preview_text() == "Rapor.pdf"
    panel._template.setCurrentText("{stem}_{target}")
    assert panel._preview.text() == "Rapor_pdf.pdf"
    panel.set_preview_provider(lambda: None)                 # nothing selected: fall back
    assert panel.preview_text() == "Rapor_pdf.pdf"           # the illustrative sample


def test_the_toggles_follow_set_toggles(panel):
    panel.set_toggles(True, False)
    assert panel.open_when_done() and not panel.sound_when_done()


def test_the_subfolder_is_part_of_the_example(panel, tmp_path):
    panel.set_preview(str(tmp_path / "notes.docx"), "pdf")
    panel._subdir.setChecked(True)
    panel._subdir_edit.setText("pdf-ler")
    assert panel._preview.text() == "pdf-ler/notes.pdf"
    assert panel.preview_text() == "notes.pdf"
