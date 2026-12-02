"""Office COM backend tests (DESIGN 4.10 and 9.5).

Everything that creates a COM object is marked ``office`` and therefore only runs with
``OFFCONV_TEST_OFFICE=1`` *and* the three ProgIDs registered (see ``tests/conftest.py``).
The rules that do not need Office - constants, ownership bookkeeping, the MOTW scratch copy,
the call watchdog and the retry policy - are exercised with stubs and always run.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from pathlib import Path

import pytest

from offconv.backends import office
from offconv.core import errors
from offconv.core.jobs import CancelToken

WINDOWS = os.name == "nt"


class FakeCOMError(Exception):
    """Shaped like ``comtypes.COMError(hresult, text, details)``."""

    def __init__(self, hresult: int, text: str = "", details: tuple = ()) -> None:
        super().__init__(hresult, text, details)
        self.hresult = hresult
        self.text = text
        self.details = details


class Recorder:
    """Records every attribute assignment, including dotted ones (``Options.SaveNormalPrompt``)."""

    def __init__(self, name: str = "app", log: list | None = None) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_log", log if log is not None else [])
        object.__setattr__(self, "_children", {})

    def __getattr__(self, item: str):
        children = object.__getattribute__(self, "_children")
        if item not in children:
            children[item] = Recorder(f"{object.__getattribute__(self, '_name')}.{item}",
                                      object.__getattribute__(self, "_log"))
        return children[item]

    def __setattr__(self, key: str, value) -> None:
        object.__getattribute__(self, "_log").append(
            (f"{object.__getattribute__(self, '_name')}.{key}", value))

    @property
    def assignments(self) -> list:
        return object.__getattribute__(self, "_log")


def _stub_app(cls, settings, *, owned_pid: int | None = 4242):
    app = cls(settings)
    app.app = Recorder()
    app.owned_pid = owned_pid
    return app


# --------------------------------------------------------------------------- #
# Constants (Section 4.10)
# --------------------------------------------------------------------------- #

def test_word_constants() -> None:
    assert (office.WD.wdFormatDocument97, office.WD.wdFormatRTF, office.WD.wdFormatUnicodeText) == (0, 6, 7)
    assert (office.WD.wdFormatFilteredHTML, office.WD.wdFormatDocumentDefault) == (10, 16)
    assert (office.WD.wdFormatPDF, office.WD.wdFormatXPS, office.WD.wdFormatOpenDocumentText) == (17, 18, 23)
    assert (office.WD.wdExportFormatPDF, office.WD.wdExportFormatXPS) == (17, 18)
    assert (office.WD.wdExportOptimizeForPrint, office.WD.wdExportOptimizeForOnScreen) == (0, 1)
    assert (office.WD.wdExportAllDocument, office.WD.wdExportFromTo) == (0, 3)
    assert (office.WD.wdExportDocumentContent, office.WD.wdExportDocumentWithMarkup) == (0, 7)
    assert (office.WD.wdExportCreateNoBookmarks, office.WD.wdExportCreateHeadingBookmarks) == (0, 1)
    assert office.WD.wdAlertsNone == 0
    assert office.MSO.msoEncodingUTF8 == 65001


def test_powerpoint_constants() -> None:
    assert (office.PP.ppSaveAsPresentation, office.PP.ppSaveAsJPG, office.PP.ppSaveAsPNG) == (1, 17, 18)
    assert (office.PP.ppSaveAsOpenXMLPresentation, office.PP.ppSaveAsOpenXMLShow) == (24, 28)
    assert (office.PP.ppSaveAsPDF, office.PP.ppSaveAsXPS) == (32, 33)
    assert (office.PP.ppSaveAsOpenDocumentPresentation, office.PP.ppSaveAsWMV, office.PP.ppSaveAsMP4) == \
        (35, 37, 39)
    assert (office.PP.ppFixedFormatTypeXPS, office.PP.ppFixedFormatTypePDF) == (1, 2)
    assert (office.PP.ppFixedFormatIntentScreen, office.PP.ppFixedFormatIntentPrint) == (1, 2)
    assert (office.PP.ppPrintHandoutVerticalFirst, office.PP.ppPrintHandoutHorizontalFirst) == (1, 2)
    assert (office.PP.ppPrintOutputSlides, office.PP.ppPrintOutputTwoSlideHandouts,
            office.PP.ppPrintOutputThreeSlideHandouts, office.PP.ppPrintOutputSixSlideHandouts,
            office.PP.ppPrintOutputNotesPages, office.PP.ppPrintOutputOutline,
            office.PP.ppPrintOutputFourSlideHandouts, office.PP.ppPrintOutputNineSlideHandouts,
            office.PP.ppPrintOutputOneSlideHandouts) == (1, 2, 3, 4, 5, 6, 8, 9, 10)
    assert (office.PP.ppPrintAll, office.PP.ppPrintSlideRange) == (1, 4)
    assert (office.PP.ppPrintColor, office.PP.ppPrintBlackAndWhite,
            office.PP.ppPrintPureBlackAndWhite) == (1, 2, 3)
    assert office.PP.ppAlertsNone == 1
    assert (office.PP.ppMediaTaskStatusDone, office.PP.ppMediaTaskStatusFailed) == (3, 4)
    assert (office.MSO.msoTrue, office.MSO.msoFalse) == (-1, 0)


def test_excel_constants() -> None:
    assert (office.XL.xlTypePDF, office.XL.xlTypeXPS) == (0, 1)
    assert (office.XL.xlQualityStandard, office.XL.xlQualityMinimum) == (0, 1)
    assert (office.XL.xlOpenXMLWorkbook, office.XL.xlOpenXMLWorkbookMacroEnabled) == (51, 52)
    assert (office.XL.xlExcel8, office.XL.xlOpenDocumentSpreadsheet) == (56, 60)
    assert office.XL.xlCSVUTF8 == 62      # NEVER 6 (ANSI)
    assert (office.XL.xlHtml, office.XL.xlUnicodeText) == (44, 42)
    assert (office.XL.xlPortrait, office.XL.xlLandscape) == (1, 2)
    assert office.MSO.msoAutomationSecurityForceDisable == 3


# --------------------------------------------------------------------------- #
# Registry probe
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("value", "expected"), [
    ("word", "word"), ("Word", "word"), ("office.word", "word"), ("Word.Application", "word"),
    ("POWERPOINT", "powerpoint"), ("office.excel", "excel"),
])
def test_normalize_app_id(value, expected) -> None:
    assert office.normalize_app_id(value) == expected


@pytest.mark.parametrize("value", ["", "outlook", "office.outlook", None])
def test_normalize_app_id_rejects_others(value) -> None:
    with pytest.raises(ValueError):
        office.normalize_app_id(value)


@pytest.mark.parametrize(("raw", "expected"), [
    ('"C:\\Program Files\\Office16\\WINWORD.EXE" /Automation', "C:\\Program Files\\Office16\\WINWORD.EXE"),
    ("C:\\Office16\\POWERPNT.EXE /AUTOMATION", "C:\\Office16\\POWERPNT.EXE"),
    ("C:\\Office16\\EXCEL.EXE", "C:\\Office16\\EXCEL.EXE"),
])
def test_parse_local_server(raw, expected) -> None:
    assert office._parse_local_server(raw) == expected


def test_probe_reports_missing_office(monkeypatch, app_settings) -> None:
    monkeypatch.setattr(office, "registration", lambda app_id, refresh=False: None)
    result = office.probe(app_settings, "word")
    assert result.available is False and result.reason == "backend.missing.office.word"


def test_probe_rejects_an_unknown_application(app_settings) -> None:
    assert office.probe(app_settings, "outlook").available is False


@pytest.mark.skipif(not office.is_registered("word"), reason="Office is not registered on this machine")
def test_probe_reads_the_registry_without_com(app_settings) -> None:
    """The probe MUST NOT create a COM object (Section 4.3)."""
    before = office.pids_of(office.EXE_NAMES["word"])
    result = office.probe(app_settings, "word")
    assert result.available and result.path.lower().endswith("winword.exe")
    assert result.extra["progid"] == "Word.Application"
    assert office.pids_of(office.EXE_NAMES["word"]) == before


# --------------------------------------------------------------------------- #
# detach_com_pointer()
# --------------------------------------------------------------------------- #

class _FakeDispatch:
    """Shaped like ``comtypes.client.lazybind.Dispatch``: several pointers into one server."""

    def __init__(self) -> None:
        self.__dict__["_comobj"] = ctypes.c_void_p(0x1000)
        self.__dict__["_tinfo"] = ctypes.c_void_p(0x2000)
        self.__dict__["_tcomp"] = ctypes.c_void_p(0x3000)
        self.__dict__["_tdesc"] = {"not": "a pointer"}


def test_detach_com_pointer_zeroes_every_pointer_of_a_wrapper() -> None:
    """A dynamic wrapper holds _comobj plus ITypeInfo/ITypeComp - all must be detached."""
    obj = _FakeDispatch()
    assert office.detach_com_pointer(obj) == 3
    for name in ("_comobj", "_tinfo", "_tcomp"):
        assert not obj.__dict__[name], f"{name} still points somewhere"
    assert obj.__dict__["_tdesc"] == {"not": "a pointer"}
    assert office.detach_com_pointer(obj) == 0      # already detached, nothing left to do


def test_detach_com_pointer_handles_a_bare_pointer_and_other_objects() -> None:
    pointer = ctypes.c_void_p(0x4000)
    assert office.detach_com_pointer(pointer) == 1
    assert not pointer
    assert office.detach_com_pointer(object()) == 0
    assert office.detach_com_pointer(None) == 0


# --------------------------------------------------------------------------- #
# configure() / restore()
# --------------------------------------------------------------------------- #

def test_word_configure(app_settings) -> None:
    app = _stub_app(office.WordApp, app_settings)
    app.configure()
    assigned = dict(app.app.assignments)
    assert assigned["app.Visible"] is False
    assert assigned["app.DisplayAlerts"] == office.WD.wdAlertsNone
    assert assigned["app.AutomationSecurity"] == office.MSO.msoAutomationSecurityForceDisable
    assert assigned["app.Options.SaveNormalPrompt"] is False


def test_powerpoint_never_assigns_visible(app_settings) -> None:
    """Section 4.10 rule 3: PowerPoint rejects ``Visible`` ("hiding is not allowed")."""
    app = _stub_app(office.PowerPointApp, app_settings)
    app.settings.minimize_office_windows = False
    app.configure()
    keys = [name for name, _ in app.app.assignments]
    assert not any(key.endswith(".Visible") for key in keys), keys
    assigned = dict(app.app.assignments)
    assert assigned["app.DisplayAlerts"] == office.PP.ppAlertsNone
    assert assigned["app.AutomationSecurity"] == office.MSO.msoAutomationSecurityForceDisable


def test_excel_configure(app_settings) -> None:
    app = _stub_app(office.ExcelApp, app_settings)
    app.configure()
    assigned = dict(app.app.assignments)
    assert assigned["app.Visible"] is False
    assert assigned["app.DisplayAlerts"] is False
    assert assigned["app.ScreenUpdating"] is False
    assert assigned["app.AskToUpdateLinks"] is False


def test_an_attached_instance_is_restored(app_settings) -> None:
    app = _stub_app(office.ExcelApp, app_settings, owned_pid=None)
    app.configure()
    assert app._saved, "an attached instance must remember the previous values"
    app.restore()
    assert not app._saved
    keys = [name for name, _ in app.app.assignments]
    assert keys.count("app.DisplayAlerts") == 2      # configured, then restored


# --------------------------------------------------------------------------- #
# call(): watchdog and RPC_E_CALL_REJECTED retries
# --------------------------------------------------------------------------- #

def test_call_returns_the_value(app_settings) -> None:
    app = _stub_app(office.WordApp, app_settings)
    assert app.call(lambda: 42, timeout=5) == 42


def test_call_retries_a_rejected_call(app_settings, monkeypatch) -> None:
    """Section 4.10 rule 8: 5 retries with a 1 s backoff before the error surfaces."""
    monkeypatch.setattr(office, "CALL_REJECTED_BACKOFF_S", 0.01)
    app = _stub_app(office.WordApp, app_settings)
    attempts: list[int] = []

    def busy_twice():
        attempts.append(1)
        if len(attempts) < 3:
            raise FakeCOMError(errors.HRESULT_CALL_REJECTED, "Call was rejected by callee.")
        return "done"

    assert app.call(busy_twice, timeout=5) == "done"
    assert len(attempts) == 3


def test_call_gives_up_after_the_retry_budget(app_settings, monkeypatch) -> None:
    monkeypatch.setattr(office, "CALL_REJECTED_BACKOFF_S", 0.01)
    app = _stub_app(office.WordApp, app_settings)
    attempts: list[int] = []

    def always_busy():
        attempts.append(1)
        raise FakeCOMError(errors.HRESULT_CALL_REJECTED)

    with pytest.raises(FakeCOMError):
        app.call(always_busy, timeout=5)
    assert len(attempts) == office.CALL_REJECTED_RETRIES + 1


def test_call_does_not_retry_other_hresults(app_settings) -> None:
    app = _stub_app(office.WordApp, app_settings)
    attempts: list[int] = []

    def broken():
        attempts.append(1)
        raise FakeCOMError(errors.HRESULT_PPT_INVALID_REQUEST)

    with pytest.raises(FakeCOMError):
        app.call(broken, timeout=5)
    assert len(attempts) == 1


def test_the_call_watchdog_kills_an_owned_instance(app_settings) -> None:
    app = _stub_app(office.WordApp, app_settings)
    killed: list[int] = []
    app.kill = lambda: killed.append(1)          # type: ignore[method-assign]

    def hangs_then_fails():
        time.sleep(0.4)
        raise FakeCOMError(errors.HRESULT_RPC_SERVER_UNAVAILABLE, "The RPC server is unavailable.")

    with pytest.raises(errors.ConversionError) as excinfo:
        app.call(hangs_then_fails, timeout=0.1)
    assert excinfo.value.kind == "timeout" and excinfo.value.code == "timeout"
    assert killed, "an owned instance must be killed by the watchdog"


def test_the_call_watchdog_only_trips_the_token_when_attached(app_settings) -> None:
    app = _stub_app(office.WordApp, app_settings, owned_pid=None)
    token = CancelToken()

    def hangs_then_fails():
        time.sleep(0.4)
        raise FakeCOMError(errors.HRESULT_RPC_SERVER_UNAVAILABLE)

    with pytest.raises(errors.ConversionError):
        app.call(hangs_then_fails, timeout=0.1, cancel=token)
    assert token.is_set() and token.reason == "timeout"


def test_call_timeout_defaults_to_the_settings_value(app_settings) -> None:
    app = _stub_app(office.WordApp, app_settings)
    app.settings.office_timeout_s = 7
    assert app._timeout() == 7.0
    assert app._timeout(12) == 12.0


# --------------------------------------------------------------------------- #
# Ownership bookkeeping (cache/office_pids.json)
# --------------------------------------------------------------------------- #

def test_pid_file_records_and_forgets(settings_path) -> None:
    from offconv import paths

    assert office.pid_file() == paths.cache_dir() / "office_pids.json"
    office.record_pid("word", os.getpid())
    records = office.recorded_pids()
    assert [r["pid"] for r in records] == [os.getpid()]
    assert records[0]["app"] == "word" and records[0]["exe"] == "WINWORD.EXE"
    assert records[0]["session"] == os.getpid()
    office.forget_pid(os.getpid())
    assert office.recorded_pids() == []


def test_orphan_cleanup_never_touches_this_session(settings_path, monkeypatch) -> None:
    """A record written by the running process is ours: keep it, never kill it."""
    office.record_pid("excel", os.getpid())      # session == this process, which is alive
    monkeypatch.setattr(office, "_orphans_cleaned", False)
    monkeypatch.setattr(office, "kill_pid", lambda pid, timeout=3.0: pytest.fail("must not kill"))
    assert office.cleanup_orphans(force=True) == []
    assert [r["pid"] for r in office.recorded_pids()] == [os.getpid()]
    office.forget_pid(os.getpid())


def test_orphan_cleanup_keeps_another_running_session(settings_path, monkeypatch) -> None:
    from offconv import paths

    other = 999998
    payload = [{"app": "word", "exe": "WINWORD.EXE", "pid": 999999, "create_time": 1.0, "session": other}]
    monkeypatch.setattr(office, "_orphans_cleaned", False)
    monkeypatch.setattr(office, "pid_alive", lambda pid: pid == other)
    monkeypatch.setattr(office, "kill_pid", lambda pid, timeout=3.0: pytest.fail("must not kill"))
    (paths.cache_dir() / "office_pids.json").write_text(
        '{"schema": 1, "pids": ' + str(payload).replace("'", '"') + "}", encoding="utf-8")
    assert office.cleanup_orphans(force=True) == []
    assert len(office.recorded_pids()) == 1


def test_orphan_cleanup_only_kills_a_matching_create_time(settings_path, monkeypatch) -> None:
    from offconv import paths

    monkeypatch.setattr(office, "_orphans_cleaned", False)
    monkeypatch.setattr(office, "pid_alive", lambda pid: pid == 12345)
    monkeypatch.setattr(office, "process_create_time", lambda pid: 100.0)
    monkeypatch.setattr(office, "process_name", lambda pid: "EXCEL.EXE")
    killed_pids: list[int] = []
    monkeypatch.setattr(office, "kill_pid", lambda pid, timeout=3.0: (killed_pids.append(pid), True)[1])
    payload = ('{"schema": 1, "pids": ['
               '{"app": "word", "exe": "WINWORD.EXE", "pid": 12345, "create_time": 500.0, "session": 999998},'
               '{"app": "excel", "exe": "EXCEL.EXE", "pid": 12345, "create_time": 100.0, "session": 999997}'
               "]}")
    (paths.cache_dir() / "office_pids.json").write_text(payload, encoding="utf-8")
    # the first record matches neither the executable name nor the create time; only the second one does
    assert office.cleanup_orphans(force=True) == [12345]
    assert killed_pids == [12345]
    assert office.recorded_pids() == []


def test_cleanup_orphans_runs_once_per_process(settings_path, monkeypatch) -> None:
    monkeypatch.setattr(office, "_orphans_cleaned", False)
    assert office.cleanup_orphans() == []
    monkeypatch.setattr(office, "_read_pid_file", lambda: pytest.fail("must not read the file twice"))
    assert office.cleanup_orphans() == []


# --------------------------------------------------------------------------- #
# Mark-of-the-Web safe scratch copies (rule 5)
# --------------------------------------------------------------------------- #

@pytest.mark.skipif(not WINDOWS, reason="alternate data streams are a Windows feature")
def test_zone_identifier_helpers(tmp_path) -> None:
    downloaded = tmp_path / "downloaded.docx"
    downloaded.write_bytes(b"content")
    assert office.has_zone_identifier(downloaded) is False
    office.zone_identifier_path(downloaded).write_text("[ZoneTransfer]\nZoneId=3\n", encoding="utf-8")
    assert office.has_zone_identifier(downloaded) is True
    assert office.strip_zone_identifier(downloaded) is True
    assert office.has_zone_identifier(downloaded) is False
    assert office.strip_zone_identifier(downloaded) is False


def test_needs_scratch_copy_rules(tmp_path) -> None:
    plain = tmp_path / "plain.docx"
    plain.write_bytes(b"x")
    assert office.needs_scratch_copy(plain) is False
    assert office.needs_scratch_copy(tmp_path / "İnsan Bilgisayar.docx") is True
    assert office.needs_scratch_copy("C:/" + "a" * 250 + ".docx") is True
    assert office.needs_scratch_copy("\\\\server\\share\\ders.docx") is True


@pytest.mark.skipif(not WINDOWS, reason="alternate data streams are a Windows feature")
def test_scratch_copy_drops_the_mark_of_the_web(make_ctx, tmp_path) -> None:
    source = tmp_path / "downloaded.docx"
    source.write_bytes(b"payload")
    office.zone_identifier_path(source).write_text("[ZoneTransfer]\nZoneId=3\n", encoding="utf-8")
    ctx = make_ctx([])
    copy = office.scratch_copy(ctx, source)
    assert copy != source
    assert copy.read_bytes() == b"payload"
    assert office.has_zone_identifier(copy) is False
    assert str(copy).isascii()


def test_scratch_copy_handles_a_unicode_path(make_ctx, tmp_path) -> None:
    folder = tmp_path / "İnsan-Bilgisayar Etkileşimi"
    folder.mkdir()
    source = folder / "ders 1 (kopya).docx"
    source.write_bytes(b"payload")
    ctx = make_ctx([])
    copy = office.scratch_copy(ctx, source)
    assert str(copy).isascii() and copy.read_bytes() == b"payload"


def test_scratch_copy_leaves_a_plain_path_alone(make_ctx, tmp_path) -> None:
    source = tmp_path / "plain.docx"
    source.write_bytes(b"payload")
    ctx = make_ctx([])
    assert office.scratch_copy(ctx, source) == source
    assert office.scratch_copy(ctx, source, always=True) != source


# --------------------------------------------------------------------------- #
# Lane wiring
# --------------------------------------------------------------------------- #

class StubApp:
    """Stands in for a real :class:`OfficeApp` in the lane tests."""

    def __init__(self, app_id: str, settings=None) -> None:
        self.app_id = app_id
        self.settings = settings
        self.started = 0
        self.quits = 0
        self.kills = 0
        self.owned_pid = 111
        self.app = object()

    @property
    def running(self) -> bool:
        return self.app is not None

    def ensure_started(self):
        self.started += 1
        return self

    def quit(self) -> None:
        self.quits += 1
        self.app = None

    def kill(self) -> None:
        self.kills += 1
        self.app = None


@pytest.fixture
def stub_apps(monkeypatch):
    made: list[StubApp] = []

    def factory(app_id, settings=None):
        app = StubApp(office.normalize_app_id(app_id), settings)
        made.append(app)
        return app

    monkeypatch.setattr(office, "create_app", factory)
    return made


def test_lane_provider_creates_once_and_reuses(app_settings, stub_apps) -> None:
    lane = office.OfficeLane("word", app_settings)
    first = lane.provider("word")
    second = lane.provider("office.word")
    assert first is second and len(stub_apps) == 1
    assert first.started == 2               # ensure_started is cheap and idempotent


def test_lane_provider_refuses_another_application(app_settings, stub_apps) -> None:
    lane = office.OfficeLane("word", app_settings)
    with pytest.raises(errors.ConversionError) as excinfo:
        lane.provider("excel")
    assert excinfo.value.kind == "backend_missing"
    with pytest.raises(errors.ConversionError):
        lane.provider("outlook")


def test_lane_reset_idle_and_shutdown_quit_the_instance(app_settings, stub_apps) -> None:
    lane = office.OfficeLane("powerpoint", app_settings)
    app = lane.provider("powerpoint")
    lane.reset()
    assert app.quits == 1 and lane.app is None
    lane.idle()                              # nothing running: harmless
    assert app.quits == 1
    lane.provider("powerpoint")
    lane.shutdown()
    assert stub_apps[-1].quits == 1


def test_lane_force_kill_does_not_quit_politely(app_settings, stub_apps) -> None:
    lane = office.OfficeLane("excel", app_settings)
    app = lane.provider("excel")
    lane.force_kill()
    assert app.kills == 1 and app.quits == 0 and lane.app is None


def test_attach_lanes_wires_only_office_lanes(app_settings, monkeypatch) -> None:
    from offconv.core.lanes import PoolLane, StaLane

    monkeypatch.setattr(office, "cleanup_orphans", lambda **kw: [])
    lanes = {"cpu": PoolLane("cpu", 1), "office.word": StaLane("office.word"),
             "office.excel": StaLane("office.excel")}
    try:
        attached = office.attach_lanes(lanes, app_settings)
        assert set(attached) == {"office.word", "office.excel"}
        assert lanes["cpu"].hooks.provider is None
        for name in ("office.word", "office.excel"):
            hooks = lanes[name].hooks
            assert hooks.provider and hooks.reset and hooks.force_kill and hooks.shutdown and hooks.idle
    finally:
        for lane in lanes.values():
            lane.shutdown(wait=False)


def test_the_engine_wires_the_office_lanes(engine) -> None:
    """``ConvertContext.office()`` needs ``lane.hooks.provider``; the engine attaches it."""
    for name in ("office.word", "office.powerpoint", "office.excel"):
        assert engine.engine.lanes[name].hooks.provider is not None
    assert engine.engine.lanes["cpu"].hooks.provider is None


# --------------------------------------------------------------------------- #
# Real COM tests (OFFCONV_TEST_OFFICE=1 and the ProgIDs registered)
# --------------------------------------------------------------------------- #

@pytest.fixture
def office_lane(app_settings, settings_path):
    """Real ``StaLane``s with the Office hooks attached; every instance is quit afterwards."""
    from offconv.core.lanes import StaLane

    made: list = []

    def _make(app_id: str):
        lane = StaLane(f"office.{app_id}")
        holder = office.attach_lane(lane, app_id, app_settings)
        made.append((lane, holder))
        return lane, holder

    yield _make
    for lane, holder in made:
        try:
            lane.shutdown(wait=True)          # runs holder.shutdown() on the lane thread
        finally:
            holder.force_kill()


def _pdf_page_count(path: Path) -> int:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        return doc.page_count
    finally:
        doc.close()


@pytest.mark.office
def test_word_starts_owns_and_quits(office_lane) -> None:
    lane, holder = office_lane("word")
    app = lane.run_now(lambda: holder.provider("word"), 180)
    assert app.owned_pid is not None, "Word always spawns a new process"
    assert office.pid_alive(app.owned_pid)
    assert any(r["pid"] == app.owned_pid for r in office.recorded_pids())
    pid = app.owned_pid
    lane.run_now(holder.shutdown, 60)
    assert not office.pid_alive(pid), "the owned Word process must be gone after quit()"
    assert all(r["pid"] != pid for r in office.recorded_pids())


@pytest.mark.office
def test_word_exports_a_pdf(fixture, office_lane, tmp_path) -> None:
    lane, holder = office_lane("word")
    source = fixture("sample.docx")
    out = tmp_path / "word.pdf"

    def export():
        app = holder.provider("word")
        doc = app.open_document(source, timeout=180)
        try:
            # positional: OutputFileName, ExportFormat, OpenAfterExport, OptimizeFor, Range, From, To,
            # Item, IncludeDocProps, KeepIRM, CreateBookmarks, DocStructureTags, BitmapMissingFonts,
            # UseISO19005_1 - comtypes' dynamic dispatch accepts no keyword arguments
            app.call(lambda: doc.ExportAsFixedFormat(
                office.com_path(out), office.WD.wdExportFormatPDF, False,
                office.WD.wdExportOptimizeForPrint, office.WD.wdExportAllDocument, 1, 1,
                office.WD.wdExportDocumentContent, True, True,
                office.WD.wdExportCreateHeadingBookmarks, True, True, False), timeout=180)
        finally:
            app.close_document(doc)

    lane.run_now(export, 240)
    assert out.is_file() and _pdf_page_count(out) >= 1


@pytest.mark.office
def test_powerpoint_exports_a_pdf_and_reuses_the_instance(fixture, office_lane, tmp_path) -> None:
    lane, holder = office_lane("powerpoint")
    source = fixture("sample.pptx")
    first = tmp_path / "deck1.pdf"
    second = tmp_path / "deck2.pdf"
    pids: list[int | None] = []

    def export(out: Path):
        def run():
            app = holder.provider("powerpoint")
            pids.append(app.owned_pid)
            pres = app.open_presentation(source, timeout=180)
            try:
                app.call(lambda: pres.SaveAs(str(out), office.PP.ppSaveAsPDF), timeout=180)
                return int(pres.Slides.Count)
            finally:
                app.close_presentation(pres)
        return run

    slides = lane.run_now(export(first), 300)
    lane.run_now(export(second), 300)
    assert first.is_file() and second.is_file()
    assert _pdf_page_count(first) == slides
    assert len(set(pids)) == 1, "the batch must reuse one PowerPoint instance"


@pytest.mark.office
def test_powerpoint_handouts_need_a_real_print_range(fixture, office_lane, tmp_path) -> None:
    """ExportAsFixedFormat only accepts a real ``PrintOptions.Ranges`` object (verified)."""
    import math

    lane, holder = office_lane("powerpoint")
    source = fixture("sample.pptx")
    out = tmp_path / "handout6.pdf"

    def export():
        app = holder.provider("powerpoint")
        pres = app.open_presentation(source, timeout=180)
        try:
            count = int(pres.Slides.Count)

            def run():
                pres.PrintOptions.Ranges.ClearAll()
                rng = pres.PrintOptions.Ranges.Add(1, count)
                # positional: Path, FixedFormatType, Intent, FrameSlides, HandoutOrder, OutputType,
                # PrintHiddenSlides, PrintRange, RangeType, SlideShowName, IncludeDocProperties,
                # KeepIRM, DocStructureTags, BitmapMissingFonts, UseISO19005_1
                pres.ExportAsFixedFormat(
                    office.com_path(out), office.PP.ppFixedFormatTypePDF,
                    office.PP.ppFixedFormatIntentPrint, office.MSO.msoFalse,
                    office.PP.ppPrintHandoutHorizontalFirst, office.PP.ppPrintOutputSixSlideHandouts,
                    office.MSO.msoFalse, rng, office.PP.ppPrintSlideRange, "", True, True, True, True,
                    False)

            app.call(run, timeout=180)
            return count
        finally:
            app.close_presentation(pres)

    slides = lane.run_now(export, 300)
    assert out.is_file()
    assert _pdf_page_count(out) == math.ceil(slides / 6)


@pytest.mark.office
def test_excel_exports_a_pdf(fixture, office_lane, tmp_path) -> None:
    lane, holder = office_lane("excel")
    source = fixture("sample.xlsx")
    out = tmp_path / "sheet.pdf"

    def export():
        app = holder.provider("excel")
        book = app.open_workbook(source, timeout=180)
        try:
            # positional: Type, Filename, Quality, IncludeDocProperties, IgnorePrintAreas
            app.call(lambda: book.ExportAsFixedFormat(
                office.XL.xlTypePDF, office.com_path(out), office.XL.xlQualityStandard, True, False),
                timeout=180)
        finally:
            app.close_workbook(book)

    lane.run_now(export, 240)
    assert out.is_file() and _pdf_page_count(out) >= 1


@pytest.mark.office
def test_a_second_powerpoint_attaches_and_is_not_quit(office_lane) -> None:
    """9.5: a PowerPoint that was already running is never quit by us (it is only attached)."""
    lane_a, holder_a = office_lane("powerpoint")
    lane_b, holder_b = office_lane("powerpoint")
    first = lane_a.run_now(lambda: holder_a.provider("powerpoint"), 180)
    assert first.owned_pid is not None
    second = lane_b.run_now(lambda: holder_b.provider("powerpoint"), 180)
    assert second.owned_pid is None, "PowerPoint is a singleton: the second app attaches"
    lane_b.run_now(holder_b.shutdown, 60)
    assert office.pid_alive(first.owned_pid), "quitting an attached instance must not kill the owner"
    pid = first.owned_pid
    lane_a.run_now(holder_a.shutdown, 60)
    assert not office.pid_alive(pid)


@pytest.mark.office
def test_a_downloaded_document_is_opened_from_a_clean_copy(fixture, office_lane, make_ctx,
                                                           tmp_path) -> None:
    """Rule 5: Protected View never sees the Mark-of-the-Web because we open an ASCII copy."""
    source = tmp_path / "İnternetten inen ders.docx"
    source.write_bytes(fixture("sample.docx").read_bytes())
    office.zone_identifier_path(source).write_text("[ZoneTransfer]\nZoneId=3\n", encoding="utf-8")
    ctx = make_ctx([])
    copy = office.scratch_copy(ctx, source)
    assert copy != source and not office.has_zone_identifier(copy)

    lane, holder = office_lane("word")
    out = tmp_path / "motw.pdf"

    def export():
        app = holder.provider("word")
        doc = app.open_document(copy, timeout=180)
        try:
            app.call(lambda: doc.ExportAsFixedFormat(
                office.com_path(out), office.WD.wdExportFormatPDF, False), timeout=180)
        finally:
            app.close_document(doc)

    lane.run_now(export, 240)
    assert out.is_file() and _pdf_page_count(out) >= 1


@pytest.mark.office
def test_the_watchdog_kills_a_hung_call(office_lane) -> None:
    lane, holder = office_lane("word")
    app = lane.run_now(lambda: holder.provider("word"), 180)
    pid = app.owned_pid
    assert pid is not None and office.pid_alive(pid)

    def hang():
        # a Python-side hang is enough: the watchdog kills the owned process, and the call then fails
        def blocking():
            time.sleep(3)
            return app.app.Version           # touches the killed instance -> COM error
        return app.call(blocking, timeout=0.5)

    with pytest.raises(errors.ConversionError) as excinfo:
        lane.run_now(hang, 60)
    assert excinfo.value.kind == "timeout"
    deadline = time.monotonic() + 10
    while office.pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not office.pid_alive(pid)


@pytest.mark.office
def test_orphan_cleanup_kills_a_crashed_sessions_instance(office_lane, settings_path) -> None:
    """Rule 10: the PID of a crashed session is killed at the next start (create time must match)."""
    lane, holder = office_lane("excel")
    app = lane.run_now(lambda: holder.provider("excel"), 180)
    pid = app.owned_pid
    assert pid is not None
    records = office.recorded_pids()
    for record in records:
        if record["pid"] == pid:
            record["session"] = 999999          # pretend the owning session died
    office._write_pid_file(records)
    holder.app = None                            # the lane no longer knows about it

    killed = office.cleanup_orphans(force=True)
    assert pid in killed
    assert not office.pid_alive(pid)


@pytest.mark.office
def test_no_office_process_of_ours_survives(office_lane) -> None:
    """Every instance this test file created is quit; the PID record file ends up empty."""
    lane, holder = office_lane("word")
    app = lane.run_now(lambda: holder.provider("word"), 180)
    pid = app.owned_pid
    lane.shutdown(wait=True)
    deadline = time.monotonic() + 10
    while office.pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not office.pid_alive(pid)
    assert all(r["pid"] != pid for r in office.recorded_pids())
    assert threading.active_count() < 50


# --------------------------------------------------------------------------- #
# Encrypted OOXML is refused before Office sees it (no COM needed)
# --------------------------------------------------------------------------- #

def _compound_file(path: Path, *names: str) -> Path:
    """A minimal stand-in for an OLE compound file whose directory names *names*."""
    body = bytearray(office.CFB_MAGIC + bytes(504))
    for name in names:
        body += bytes(300) + name.encode("utf-16-le") + bytes(64 - 2 * len(name))
    path.write_bytes(bytes(body))
    return path


def test_is_encrypted_ooxml_needs_both_encryption_streams(tmp_path) -> None:
    import zipfile

    encrypted = _compound_file(tmp_path / "gizli.docx", "EncryptionInfo", "EncryptedPackage")
    legacy = _compound_file(tmp_path / "eski.doc", "WordDocument", "1Table")
    plain = tmp_path / "açık.docx"
    with zipfile.ZipFile(plain, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
    assert office.is_encrypted_ooxml(encrypted)
    assert not office.is_encrypted_ooxml(legacy)
    assert not office.is_encrypted_ooxml(plain)
    assert not office.is_encrypted_ooxml(tmp_path / "yok.docx")


def test_is_encrypted_ooxml_finds_a_name_across_a_chunk_boundary(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(office, "_SCAN_CHUNK", 64)
    path = _compound_file(tmp_path / "gizli.xlsx", "EncryptionInfo", "EncryptedPackage")
    assert office.is_encrypted_ooxml(path)


@pytest.mark.parametrize("cls, opener, option", [
    (office.WordApp, "open_document", "password"),
    (office.ExcelApp, "open_workbook", "password"),
    (office.PowerPointApp, "open_presentation", None),
])
def test_an_encrypted_file_without_a_password_never_reaches_office(app_settings, tmp_path, monkeypatch,
                                                                   cls, opener, option) -> None:
    path = _compound_file(tmp_path / "gizli.bin", "EncryptionInfo", "EncryptedPackage")
    app = cls(app_settings)
    monkeypatch.setattr(app, "ensure_started", lambda: pytest.fail("Office must not be started"))
    with pytest.raises(errors.ConversionError) as excinfo:
        getattr(app, opener)(path)
    err = excinfo.value
    assert err.code == "office_password" and err.kind == "input" and err.hint
    assert err.extra.get("option") == option


def test_a_password_lets_an_encrypted_file_through_to_office(app_settings, tmp_path, monkeypatch) -> None:
    path = _compound_file(tmp_path / "gizli.docx", "EncryptionInfo", "EncryptedPackage")
    app = _stub_app(office.WordApp, app_settings)
    started: list[bool] = []
    monkeypatch.setattr(app, "ensure_started", lambda: started.append(True))
    monkeypatch.setattr(app, "call", lambda fn, **_kw: "opened")
    assert app.open_document(path, password="parola") == "opened"
    assert started == [True]
