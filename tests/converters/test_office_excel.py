"""Excel converter tests (DESIGN 5.1 / 9.5).

``sample.xlsx`` carries two sheets - ``Veriler`` (the data table) and ``Özet`` (a summary with Turkish
text) - which is exactly what the per-sheet CSV export needs: two UTF-8 files, Turkish intact, and a
sheet name that is not ASCII.
"""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from offconv import log as applog
from offconv.converters.office_excel import OfficeExcelConverter
from offconv.core import naming
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.jobs import CancelToken
from offconv.core.registry import ConverterRegistry


@pytest.fixture
def converter() -> OfficeExcelConverter:
    return OfficeExcelConverter()


def _capability(converter: OfficeExcelConverter, source: str, target: str):
    cap = converter.capability_for(source, target)
    assert cap is not None, f"{source} -> {target} is not offered"
    return cap


# --------------------------------------------------------------------------- #
# Declaration (no Office needed)
# --------------------------------------------------------------------------- #

def test_the_workbook_family_reaches_every_designed_target(converter) -> None:
    for target in ("pdf", "xps", "xls", "csv", "ods", "html"):
        cap = _capability(converter, "xlsx", target)
        assert cap.lane == "office.excel" and cap.requires == ("office.excel",)
        assert cap.fidelity is Fidelity.NATIVE and cap.priority == 10 and cap.timeout_s == 300
    for source in ("xlsm", "xlsb", "xls", "ods"):
        assert _capability(converter, source, "pdf") is not None
    for source in ("csv", "tsv"):
        # Excel prints them nicely, but the pure-Python data routes own the workbook targets
        assert _capability(converter, source, "pdf").fidelity is Fidelity.GOOD
        assert converter.capability_for(source, "xlsx") is None
    assert converter.capability_for("xlsx", "xlsx") is None        # no identity conversion


class _DirectApp:
    """Runs ``app.call(fn)`` inline - enough to drive the sheet resolution without COM."""

    def call(self, fn, **_kw):
        return fn()


class _Sheet:
    def __init__(self, name: str) -> None:
        self.Name = name


class _Worksheets:
    def __init__(self, names: list[str]) -> None:
        self._sheets = [_Sheet(n) for n in names]
        self.Count = len(names)

    def __call__(self, index: int) -> _Sheet:
        return self._sheets[index - 1]


class _Workbook:
    def __init__(self, names: list[str]) -> None:
        self.Worksheets = _Worksheets(names)


def test_a_missing_sheet_is_sheet_not_found(converter) -> None:
    from types import SimpleNamespace

    from offconv.core.errors import ConversionError

    ctx = SimpleNamespace(cancel=None)
    workbook = _Workbook(["Ocak", "Şubat"])
    warnings: list[str] = []
    chosen = converter._resolve_sheets(ctx, _DirectApp(), workbook, "Şubat, Mart", 5, warnings)
    assert [s.Name for s in chosen] == ["Şubat"] and warnings == ["office.warn.sheet_missing"]
    with pytest.raises(ConversionError) as excinfo:
        converter._resolve_sheets(ctx, _DirectApp(), workbook, "Mart", 5, [])
    err = excinfo.value
    assert err.code == "sheet_not_found" and err.kind == "input"
    assert err.extra == {"option": "sheets", "value": "Mart"} and "Ocak" in err.detail


def test_csv_is_one_file_per_sheet_and_pdf_is_a_hub(converter) -> None:
    assert _capability(converter, "xlsx", "csv").arity is Arity.ONE_TO_MANY
    assert _capability(converter, "xlsx", "pdf").hub is True
    assert _capability(converter, "xlsx", "csv").hub is False


def test_option_defaults_and_the_builtin_preset_validate(converter) -> None:
    values = converter.options.validate(converter.options.defaults(), strict=True)
    assert values["sheets"] == "all" and values["orientation"] == "auto"
    assert values["quality"] == "standard" and values["fit_to_width"] is False
    cleaned, problems = converter.options.check({"fit_to_width": True, "orientation": "landscape",
                                                 "sheets": "all"})
    assert not problems                                            # the shipped `excel-pdf` preset
    assert cleaned["fit_to_width"] is True and cleaned["orientation"] == "landscape"


def test_the_registry_prefers_excel_for_workbooks(fake_backends) -> None:
    registry = ConverterRegistry(fake_backends)
    registry.load()
    route = registry.resolve("xlsx", "pdf")
    assert [step.converter_id for step in route.steps] == ["office_excel"]


def test_office_is_required_on_the_matching_lane(converter, app_settings, fake_backends, tmp_path) -> None:
    from offconv.core.errors import ConversionError

    ctx = ConvertContext(job_id="NOLANE", step_index=0, step_count=1, cancel=CancelToken(),
                         log=applog.job_logger("NOLANE"), tmpdir=tmp_path, settings=app_settings,
                         backends=fake_backends, planned_outputs=[tmp_path / "out.pdf"])
    with pytest.raises(ConversionError) as excinfo:
        converter.convert(ctx, [tmp_path / "book.xlsx"], "pdf", None, converter.options.defaults())
    assert excinfo.value.kind == "backend_missing"


# --------------------------------------------------------------------------- #
# Real Excel (OFFCONV_TEST_OFFICE=1)
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def excel_lane(tmp_path_factory):
    """One Excel instance for the whole module (DESIGN 4.10 rule 4)."""
    from offconv import paths
    from offconv.backends import office
    from offconv.core.lanes import StaLane
    from offconv.core.settings import AppSettings

    paths.set_override_root(tmp_path_factory.mktemp("appdata"))
    paths.ensure_dirs()
    settings = AppSettings(language="en")
    lane = StaLane("office.excel")
    holder = office.attach_lane(lane, "excel", settings)
    try:
        yield lane, holder, settings
    finally:
        try:
            lane.shutdown(wait=True)
        finally:
            holder.force_kill()
            paths.set_override_root(None)


@pytest.fixture
def run_excel(excel_lane, tmp_path):
    """``run_excel(converter, workbook, target, opts) -> ConvertResult`` executed on the STA lane."""
    from offconv.backends import office
    from offconv.core.backends import BackendRegistry

    lane, holder, settings = excel_lane
    backends = BackendRegistry(settings)
    counter = itertools.count(1)

    def _run(converter, source, target, opts=None, *, timeout=240):
        job_id = f"XL{next(counter):03d}"
        tmpdir = tmp_path / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        outdir = tmp_path / "out" / job_id
        outdir.mkdir(parents=True, exist_ok=True)
        cap = converter.capability_for("xlsx", target)
        assert cap is not None
        plan = None
        if cap.arity is Arity.ONE_TO_MANY:
            policy = naming.OutputPolicy(mode=naming.OutputMode.FIXED_DIR, base_dir=outdir)
            plan = naming.PlanContext(inputs=[Path(source)], source_format="xlsx", target=target, op=None,
                                      arity=Arity.ONE_TO_MANY, policy=policy).default_plan()
            planned = list(plan.outputs)
        else:
            planned = [outdir / f"{Path(source).stem}.{target}"]
        ctx = ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                             log=applog.job_logger(job_id), tmpdir=tmpdir, settings=settings,
                             backends=backends, planned_outputs=planned, output_plan=plan,
                             office_provider=lane.hooks.provider, lane="office.excel", timeout_s=timeout)
        values = converter.options.validate(opts or {}, strict=True)
        return lane.run_now(lambda: converter.convert(ctx, [Path(source)], target, None, values),
                            timeout + 120)

    _run.lane = lane
    _run.holder = holder
    _run.office = office
    return _run


def _pdf_pages(path: Path) -> int:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        return doc.page_count
    finally:
        doc.close()


def _pdf_text(path: Path) -> str:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


@pytest.mark.office
def test_a_workbook_exports_to_pdf(converter, run_excel, fixture) -> None:
    result = run_excel(converter, fixture("sample.xlsx"), "pdf")
    out = Path(result.outputs[0])
    assert out.is_file() and _pdf_pages(out) >= 1
    text = _pdf_text(out)
    assert "İstanbul" in text or "Veriler" in text


@pytest.mark.office
def test_fit_to_width_and_landscape_still_produce_pages(converter, run_excel, fixture) -> None:
    """The shipped ``excel-pdf`` preset: fit to one page wide, landscape, every sheet."""
    result = run_excel(converter, fixture("sample.xlsx"), "pdf",
                       {"fit_to_width": True, "orientation": "landscape", "sheets": "all",
                        "gridlines": True})
    out = Path(result.outputs[0])
    pages = _pdf_pages(out)
    assert pages >= 1
    import pymupdf

    doc = pymupdf.open(str(out))
    try:
        rect = doc[0].rect
    finally:
        doc.close()
    assert rect.width > rect.height, "landscape orientation must reach the PDF"


@pytest.mark.office
def test_a_single_sheet_can_be_selected(converter, run_excel, fixture) -> None:
    result = run_excel(converter, fixture("sample.xlsx"), "pdf", {"sheets": "Özet"})
    text = _pdf_text(Path(result.outputs[0]))
    assert "Türkçe" in text
    assert "İstanbul" not in text, "only the requested sheet must be exported"


@pytest.mark.office
def test_an_unknown_sheet_fails_cleanly(converter, run_excel, fixture) -> None:
    from offconv.core.errors import ConversionError

    with pytest.raises(ConversionError) as excinfo:
        run_excel(converter, fixture("sample.xlsx"), "pdf", {"sheets": "Yok Böyle Bir Sayfa"})
    assert excinfo.value.kind == "input"


@pytest.mark.office
def test_one_csv_per_sheet_in_utf8(converter, run_excel, fixture) -> None:
    result = run_excel(converter, fixture("sample.xlsx"), "csv")
    assert len(result.outputs) == 2 == result.info["sheets"]
    texts = []
    for path in result.outputs:
        raw = Path(path).read_bytes()
        assert not raw.startswith(b"\xff\xfe"), "CSV must not be UTF-16"
        texts.append(raw.decode("utf-8-sig"))
    joined = "\n".join(texts)
    assert "İstanbul" in joined and "Türkçe: şğüçöı ŞĞÜÇÖİ" in joined
    assert "Ayşe" in joined and "Çağrı" in joined


@pytest.mark.office
def test_csv_export_of_one_named_sheet(converter, run_excel, fixture) -> None:
    result = run_excel(converter, fixture("sample.xlsx"), "csv", {"sheets": "Veriler"})
    assert len(result.outputs) == 1
    text = Path(result.outputs[0]).read_bytes().decode("utf-8-sig")
    assert "şehir" in text and "Şanlıurfa" in text


@pytest.mark.office
@pytest.mark.parametrize("target", ["xls", "ods", "html"])
def test_the_save_as_matrix(converter, run_excel, fixture, target) -> None:
    result = run_excel(converter, fixture("sample.xlsx"), target)
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0 and out.suffix == f".{target}"
    if target == "ods":
        import zipfile

        with zipfile.ZipFile(out) as archive:
            assert archive.read("mimetype").startswith(b"application/vnd.oasis.opendocument.spreadsheet")


@pytest.mark.office
def test_html_is_written_as_utf8(converter, run_excel, fixture) -> None:
    """Excel follows ``WebOptions.Encoding``; without it the page is Windows-1254."""
    result = run_excel(converter, fixture("sample.xlsx"), "html")
    text = Path(result.outputs[0]).read_bytes().decode("utf-8")     # must not raise
    assert "charset=utf-8" in text.lower()
    page = Path(result.outputs[0])
    for folder in map(Path, result.companions):                # sheets / images the engine commits with the page
        assert folder.is_dir() and folder.name.startswith(page.stem)
        assert folder.name in text


@pytest.mark.office
def test_a_csv_source_prints_through_excel(converter, run_excel, fixture) -> None:
    result = run_excel(converter, fixture("sample.csv"), "pdf")
    assert _pdf_pages(Path(result.outputs[0])) >= 1


@pytest.mark.office
def test_the_instance_is_reused_and_gone_afterwards(converter, run_excel, fixture) -> None:
    office = run_excel.office
    run_excel(converter, fixture("sample.xlsx"), "pdf")
    first = run_excel.holder.owned_pid
    run_excel(converter, fixture("sample.xlsx"), "csv")
    assert first is not None and run_excel.holder.owned_pid == first, "a batch must reuse one Excel"
    assert office.pid_alive(first)
    run_excel.lane.run_now(run_excel.holder.shutdown, 60)
    assert not office.pid_alive(first), "our Excel process must be gone after the batch"
    assert all(record["pid"] != first for record in office.recorded_pids())
