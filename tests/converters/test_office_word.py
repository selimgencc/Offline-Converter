"""Word converter tests (DESIGN 5.1 / 9.5).

The declaration (capabilities, lanes, timeouts, option schema) is checked everywhere; everything that
drives Microsoft Word is marked ``office`` and runs only with ``OFFCONV_TEST_OFFICE=1``.  The Office
tests share one Word instance per module - exactly like a batch does - and the fixture kills whatever
it owns afterwards, so no ``WINWORD.EXE`` of ours survives the run.
"""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from offconv import log as applog
from offconv.converters.office_word import OfficeWordConverter
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.jobs import CancelToken
from offconv.core.registry import ConverterRegistry


@pytest.fixture
def converter() -> OfficeWordConverter:
    return OfficeWordConverter()


def _capability(converter: OfficeWordConverter, source: str, target: str):
    cap = converter.capability_for(source, target)
    assert cap is not None, f"{source} -> {target} is not offered"
    return cap


# --------------------------------------------------------------------------- #
# Declaration (no Office needed)
# --------------------------------------------------------------------------- #

def test_the_word_family_reaches_every_designed_target(converter) -> None:
    for target in ("pdf", "xps", "doc", "rtf", "odt", "txt", "html"):
        cap = _capability(converter, "docx", target)
        assert cap.lane == "office.word" and cap.requires == ("office.word",)
        assert cap.timeout_s == 300
        assert cap.fidelity is Fidelity.NATIVE and cap.priority == 10
    for source in ("docm", "dotx", "doc", "dot", "rtf", "odt", "wps"):
        assert _capability(converter, source, "pdf").fidelity is Fidelity.NATIVE
    for source in ("txt", "html", "mht"):
        # Word can open them, but PyMuPDF owns those routes: stay below NATIVE
        assert _capability(converter, source, "pdf").fidelity is Fidelity.GOOD
    assert _capability(converter, "docm", "docx") is not None
    assert converter.capability_for("docx", "docx") is None      # no identity conversion


def test_the_pdf_edge_is_the_document_hub(converter) -> None:
    cap = _capability(converter, "docx", "pdf")
    assert cap.hub is True and cap.arity is Arity.ONE_TO_ONE
    assert _capability(converter, "docx", "html").hub is False   # filtered HTML drags an assets folder


def test_pdf_reflow_is_opt_in_only(converter) -> None:
    """DESIGN 5.2: Word's PDF reflow is never selected automatically."""
    cap = _capability(converter, "pdf", "docx")
    assert cap.fidelity is Fidelity.BASIC and cap.priority < 0
    assert cap.timeout_s == 180


def test_option_defaults_and_the_builtin_preset_validate(converter) -> None:
    values = converter.options.validate(converter.options.defaults(), strict=True)
    assert values["optimize"] == "print" and values["bookmarks"] == "headings"
    assert values["pages"] == "" and values["doc_properties"] is True
    cleaned, problems = converter.options.check({"bookmarks": "headings", "optimize": "print"})
    assert not problems                                          # the shipped `word-pdf` preset
    assert cleaned["bookmarks"] == "headings"


def test_the_registry_prefers_word_for_documents(fake_backends) -> None:
    registry = ConverterRegistry(fake_backends)
    registry.load()
    route = registry.resolve("docx", "pdf")
    assert [step.converter_id for step in route.steps] == ["office_word"]


def test_office_is_required_on_the_matching_lane(converter, app_settings, fake_backends, tmp_path) -> None:
    from offconv.core.errors import ConversionError

    ctx = ConvertContext(job_id="NOLANE", step_index=0, step_count=1, cancel=CancelToken(),
                         log=applog.job_logger("NOLANE"), tmpdir=tmp_path, settings=app_settings,
                         backends=fake_backends, planned_outputs=[tmp_path / "out.pdf"])
    with pytest.raises(ConversionError) as excinfo:
        converter.convert(ctx, [tmp_path / "missing.docx"], "pdf", None, converter.options.defaults())
    assert excinfo.value.kind == "backend_missing"


# --------------------------------------------------------------------------- #
# Real Word (OFFCONV_TEST_OFFICE=1)
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def word_lane(tmp_path_factory):
    """One Word instance for the whole module (a batch reuses exactly one, DESIGN 4.10 rule 4)."""
    from offconv import paths
    from offconv.backends import office
    from offconv.core.lanes import StaLane
    from offconv.core.settings import AppSettings

    paths.set_override_root(tmp_path_factory.mktemp("appdata"))
    paths.ensure_dirs()
    settings = AppSettings(language="en")
    lane = StaLane("office.word")
    holder = office.attach_lane(lane, "word", settings)
    try:
        yield lane, holder, settings
    finally:
        try:
            lane.shutdown(wait=True)
        finally:
            holder.force_kill()
            paths.set_override_root(None)


@pytest.fixture
def run_word(word_lane, tmp_path):
    """``run_word(converter, source, target, opts) -> ConvertResult`` executed on the STA lane."""
    from offconv.backends import office

    lane, holder, settings = word_lane
    counter = itertools.count(1)
    backends = None

    def _run(converter, source, target, opts=None, *, timeout=240):
        nonlocal backends
        if backends is None:
            from offconv.core.backends import BackendRegistry

            backends = BackendRegistry(settings)
        job_id = f"WORD{next(counter):03d}"
        tmpdir = tmp_path / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        planned = tmp_path / "out" / f"{Path(source).stem}.{target}"
        planned.parent.mkdir(parents=True, exist_ok=True)
        ctx = ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                             log=applog.job_logger(job_id), tmpdir=tmpdir, settings=settings,
                             backends=backends, planned_outputs=[planned],
                             office_provider=lane.hooks.provider, lane="office.word", timeout_s=timeout)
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
@pytest.mark.parametrize("name", ["sample.docx", "sample.rtf", "sample.txt", "sample.html"])
def test_documents_export_to_pdf(converter, run_word, fixture, name) -> None:
    result = run_word(converter, fixture(name), "pdf")
    out = Path(result.outputs[0])
    assert out.is_file() and _pdf_pages(out) >= 1
    assert "Türkçe" in _pdf_text(out) or "Offline Converter" in _pdf_text(out)


@pytest.mark.office
def test_docx_to_pdf_keeps_turkish_and_headings(converter, run_word, fixture) -> None:
    result = run_word(converter, fixture("sample.docx"), "pdf")
    text = _pdf_text(Path(result.outputs[0]))
    for word in ("şğüçöı", "ŞĞÜÇÖİ", "İkinci paragraf"):
        assert word in text
    import pymupdf

    doc = pymupdf.open(str(result.outputs[0]))
    try:
        assert doc.get_toc(), "heading bookmarks were requested by default"
    finally:
        doc.close()


@pytest.fixture(scope="module")
def four_page_document(tmp_path_factory) -> Path:
    """A four-page report (one page break between sections) for the page-range tests."""
    import docx

    document = docx.Document()
    for page in range(1, 5):
        document.add_heading(f"Bölüm {page}", level=1)
        document.add_paragraph(f"{page}. sayfanın metni: şğüçöı ŞĞÜÇÖİ")
        if page < 4:
            document.add_page_break()
    out = tmp_path_factory.mktemp("docs") / "dört sayfalık rapor.docx"
    document.save(str(out))
    return out


@pytest.mark.office
def test_a_page_range_limits_the_pdf(converter, run_word, four_page_document) -> None:
    full = run_word(converter, four_page_document, "pdf")
    assert _pdf_pages(Path(full.outputs[0])) == 4

    ranged = run_word(converter, four_page_document, "pdf", {"pages": "2-3"})
    out = Path(ranged.outputs[0])
    assert _pdf_pages(out) == 2
    assert ranged.info["page_range"] == "2-3"
    text = _pdf_text(out)
    assert "Bölüm 2" in text and "Bölüm 3" in text and "Bölüm 1" not in text


@pytest.mark.office
def test_an_impossible_page_range_fails_cleanly(converter, run_word, fixture) -> None:
    from offconv.core.errors import ConversionError

    with pytest.raises(ConversionError) as excinfo:
        run_word(converter, fixture("sample.docx"), "pdf", {"pages": "900-950"})
    assert excinfo.value.kind == "input"


@pytest.mark.office
def test_screen_optimisation_and_no_bookmarks(converter, run_word, fixture) -> None:
    import pymupdf

    result = run_word(converter, fixture("sample.docx"), "pdf", {"optimize": "screen", "bookmarks": "none"})
    doc = pymupdf.open(str(result.outputs[0]))
    try:
        assert doc.page_count >= 1
        assert not doc.get_toc()
    finally:
        doc.close()


@pytest.mark.office
@pytest.mark.parametrize("target", ["rtf", "odt", "html", "txt", "doc"])
def test_the_save_as_matrix(converter, run_word, fixture, target) -> None:
    result = run_word(converter, fixture("sample.docx"), target)
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0
    assert out.suffix == f".{target}"


@pytest.mark.office
def test_txt_is_written_as_utf8(converter, run_word, fixture) -> None:
    """Without ``Encoding = msoEncodingUTF8`` Word writes UTF-16 (DESIGN 4.10)."""
    result = run_word(converter, fixture("sample.docx"), "txt")
    raw = Path(result.outputs[0]).read_bytes()
    assert not raw.startswith(b"\xff\xfe") and not raw.startswith(b"\xfe\xff")
    text = raw.decode("utf-8-sig")
    assert "şğüçöı" in text and "İkinci paragraf" in text


@pytest.mark.office
def test_html_is_written_as_utf8(converter, run_word, fixture) -> None:
    """Filtered HTML follows ``WebOptions.Encoding``; without it Word writes Windows-1254."""
    result = run_word(converter, fixture("sample.docx"), "html")
    raw = Path(result.outputs[0]).read_bytes()
    text = raw.decode("utf-8")                       # must not raise
    assert "charset=utf-8" in text.lower()
    assert "office.warn.html_assets" not in result.warnings


@pytest.mark.office
def test_html_hands_the_images_folder_to_the_engine(converter, run_word, fixture) -> None:
    """The ``<page>_files`` folder is listed as a companion so the engine commits it with the page."""
    result = run_word(converter, fixture("sample.docx"), "html")
    page = Path(result.outputs[0])
    assert result.companions, "sample.docx has an image: Word must write a companion folder"
    for folder in map(Path, result.companions):
        assert folder.is_dir() and any(folder.iterdir())
        assert folder.name.startswith(page.stem)
        assert folder.name.encode("ascii") in page.read_bytes()


@pytest.mark.office
def test_the_instance_is_reused_and_gone_afterwards(converter, run_word, fixture) -> None:
    office = run_word.office
    run_word(converter, fixture("sample.docx"), "pdf")
    first = run_word.holder.owned_pid
    run_word(converter, fixture("sample.rtf"), "pdf")
    second = run_word.holder.owned_pid
    assert first is not None and first == second, "a batch must reuse one Word instance"
    assert office.pid_alive(first)

    run_word.lane.run_now(run_word.holder.shutdown, 60)
    assert not office.pid_alive(first), "our Word process must be gone after the batch"
    assert all(record["pid"] != first for record in office.recorded_pids())


@pytest.mark.office
def test_a_downloaded_document_is_converted_from_a_clean_copy(converter, run_word, fixture, tmp_path) -> None:
    """Rule 5: a Mark-of-the-Web file is copied to an ASCII scratch path before Word sees it."""
    office = run_word.office
    downloaded = tmp_path / "İnternetten inen ders (kopya).docx"
    downloaded.write_bytes(fixture("sample.docx").read_bytes())
    office.zone_identifier_path(downloaded).write_text("[ZoneTransfer]\nZoneId=3\n", encoding="utf-8")
    assert office.needs_scratch_copy(downloaded)

    result = run_word(converter, downloaded, "pdf")
    assert _pdf_pages(Path(result.outputs[0])) >= 1


@pytest.mark.office
@pytest.mark.slow
def test_pdf_reflow_produces_a_readable_docx(converter, run_word, fixture) -> None:
    """The opt-in ``pdf -> docx`` engine (Word PDF Reflow, 180 s watchdog)."""
    import docx

    result = run_word(converter, fixture("sample.pdf"), "docx", timeout=180)
    out = Path(result.outputs[0])
    assert out.is_file() and out.suffix == ".docx"
    document = docx.Document(str(out))
    text = "\n".join(p.text for p in document.paragraphs)
    assert text.strip(), "the reflowed document has no text"
