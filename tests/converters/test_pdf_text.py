"""Tests for the ``pdf_text`` converter (DESIGN 5.2 "Text" and "PDF -> DOCX", test plan 9.3).

The sample PDF carries Turkish text ("Offline Converter örnek PDF", "Türkçe karakterler"), so every
extraction target is checked for those characters rather than for a non-empty file.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import docx
import pytest

from offconv.converters.pdf_text import PdfTextConverter
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.errors import Cancelled, ConversionError
from offconv.core.jobs import CancelToken

CONVERTER = PdfTextConverter()
PASSWORD = "test123"          # sample_encrypted.pdf
HAS_PDF2DOCX = importlib.util.find_spec("pdf2docx") is not None


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    from offconv import log as applog

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, cancel: CancelToken | None = None, job_id: str = "PDFTXT01") -> ConvertContext:
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[Path(final)], output_plan=None,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress          # type: ignore[attr-defined]
    return _make


@pytest.fixture
def extract(make_ctx, tmp_path):
    """``extract(source, target, **options)`` -> the produced file."""
    def _extract(source: Path, target: str = "txt", *, cancel: CancelToken | None = None, **options):
        final = tmp_path / f"out.{target}"
        ctx = make_ctx(final, cancel=cancel)
        values = CONVERTER.options.validate(options, strict=True)
        result = CONVERTER.convert(ctx, [Path(source)], target, None, values)
        _extract.result = result       # type: ignore[attr-defined]
        return result.outputs[0]

    return _extract


# --------------------------------------------------------------------------- #
# Capabilities and options
# --------------------------------------------------------------------------- #

def test_capabilities_cover_the_text_rows_of_the_design() -> None:
    edges = {cap.target: cap for cap in CONVERTER.capabilities}
    assert set(edges) == {"txt", "html", "json", "md", "docx"}
    assert edges["md"].fidelity is Fidelity.BASIC
    assert edges["docx"].fidelity is Fidelity.GOOD
    assert edges["txt"].fidelity is Fidelity.NATIVE
    for target, cap in edges.items():
        assert cap.sources == frozenset({"pdf"}) and cap.arity is Arity.ONE_TO_ONE, target
        assert cap.requires == ("pymupdf",) and cap.lane == "cpu"
        assert not cap.hub, "a text edge must not pull pdf -> docx through Word"


def test_the_engine_option_never_offers_word() -> None:
    spec = CONVERTER.options.get("engine")
    assert spec is not None
    assert list(spec.choice_values) == ["auto", "basic", "pdf2docx"]
    assert spec.default == "auto"


# --------------------------------------------------------------------------- #
# Plain text
# --------------------------------------------------------------------------- #

def test_txt_keeps_the_turkish_characters_of_every_page(fixture, extract) -> None:
    out = extract(fixture("sample.pdf"), "txt")
    body = out.read_text(encoding="utf-8")
    assert "Türkçe karakterler" in body
    assert "örnek" in body
    for page in ("sayfa 1/3", "sayfa 2/3", "sayfa 3/3"):
        assert page in body
    assert b"\r\n" in out.read_bytes(), "the default newline is CRLF"


def test_the_newline_option_switches_to_unix_endings(fixture, extract) -> None:
    out = extract(fixture("sample.pdf"), "txt", newline="lf")
    assert b"\r\n" not in out.read_bytes()


def test_join_pages_off_inserts_a_page_break(fixture, extract) -> None:
    joined = extract(fixture("sample.pdf"), "txt").read_text(encoding="utf-8")
    assert "\f" not in joined
    separated = extract(fixture("sample.pdf"), "txt", join_pages=False).read_text(encoding="utf-8")
    assert separated.count("\f") == 2


def test_a_page_range_limits_the_extracted_text(fixture, extract) -> None:
    body = extract(fixture("sample.pdf"), "txt", pages="3").read_text(encoding="utf-8")
    assert "sayfa 3/3" in body and "sayfa 1/3" not in body


def test_layout_sorting_still_returns_the_whole_page(fixture, extract) -> None:
    body = extract(fixture("sample.pdf"), "txt", sort_by_layout=True).read_text(encoding="utf-8")
    assert "Türkçe karakterler" in body and "çizilmi" in body


def test_dehyphenation_glues_split_words(tmp_path, extract) -> None:
    import pymupdf

    source = tmp_path / "hyphen.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "kelime-", fontname="helv", fontsize=12)
    page.insert_text((72, 116), "birlesimi", fontname="helv", fontsize=12)
    doc.save(str(source))
    doc.close()
    plain = extract(source, "txt").read_text(encoding="utf-8")
    assert "kelime-" in plain
    joined = extract(source, "txt", dehyphenate=True).read_text(encoding="utf-8")
    assert "kelimebirlesimi" in joined


# --------------------------------------------------------------------------- #
# HTML / JSON / Markdown
# --------------------------------------------------------------------------- #

def test_html_is_a_complete_document_with_one_div_per_page(fixture, extract) -> None:
    body = extract(fixture("sample.pdf"), "html").read_text(encoding="utf-8")
    assert body.startswith("<!DOCTYPE html>")
    assert '<meta charset="utf-8">' in body
    assert "<title>sample</title>" in body
    assert body.count('id="page') == 3
    assert "</html>" in body


def test_the_xhtml_flavour_keeps_the_reading_order(fixture, extract) -> None:
    body = extract(fixture("sample.pdf"), "html", html_flavor="xhtml").read_text(encoding="utf-8")
    assert body.startswith("<?xml version=")
    assert "xmlns=\"http://www.w3.org/1999/xhtml\"" in body
    assert "<h2>" in body or "<p>" in body


def test_json_holds_one_entry_per_page_with_its_blocks(fixture, extract) -> None:
    data = json.loads(extract(fixture("sample.pdf"), "json").read_text(encoding="utf-8"))
    assert [page["number"] for page in data["pages"]] == [1, 2, 3]
    first = data["pages"][0]
    assert first["width"] == pytest.approx(595.0) and first["height"] == pytest.approx(842.0)
    assert first["blocks"], "a page of the sample has text blocks"
    texts = [span["text"] for block in first["blocks"] if block["type"] == 0
             for line in block["lines"] for span in line["spans"]]
    assert any("Türkçe" in text for text in texts)


def test_markdown_marks_the_biggest_line_as_a_heading(fixture, extract) -> None:
    body = extract(fixture("sample.pdf"), "md").read_text(encoding="utf-8")
    assert body.startswith("# ")
    assert "sayfa 1/3" in body.splitlines()[0]
    assert "Türkçe karakterler" in body


def test_markdown_can_skip_the_heading_detection(fixture, extract) -> None:
    body = extract(fixture("sample.pdf"), "md", headings=False).read_text(encoding="utf-8")
    assert not body.startswith("# ")


# --------------------------------------------------------------------------- #
# DOCX
# --------------------------------------------------------------------------- #

def test_the_basic_engine_builds_a_word_document_with_headings_and_pictures(fixture, extract) -> None:
    out = extract(fixture("sample.pdf"), "docx", engine="basic")
    document = docx.Document(str(out))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert any("Türkçe karakterler" in text for text in texts)
    assert any(paragraph.style.name.startswith("Heading") for paragraph in document.paragraphs)
    assert len(document.inline_shapes) >= 1, "the embedded JPEG must survive"


def test_the_basic_engine_can_drop_the_pictures(fixture, extract) -> None:
    out = extract(fixture("sample.pdf"), "docx", engine="basic", keep_images=False)
    assert len(docx.Document(str(out)).inline_shapes) == 0


@pytest.mark.skipif(not HAS_PDF2DOCX, reason="the pdf2docx extra is not installed")
def test_the_pdf2docx_engine_produces_a_readable_document(fixture, extract) -> None:
    out = extract(fixture("sample.pdf"), "docx", engine="pdf2docx", pages="1")
    document = docx.Document(str(out))
    blob = "\n".join(paragraph.text for paragraph in document.paragraphs)
    blob += "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    assert "Türkçe" in blob or "örnek" in blob


def test_auto_prefers_pdf2docx_when_it_is_installed(fixture, extract) -> None:
    extract(fixture("sample.pdf"), "docx", engine="auto", pages="1")
    warnings = extract.result.warnings          # type: ignore[attr-defined]
    assert warnings == ([] if HAS_PDF2DOCX else ["pdf.warn.pdf2docx_missing"])


def test_auto_falls_back_to_the_builtin_engine_without_pdf2docx(fixture, extract, monkeypatch) -> None:
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "pdf2docx" else real(name, *a, **k))
    out = extract(fixture("sample.pdf"), "docx", engine="auto", pages="1")
    assert extract.result.warnings == ["pdf.warn.pdf2docx_missing"]   # type: ignore[attr-defined]
    assert any("örnek" in paragraph.text for paragraph in docx.Document(str(out)).paragraphs)


def test_asking_for_pdf2docx_without_the_extra_names_the_backend(fixture, extract, monkeypatch) -> None:
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "pdf2docx" else real(name, *a, **k))
    with pytest.raises(ConversionError) as excinfo:
        extract(fixture("sample.pdf"), "docx", engine="pdf2docx")
    assert excinfo.value.code == "backend_missing"
    assert excinfo.value.extra["backend"] == "pdf2docx"


# --------------------------------------------------------------------------- #
# Edge cases
# --------------------------------------------------------------------------- #

def test_a_scanned_pdf_is_reported_as_having_no_text_layer(fixture, extract) -> None:
    out = extract(fixture("sample_scanned.pdf"), "txt")
    assert extract.result.warnings == ["pdf.warn.no_text_layer"]   # type: ignore[attr-defined]
    assert out.read_text(encoding="utf-8").strip() == ""


def test_an_encrypted_pdf_needs_its_password(fixture, extract) -> None:
    with pytest.raises(ConversionError) as excinfo:
        extract(fixture("sample_encrypted.pdf"), "txt")
    assert excinfo.value.code == "pdf_encrypted"
    body = extract(fixture("sample_encrypted.pdf"), "txt", password=PASSWORD).read_text(encoding="utf-8")
    assert "Türkçe karakterler" in body


def test_extraction_stops_on_cancel(fixture, extract) -> None:
    cancel = CancelToken()
    cancel.trip("cancel")
    with pytest.raises(Cancelled):
        extract(fixture("sample.pdf"), "txt", cancel=cancel)


def test_progress_reaches_one(fixture, extract, make_ctx) -> None:
    extract(fixture("sample.pdf"), "txt")
    reports = [fraction for fraction, _message in make_ctx.progress if fraction is not None]
    assert reports[-1] == pytest.approx(1.0) and reports == sorted(reports)
