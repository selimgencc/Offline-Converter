"""Every gui-forms dialog against a real :class:`Session` built on a throw-away config directory.

The tests never call ``exec()`` and never click a button that would touch the shell, the user's
settings or the real history: ``settings_path`` redirects every application directory into
``tmp_path`` and the backends are pinned, so no probe ever starts a process.
"""
from __future__ import annotations

import inspect
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QWidget

from offconv import i18n
from offconv.core.backends import BUILTIN_BACKENDS, ProbeResult
from offconv.core.errors import ConversionError
from offconv.core.formats import Category
from offconv.core.jobs import JobSnapshot, JobState
from offconv.core.naming import OutputPolicy
from offconv.core.presets import Preset, load_builtin
from offconv.core.session import Session
from offconv.gui.dialogs._kit import relative_time
from offconv.gui.dialogs.about_dialog import THIRD_PARTY, AboutDialog
from offconv.gui.dialogs.backends_dialog import BackendsDialog, BackendsTable
from offconv.gui.dialogs.first_run_dialog import FirstRunDialog
from offconv.gui.dialogs.formats_dialog import COL_FIDELITY, FormatsDialog, plain_route
from offconv.gui.dialogs.history_dialog import (
    COL_DATE,
    COL_SOURCE,
    COL_STATUS,
    COL_TARGET,
    HistoryDialog,
    human_size,
    size_change,
)
from offconv.gui.dialogs.job_details_dialog import RETRY, JobDetailsDialog, diagnostics
from offconv.gui.dialogs.preset_editor_dialog import PresetEditorDialog, route_for
from offconv.gui.dialogs.settings_dialog import ALL_INTEGRATION_KEYS, SettingsDialog
from offconv.gui.widgets.ui_kit import Pill

pytestmark = pytest.mark.gui


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

@pytest.fixture
def session(settings_path):
    """A real session whose settings, presets, history and logs all live under ``tmp_path``."""
    events: list = []
    built = Session.build(events.append, settings_path=settings_path)
    for backend in BUILTIN_BACKENDS:
        built.backends.force(backend.id, ProbeResult(True, version="1.0", path="C:/fake/tool.exe"))
    try:
        yield built
    finally:
        built.close()


@pytest.fixture(autouse=True)
def _turkish(session):
    previous = i18n.get_language()
    i18n.set_language("tr")
    yield
    i18n.set_language(previous)


def make_snapshot(session, tmp_path: Path, *, failed: bool = True) -> JobSnapshot:
    """A finished job the details dialog and the history can be fed with."""
    source = tmp_path / "notes.docx"
    source.write_bytes(b"x" * 2048)
    output = tmp_path / "notes.pdf"
    output.write_bytes(b"y" * 512)
    route = session.registry.resolve("docx", "pdf")
    error = ConversionError("Word yanit vermedi.", hint="Gizli bir iletisim kutusu olabilir.",
                            detail="HRESULT 0x800706BE\ntraceback line 2", kind="timeout",
                            code="timeout") if failed else None
    return JobSnapshot(
        id="ab12cd34",
        inputs=(source,),
        source_format="docx",
        category=Category.DOCUMENT,
        target="pdf",
        op=None,
        route=route,
        route_text=route.describe() if route else "",
        options={"office_word": {"bookmarks": "headings"}},
        output_policy=OutputPolicy(),
        preset_id="word-pdf",
        planned_outputs=(output,),
        state=JobState.FAILED if failed else JobState.DONE,
        progress=1.0,
        step_index=0,
        step_count=1,
        message="",
        outputs=() if failed else (output,),
        error=error,
        attempts=1,
        warnings=("warn.extension_mismatch",),
        size_in=2048,
        size_out=0 if failed else 512,
        queued_at=time.time() - 10,
        started_at=time.time() - 8,
        finished_at=time.time() - 1,
        log_tail=("11:20:01 word: opening", "11:20:09 word: timeout"),
    )


# --------------------------------------------------------------------------- #
# Every dialog constructs, retranslates and closes
# --------------------------------------------------------------------------- #

DIALOGS = (SettingsDialog, BackendsDialog, FormatsDialog, HistoryDialog, JobDetailsDialog,
           PresetEditorDialog, FirstRunDialog, AboutDialog)


@pytest.mark.parametrize("cls", DIALOGS, ids=[cls.__name__ for cls in DIALOGS])
def test_a_dialog_constructs_retranslates_and_closes(qtbot, session, cls):
    dialog = cls(None, session)
    qtbot.addWidget(dialog)
    assert isinstance(dialog, QDialog)
    assert dialog.windowTitle()
    turkish = dialog.windowTitle()
    i18n.set_language("en")
    dialog.retranslate()
    assert dialog.windowTitle()
    i18n.set_language("tr")
    dialog.retranslate()
    assert dialog.windowTitle() == turkish
    assert dialog.close()


@pytest.mark.parametrize("cls", DIALOGS, ids=[cls.__name__ for cls in DIALOGS])
def test_a_dialog_offers_the_open_class_method(cls):
    """The widget contract names ``open(parent, session, **kw)``; it shadows Qt's own slot."""
    assert isinstance(inspect.getattr_static(cls, "open"), classmethod)
    assert callable(getattr(cls, "retranslate", None))


def test_a_rejected_dialog_returns_nothing(qtbot, session):
    dialog = HistoryDialog(None, session)
    qtbot.addWidget(dialog)
    dialog.reject()
    assert dialog.result_value() is None


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #

def test_the_settings_dialog_has_the_six_pages_in_a_navigation_list(qtbot, session):
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    assert dialog.nav.count() == dialog.pages.count() == 6
    titles = [dialog.nav.item(i).text() for i in range(6)]
    assert titles == [i18n.t(key) for key in ("forms.settings.tab_general", "forms.settings.tab_output",
                                              "forms.settings.tab_performance", "forms.settings.tab_tools",
                                              "forms.settings.tab_integration",
                                              "forms.settings.tab_advanced")]
    assert all(not dialog.nav.item(i).icon().isNull() for i in range(6))
    dialog.show_page("integration")
    assert dialog.pages.currentIndex() == dialog.page_ids().index("integration")


def test_every_settings_row_has_a_title_and_help(qtbot, session):
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    for row, _title_key, help_key in dialog._rows:
        assert row.title_label.text()
        assert help_key and row.help_label.text() and row.help_label.text() != help_key


def test_the_settings_dialog_loads_and_collects_without_saving(qtbot, session, tmp_path):
    session.settings.cpu_workers = 3
    session.settings.theme = "dark"
    session.settings.output = OutputPolicy(subdir_name="donusen")
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    assert dialog.cpu_workers.value() == 3
    assert dialog.theme.currentData() == "dark"
    assert dialog.output.policy().subdir_name == "donusen"

    dialog.cpu_workers.setValue(5)
    dialog.sound.setChecked(False)
    collected = type(session.settings)()
    dialog.collect(collected)
    assert collected.cpu_workers == 5 and collected.sound_when_done is False
    assert session.settings.cpu_workers == 3, "collect() must not touch the live settings"


def test_the_language_applies_live(qtbot, session):
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    dialog.language.setCurrentIndex(dialog.language.findData("en"))
    assert i18n.get_language() == "en"
    assert dialog.row_title(dialog.sound) == i18n.t("forms.settings.sound")
    assert dialog.nav.item(0).text() == i18n.t("forms.settings.tab_general")


def test_integration_is_reported_not_performed(qtbot, session):
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    assert set(dialog.integration_checks) == {key for key, _label in ALL_INTEGRATION_KEYS}
    dialog.set_integration({"start_menu": True})
    assert dialog.integration()["start_menu"] is True
    with qtbot.waitSignal(dialog.integrationChanged, timeout=1000) as blocker:
        dialog.integration_checks["desktop"].setChecked(True)
    assert blocker.args[0]["desktop"] is True

    dialog.remove_all.setEnabled(True)          # a Store-Python machine ships it disabled
    with qtbot.waitSignal(dialog.integrationRemoveAllRequested, timeout=1000):
        dialog.remove_all.click()


def test_integration_rows_show_the_live_status(qtbot, session):
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    dialog.set_integration({"start_menu": True})
    pills = dialog.integration_status
    assert pills["start_menu"].text() == i18n.t("forms.settings.integration_installed")
    assert pills["start_menu"].state() == "success"
    assert pills["desktop"].text() == i18n.t("forms.settings.integration_not_installed")
    for check in dialog.integration_checks.values():
        check.setEnabled(True)                  # Store Python ships them disabled
    dialog.integration_checks["desktop"].setChecked(True)
    dialog.integration_checks["start_menu"].setChecked(False)
    assert pills["desktop"].text() == i18n.t("forms.settings.integration_will_install")
    assert pills["start_menu"].text() == i18n.t("forms.settings.integration_will_remove")
    dialog.set_integration({"desktop": True})   # what the shell does after Apply
    assert pills["desktop"].text() == i18n.t("forms.settings.integration_installed")
    assert pills["start_menu"].text() == i18n.t("forms.settings.integration_not_installed")


def test_store_python_cannot_register_anything(qtbot, session):
    """Section 6.10: no shortcut and no registry key is written from a Store Python."""
    from offconv import paths

    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    store = paths.is_store_python()
    assert all(check.isEnabled() is not store for check in dialog.integration_checks.values())
    assert dialog.remove_all.isEnabled() is not store
    assert dialog.store_notice.isHidden() is not store      # the tab itself may not be the current one


def test_apply_writes_the_settings_file(qtbot, session, settings_path):
    dialog = SettingsDialog(None, session)
    qtbot.addWidget(dialog)
    dialog.media_workers.setValue(4)
    dialog.apply()
    assert session.settings.media_workers == 4
    assert settings_path.is_file()
    assert '"media_workers": 4' in settings_path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Backends
# --------------------------------------------------------------------------- #

def test_the_backends_dialog_has_one_card_per_backend(qtbot, session):
    dialog = BackendsDialog(None, session)
    qtbot.addWidget(dialog)
    assert set(dialog.table.cards) == set(session.backends.ids())
    names = {card.name_label.text() for card in dialog.table.cards.values()}
    assert session.backends.label("ffmpeg") in names
    card = dialog.table.cards["ffmpeg"]
    assert card.status_pill.text() == i18n.t("forms.backends.available")
    assert card.path_field.path() == "C:/fake/tool.exe"
    assert "1.0" in card.version_label.text()
    assert card.hint.isHidden()


def test_a_missing_backend_shows_its_status_and_hint(qtbot, session):
    session.backends.force("ffmpeg", ProbeResult(False, reason="backend.missing.ffmpeg"))
    table = BackendsTable(session.backends, None)
    qtbot.addWidget(table)
    card = table.cards["ffmpeg"]
    assert card.status_pill.text() == i18n.t("forms.backends.missing")
    assert card.status_pill.state() == "warning"
    assert card.hint.text() == session.backends.install_hint("ffmpeg")
    assert not card.hint.isHidden()
    assert card.reason_label.text() == i18n.t("backend.missing.ffmpeg")


def test_test_reports_the_outcome_in_the_status_line(qtbot, session):
    table = BackendsTable(session.backends, None)
    qtbot.addWidget(table)
    backend_id = next(iter(table.cards))
    table.cards[backend_id].test_button.click()
    assert table.selected_backend() == backend_id
    assert session.backends.label(backend_id) in table.status.text()
    table.test_selected()
    assert session.backends.label(backend_id) in table.status.text()


def test_redetect_keeps_the_table_complete(qtbot, session):
    table = BackendsTable(session.backends, None)
    qtbot.addWidget(table)
    table.redetect()
    assert len(table.cards) == len(session.backends.ids())


# --------------------------------------------------------------------------- #
# Formats
# --------------------------------------------------------------------------- #

def test_the_formats_dialog_lists_the_targets_of_a_source(qtbot, session):
    dialog = FormatsDialog(None, session, source="docx")
    qtbot.addWidget(dialog)
    assert dialog.source() == "docx"
    assert dialog.table.rowCount() == len(session.registry.targets_for("docx"))
    targets = [dialog.table.item(row, 0).text() for row in range(dialog.table.rowCount())]
    assert any("PDF" in text.upper() for text in targets)
    assert all(dialog.table.cellWidget(row, COL_FIDELITY) is not None for row in range(dialog.table.rowCount()))


def test_a_route_reads_in_plain_words(session):
    direct = session.registry.resolve("docx", "pdf")
    assert plain_route(direct) == i18n.t("forms.formats.route_direct",
                                         tool=i18n.t("backend.label.office.word"))
    chain = next(info.route for info in session.registry.targets_for("pptx") if info.route.is_chain)
    words = plain_route(chain)
    assert chain.steps[0].target.upper() in words and "->" not in words


def test_switching_the_source_leaves_no_stale_chips(qtbot, session):
    dialog = FormatsDialog(None, session, source="pptx")
    qtbot.addWidget(dialog)
    dialog.set_source("srt")
    qtbot.wait(10)
    cells = dialog.table.viewport().findChildren(QWidget, "tableCell")
    assert len(cells) <= 2 * dialog.table.rowCount()


def test_a_dropped_file_selects_its_format(qtbot, session, tmp_path):
    dialog = FormatsDialog(None, session, source="docx")
    qtbot.addWidget(dialog)
    dialog.set_source_from_file(str(tmp_path / "clip.mp4"))
    assert dialog.source() == "mp4"


def test_copy_as_markdown_produces_a_table(qtbot, session):
    dialog = FormatsDialog(None, session, source="srt")
    qtbot.addWidget(dialog)
    markdown = dialog.markdown()
    lines = markdown.splitlines()
    assert lines[0].startswith("|") and set(lines[1]) <= set("|-")
    assert len(lines) == 2 + dialog.table.rowCount()
    dialog.copy_markdown()          # must not raise without a real clipboard owner


def test_an_unroutable_source_says_so(qtbot, session):
    dialog = FormatsDialog(None, session, source="iso")
    qtbot.addWidget(dialog)
    if not session.registry.targets_for("iso"):
        assert dialog._empty.isVisibleTo(dialog)
        assert not dialog._copy_button.isEnabled()


# --------------------------------------------------------------------------- #
# History
# --------------------------------------------------------------------------- #

def test_the_history_dialog_shows_a_recorded_job(qtbot, session, tmp_path):
    session.history.add(make_snapshot(session, tmp_path, failed=False))
    dialog = HistoryDialog(None, session)
    qtbot.addWidget(dialog)
    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, COL_SOURCE).text() == "notes.docx"
    assert dialog.table.item(0, COL_TARGET).text().startswith("PDF")
    status = dialog.table.item(0, COL_STATUS).data(Qt.ItemDataRole.AccessibleTextRole)
    assert status == i18n.t("job.state.done")
    pill = dialog.table.cellWidget(0, COL_STATUS).findChild(Pill)
    assert pill.text() == status and pill.state() == "done"
    assert dialog.table.item(0, COL_DATE).text() == i18n.t("forms.time.just_now")


def test_the_history_filters_by_status_and_type(qtbot, session, tmp_path):
    session.history.add(make_snapshot(session, tmp_path, failed=False))
    dialog = HistoryDialog(None, session)
    qtbot.addWidget(dialog)
    dialog._status_filter.setCurrentIndex(dialog._status_filter.findData("failed"))
    assert dialog.table.rowCount() == 0 and dialog._empty.isVisibleTo(dialog)
    dialog._status_filter.setCurrentIndex(dialog._status_filter.findData("done"))
    assert dialog.table.rowCount() == 1
    dialog._type_filter.setCurrentIndex(dialog._type_filter.findData("image"))
    assert dialog.table.rowCount() == 0
    dialog._type_filter.setCurrentIndex(dialog._type_filter.findData("document"))
    assert dialog.table.rowCount() == 1


def test_relative_times_read_naturally():
    now = 1_800_000_000.0
    assert relative_time(now - 5, now) == i18n.t("forms.time.just_now")
    assert relative_time(now - 600, now) == i18n.t("forms.time.minutes_ago", n=10)
    assert relative_time(None) == "-"
    assert relative_time(now - 40 * 86400, now)[:2].isdigit()


def test_the_search_box_filters(qtbot, session, tmp_path):
    session.history.add(make_snapshot(session, tmp_path, failed=False))
    dialog = HistoryDialog(None, session)
    qtbot.addWidget(dialog)
    dialog._search.setText("notes")
    assert dialog.table.rowCount() == 1
    dialog._search.setText("nothing-like-this")
    assert dialog.table.rowCount() == 0
    assert dialog._empty.isVisibleTo(dialog)


def test_rerun_accepts_with_the_engine_payload(qtbot, session, tmp_path):
    session.history.add(make_snapshot(session, tmp_path, failed=False))
    dialog = HistoryDialog(None, session)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    dialog.rerun()
    payload = dialog.result_value()
    assert payload["target"] == "pdf"
    assert payload["preset"] == "word-pdf"
    assert [p.name for p in payload["inputs"]] == ["notes.docx"]
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_an_empty_history_is_not_an_error(qtbot, session):
    dialog = HistoryDialog(None, session)
    qtbot.addWidget(dialog)
    assert dialog.table.rowCount() == 0
    assert dialog.selected_row() is None
    dialog.copy_path()          # no selection: must be a no-op, not a crash


def test_the_size_column_reads_as_a_change():
    assert human_size(0) == "-"
    assert human_size(2048) == "2.0 KB"
    assert size_change(1000, 500) == "1000 B -> 500 B (-50 %)"


# --------------------------------------------------------------------------- #
# Job details
# --------------------------------------------------------------------------- #

def test_the_job_details_dialog_shows_the_error(qtbot, session, tmp_path):
    snapshot = make_snapshot(session, tmp_path)
    dialog = JobDetailsDialog(None, session, snapshot=snapshot)
    qtbot.addWidget(dialog)
    assert dialog._values["forms.job.message"].text() == snapshot.error.message
    assert dialog._values["forms.job.hint"].text() == snapshot.error.hint
    assert dialog._values["forms.job.route"].text() == snapshot.route_text
    assert "0x800706BE" in dialog._detail.toPlainText()
    assert "word: timeout" in dialog._log.toPlainText()


def test_the_backend_versions_come_from_the_route(qtbot, session, tmp_path):
    snapshot = make_snapshot(session, tmp_path)
    dialog = JobDetailsDialog(None, session, snapshot=snapshot)
    qtbot.addWidget(dialog)
    assert set(dialog.backend_versions()) == set(snapshot.route.requires)
    if snapshot.route.requires:
        assert "1.0" in dialog._values["forms.job.backends"].text()


def test_copy_diagnostics_covers_every_field(qtbot, session, tmp_path):
    snapshot = make_snapshot(session, tmp_path)
    report = diagnostics(snapshot, {"office.word": "16.0"})
    assert "job: ab12cd34" in report
    assert snapshot.error.message in report
    assert "code: timeout (timeout)" in report
    assert "office.word=16.0" in report
    assert "word: timeout" in report
    dialog = JobDetailsDialog(None, session, snapshot=snapshot)
    qtbot.addWidget(dialog)
    dialog.copy_diagnostics()


def test_retry_accepts_with_the_retry_marker(qtbot, session, tmp_path):
    dialog = JobDetailsDialog(None, session, snapshot=make_snapshot(session, tmp_path))
    qtbot.addWidget(dialog)
    dialog._retry_button.click()
    assert dialog.result_value() == RETRY
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_without_a_snapshot_the_dialog_is_still_usable(qtbot, session):
    dialog = JobDetailsDialog(None, session)
    qtbot.addWidget(dialog)
    assert dialog.diagnostics_text() == ""
    assert not dialog._retry_button.isEnabled()


# --------------------------------------------------------------------------- #
# Preset editor
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("preset", load_builtin(), ids=[p.id for p in load_builtin()])
def test_a_builtin_preset_round_trips_without_loss(qtbot, session, preset):
    dialog = PresetEditorDialog(None, session, preset=preset)
    qtbot.addWidget(dialog)
    assert dialog.preset().to_dict() == preset.to_dict()


def test_the_editor_loads_the_preset_into_its_widgets(qtbot, session):
    preset = next(p for p in load_builtin() if p.id == "handout-6")
    dialog = PresetEditorDialog(None, session, preset=preset)
    qtbot.addWidget(dialog)
    assert dialog._id_edit.text() == "handout-6"
    assert dialog._name_tr.text() == preset.name["tr"]
    assert dialog._name_en.text() == preset.name["en"]
    assert dialog._target.currentData() == "pdf"
    assert dialog.categories() == ["presentation"]
    assert dialog._hotkey.currentData() == 2


def test_editing_an_option_keeps_everything_else(qtbot, session):
    preset = next(p for p in load_builtin() if p.id == "heic-jpg")
    dialog = PresetEditorDialog(None, session, preset=preset)
    qtbot.addWidget(dialog)
    assert dialog._converter_id == "images"
    assert dialog._options.values()["quality"] == 90

    dialog._options._fields["quality"].spin.setValue(70)
    options = dialog.preset().options
    assert options["images"]["quality"] == 70
    assert options["images"]["keep_metadata"] is True      # pinned by the preset, kept
    assert options["images"]["auto_orient"] is True        # not in the schema, carried over verbatim
    assert set(options) == set(preset.options)


def test_editing_adds_the_values_that_left_their_default(qtbot, session):
    preset = next(p for p in load_builtin() if p.id == "heic-jpg")
    dialog = PresetEditorDialog(None, session, preset=preset)
    qtbot.addWidget(dialog)
    schema = dialog._options.schema()
    untouched = {key for key, value in schema.defaults().items() if key not in preset.options["images"]}

    dialog._options._fields["quality"].spin.setValue(70)
    written = dialog.preset().options["images"]
    assert not (untouched & set(written)), "a value still at its default is not persisted"


def test_an_untouched_options_form_never_rewrites_the_preset(qtbot, session):
    preset = next(p for p in load_builtin() if p.id == "avi-mp4")
    dialog = PresetEditorDialog(None, session, preset=preset)
    qtbot.addWidget(dialog)
    dialog._name_tr.setText("AVI -> MP4 (yeni ad)")
    assert dialog.preset().options == preset.options


def test_a_blank_editor_starts_empty(qtbot, session):
    dialog = PresetEditorDialog(None, session)
    qtbot.addWidget(dialog)
    fresh = dialog.preset()
    assert fresh.id == "" and fresh.categories == [] and fresh.options == {}
    assert fresh.output is None and fresh.builtin is False


def test_accept_refuses_an_unusable_id(qtbot, session):
    dialog = PresetEditorDialog(None, session)
    qtbot.addWidget(dialog)
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert dialog._note.text() == i18n.t("forms.preset_editor.bad_id")
    dialog._id_edit.setText("benim-onayarim")
    dialog._name_tr.setText("Benim")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_the_output_override_is_off_until_asked_for(qtbot, session):
    dialog = PresetEditorDialog(None, session)
    qtbot.addWidget(dialog)
    assert dialog.preset().output is None
    dialog._output_override.setChecked(True)
    assert isinstance(dialog.preset().output, OutputPolicy)


def test_a_saved_preset_survives_the_store(qtbot, session, tmp_path):
    dialog = PresetEditorDialog(None, session, preset=next(p for p in load_builtin() if p.id == "srt-vtt"))
    qtbot.addWidget(dialog)
    edited = dialog.preset()
    edited.id = "srt-vtt-kopya"
    path = session.presets.save(edited)
    assert path.is_file()
    reloaded = Preset.from_dict(dialog.preset().to_dict())
    assert reloaded.target == "vtt"


def test_route_for_finds_a_representative_route(session):
    route = route_for(session.registry, "pdf", None, ["presentation"])
    assert route is not None and route.target == "pdf"
    assert route_for(session.registry, "pdf", "compress", ["pdf"]) is not None


# --------------------------------------------------------------------------- #
# First run and about
# --------------------------------------------------------------------------- #

def test_the_first_run_dialog_collects_choices_only(qtbot, session):
    dialog = FirstRunDialog(None, session)
    qtbot.addWidget(dialog)
    value = dialog.result_value()
    assert value["language"] in ("tr", "en")
    assert set(value["integration"]) == {"start_menu", "desktop", "send_to", "context_menu"}
    assert all(isinstance(flag, bool) for flag in value["integration"].values())


def test_the_first_run_language_applies_live(qtbot, session):
    dialog = FirstRunDialog(None, session)
    qtbot.addWidget(dialog)
    dialog._language.setCurrentIndex(dialog._language.findData("en"))
    assert i18n.get_language() == "en"
    assert dialog._intro.text() == i18n.t("forms.first_run.intro")
    assert dialog.language() == "en"


def test_the_about_dialog_names_the_version_and_the_licences(qtbot, session):
    from offconv import APP_NAME, __version__

    dialog = AboutDialog(None, session)
    qtbot.addWidget(dialog)
    assert __version__ in dialog.windowTitle()
    assert dialog._title.text() == APP_NAME
    text = dialog.third_party_text()
    assert len(text.splitlines()) == len(THIRD_PARTY) == dialog._third_party.rowCount()
    assert "AGPL" in text or "AGPL" in dialog._license.text() or "Affero" in dialog._license.text()
    assert "github.com" in dialog._link.text()
