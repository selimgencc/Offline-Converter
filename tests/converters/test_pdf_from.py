"""Tests for the ``pdf_from`` converter (DESIGN 5.2: images / e-books / markup -> PDF).

Everything is verified by re-opening the produced PDF: page counts, page geometry, where the
picture landed on the page, the copied table of contents and the Turkish text of the fixtures.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf
import pytest

from offconv.converters.pdf_from import PdfFromConverter, read_text
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.errors import Cancelled
from offconv.core.jobs import CancelToken
from offconv.core.naming import OutputMode, OutputPolicy, PlanContext

CONVERTER = PdfFromConverter()
A4_PORTRAIT = (595, 842)
MM_TO_PT = 72.0 / 25.4


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    from offconv import log as applog

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, cancel: CancelToken | None = None, job_id: str = "PDFFRM01") -> ConvertContext:
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[Path(final)], output_plan=None,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress          # type: ignore[attr-defined]
    return _make


@pytest.fixture
def to_pdf(make_ctx, tmp_path):
    """``to_pdf(inputs, target="pdf", **options)`` -> the produced file."""
    def _run(inputs, target: str = "pdf", *, cancel: CancelToken | None = None, name: str = "out",
             **options):
        sources = [Path(p) for p in (inputs if isinstance(inputs, (list, tuple)) else [inputs])]
        final = tmp_path / f"{name}.{target}"
        ctx = make_ctx(final, cancel=cancel)
        values = CONVERTER.options.validate(options, strict=True)
        result = CONVERTER.convert(ctx, sources, target, None, values)
        _run.result = result           # type: ignore[attr-defined]
        return result.outputs[0]

    return _run


def opened(path: Path) -> pymupdf.Document:
    return pymupdf.open(str(path))


def all_text(path: Path) -> str:
    doc = opened(path)
    try:
        return "".join(page.get_text() for page in doc)
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# Capabilities and options
# --------------------------------------------------------------------------- #

def test_capabilities_cover_images_ebooks_and_markup() -> None:
    assert all(cap.lane == "cpu" and cap.label.startswith("pdf.label.")
               for cap in CONVERTER.capabilities)
    images = next(cap for cap in CONVERTER.capabilities if "png" in cap.sources)
    assert {"png", "jpg", "webp", "heic", "avif", "tiff", "bmp", "gif", "tga", "jp2", "svg"} <= images.sources
    assert images.target == "pdf" and images.arity is Arity.MANY_TO_ONE
    assert images.fidelity is Fidelity.NATIVE and not images.hub

    ebook_pdf = next(cap for cap in CONVERTER.capabilities if "epub" in cap.sources and cap.target == "pdf")
    assert {"epub", "mobi", "fb2", "xps", "oxps", "cbz"} == set(ebook_pdf.sources)
    assert ebook_pdf.hub, "epub -> png must be able to chain through PDF"
    ebook_txt = next(cap for cap in CONVERTER.capabilities if "epub" in cap.sources and cap.target == "txt")
    assert ebook_txt.arity is Arity.ONE_TO_ONE

    markup = next(cap for cap in CONVERTER.capabilities if "md" in cap.sources)
    assert set(markup.sources) == {"html", "md", "txt"} and markup.hub
    assert markup.priority < 0, "Word wins html/txt -> PDF when Office is installed"


def test_option_defaults_are_valid() -> None:
    defaults = CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)
    assert defaults["page_size"] == "auto" and defaults["fit"] == "contain"
    assert defaults["order"] == "queue" and defaults["margin_mm"] == pytest.approx(20.0)
    for shared in ("page_size", "orientation", "margin_mm", "quality", "background", "encoding", "pages"):
        assert shared in CONVERTER.options, shared


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #

def test_a_single_image_becomes_a_page_of_its_own_size(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.png"))
    doc = opened(out)
    try:
        assert doc.page_count == 1
        assert (round(doc[0].rect.width), round(doc[0].rect.height)) == (240, 150)
        assert len(doc[0].get_images()) == 1
    finally:
        doc.close()


@pytest.mark.parametrize("name", ["sample.png", "sample.jpg", "sample.webp", "sample.bmp",
                                  "sample.gif", "sample.tiff", "sample.heic", "sample.avif",
                                  "sample.tga"])
def test_every_image_format_of_the_matrix_becomes_a_pdf(fixture, to_pdf, name) -> None:
    out = to_pdf(fixture(name), name=Path(name).stem)
    doc = opened(out)
    try:
        assert doc.page_count == 1
        assert doc[0].rect.width > 1 and doc[0].rect.height > 1
    finally:
        doc.close()


def test_an_svg_stays_vector_at_its_own_size(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.svg"))
    doc = opened(out)
    try:
        assert doc.page_count == 1
        assert (round(doc[0].rect.width), round(doc[0].rect.height)) == (320, 200)
        assert doc[0].get_images() == [], "the vector drawing must not be rasterised"
        assert doc[0].get_drawings(), "the SVG shapes are real PDF paths"
    finally:
        doc.close()


def test_several_images_become_one_pdf_in_queue_order(fixture, to_pdf) -> None:
    sources = [fixture("sample.png"), fixture("sample.jpg"), fixture("sample.heic")]
    out = to_pdf(sources)
    doc = opened(out)
    try:
        assert doc.page_count == 3
    finally:
        doc.close()
    assert to_pdf.result.info == {"pages": 3, "sources": 3}   # type: ignore[attr-defined]


def test_the_order_option_sorts_by_name(fixture, to_pdf, tmp_path) -> None:
    first, second = tmp_path / "b_wide.png", tmp_path / "a_tall.png"
    from PIL import Image

    Image.new("RGB", (200, 100), "red").save(first)
    Image.new("RGB", (100, 200), "blue").save(second)
    out = to_pdf([first, second], order="name")
    doc = opened(out)
    try:
        assert doc[0].rect.width < doc[0].rect.height, "a_tall.png comes first when sorted by name"
        assert doc[1].rect.width > doc[1].rect.height
    finally:
        doc.close()


def test_a_paper_size_puts_the_image_inside_the_margins(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.png"), page_size="a4", orientation="portrait", margin_mm=20,
                 fit="contain")
    doc = opened(out)
    try:
        page = doc[0]
        assert (round(page.rect.width), round(page.rect.height)) == A4_PORTRAIT
        bbox = page.get_image_info()[0]["bbox"]
        margin = 20 * MM_TO_PT
        assert bbox[0] >= margin - 1 and bbox[1] >= margin - 1
        assert bbox[2] <= page.rect.width - margin + 1
        assert bbox[3] <= page.rect.height - margin + 1
        ratio = (bbox[2] - bbox[0]) / (bbox[3] - bbox[1])
        assert ratio == pytest.approx(240 / 150, rel=0.02), "contain keeps the aspect ratio"
    finally:
        doc.close()


def test_cover_fills_the_whole_area(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.png"), page_size="a4", orientation="portrait", margin_mm=0,
                 fit="cover")
    doc = opened(out)
    try:
        page = doc[0]
        bbox = page.get_image_info()[0]["bbox"]
        assert bbox[2] - bbox[0] == pytest.approx(page.rect.width, abs=2)
        assert bbox[3] - bbox[1] == pytest.approx(page.rect.height, abs=2)
    finally:
        doc.close()


def test_the_page_orientation_follows_the_image_when_it_is_automatic(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.png"), page_size="a4", orientation="auto")
    doc = opened(out)
    try:
        assert (round(doc[0].rect.width), round(doc[0].rect.height)) == (842, 595)
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# Output planning (1:1 vs "images -> one PDF")
# --------------------------------------------------------------------------- #

def _plan_for(inputs: list[Path], destination: Path):
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=destination)
    ctx = PlanContext(inputs=inputs, source_format="png", target="pdf", op=None,
                      arity=Arity.MANY_TO_ONE, policy=policy)
    return CONVERTER.output_plan(ctx)


def test_a_single_image_is_planned_as_a_plain_one_to_one_job(fixture, tmp_path) -> None:
    plan = _plan_for([fixture("sample.png")], tmp_path)
    assert plan.arity is Arity.ONE_TO_ONE
    assert plan.primary.name == "sample.pdf"


def test_combining_images_uses_the_merged_template(fixture, tmp_path) -> None:
    sources = [fixture("sample.png"), fixture("sample.jpg")]
    plan = _plan_for(sources, tmp_path)
    assert plan.arity is Arity.MANY_TO_ONE
    assert plan.primary.name == "sample_merged.pdf"


# --------------------------------------------------------------------------- #
# E-books and fixed layouts
# --------------------------------------------------------------------------- #

def test_epub_becomes_a_paginated_pdf_with_its_table_of_contents(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.epub"), page_size="a5")
    doc = opened(out)
    try:
        assert doc.page_count >= 1
        assert [entry[1] for entry in doc.get_toc()] == ["Bölüm 1: Başlangıç"]
        assert "Bölüm 1" in "".join(page.get_text() for page in doc)
        assert round(doc[0].rect.width) == 420 and round(doc[0].rect.height) == 595
    finally:
        doc.close()
    assert to_pdf.result.warnings == []           # type: ignore[attr-defined]


def test_the_toc_can_be_left_out(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.epub"), toc=False)
    doc = opened(out)
    try:
        assert doc.get_toc() == []
    finally:
        doc.close()


def test_a_bigger_font_size_needs_more_pages(fixture, to_pdf) -> None:
    small = to_pdf(fixture("sample.epub"), page_size="a5", font_size=8, name="small")
    large = to_pdf(fixture("sample.epub"), page_size="a5", font_size=28, name="large")
    doc_small, doc_large = opened(small), opened(large)
    try:
        assert doc_large.page_count > doc_small.page_count
    finally:
        doc_small.close()
        doc_large.close()


def test_epub_to_text_keeps_the_turkish_content(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.epub"), "txt")
    body = out.read_text(encoding="utf-8")
    assert "Bölüm 1: Başlangıç" in body
    assert "Türkçe karakterler" in body


def test_a_comic_archive_becomes_one_page_per_image(fixture, to_pdf, tmp_path) -> None:
    cbz = tmp_path / "comic.cbz"
    with zipfile.ZipFile(cbz, "w") as archive:
        for index in range(3):
            archive.write(fixture("sample.png"), f"page{index:02d}.png")
    out = to_pdf(cbz)
    doc = opened(out)
    try:
        assert doc.page_count == 3
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# Markup
# --------------------------------------------------------------------------- #

def test_markdown_becomes_a_pdf_that_carries_the_heading_text(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.md"), css_theme="github")
    doc = opened(out)
    try:
        assert doc.page_count >= 1
        body = "".join(page.get_text() for page in doc)
        assert "örnek belge" in body, "the h1 of the markdown source must be rendered"
        assert "İkinci madde" in body and "Gökçe" in body
        assert doc.metadata["title"] == "Offline Converter örnek belge"
    finally:
        doc.close()


def test_the_markdown_image_reference_is_resolved_next_to_the_source(fixture, to_pdf) -> None:
    fixture("sample.png")            # the markdown references it relative to its own folder
    out = to_pdf(fixture("sample.md"))
    doc = opened(out)
    try:
        assert any(page.get_images() for page in doc)
    finally:
        doc.close()


def test_the_document_title_can_be_left_alone(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.md"), title_from_heading=False)
    doc = opened(out)
    try:
        assert not doc.metadata.get("title")
    finally:
        doc.close()


def test_html_becomes_a_pdf_with_its_title_and_turkish_text(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.html"))
    doc = opened(out)
    try:
        body = "".join(page.get_text() for page in doc)
        assert "Türkçe karakterler" in body
        assert "İstanbul" in body, "the table rows must be rendered too"
        assert doc.metadata["title"] == "Offline Converter örnek HTML"
    finally:
        doc.close()


def test_plain_text_becomes_a_monospaced_pdf(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.txt"))
    body = all_text(out)
    assert "İstanbul" in body and "Güneş doğudan doğar" in body


def test_a_cp1254_text_file_is_decoded_as_turkish(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample_cp1254.txt"))
    body = all_text(out)
    assert "İstanbul" in body and "şğüçöı" in body


def test_the_encoding_can_be_given_explicitly(fixture) -> None:
    body = read_text(fixture("sample_cp1254.txt"), "cp1254")
    assert "İstanbul" in body
    assert read_text(fixture("sample.txt"), "auto").startswith("Offline Converter")


def test_the_page_size_and_margins_apply_to_markup(fixture, to_pdf) -> None:
    out = to_pdf(fixture("sample.md"), page_size="a5", orientation="portrait", margin_mm=5)
    doc = opened(out)
    try:
        assert (round(doc[0].rect.width), round(doc[0].rect.height)) == (420, 595)
    finally:
        doc.close()


def test_an_unsupported_file_is_refused(to_pdf, tmp_path) -> None:
    from offconv.core.errors import ConversionError

    junk = tmp_path / "notes.docx"
    junk.write_bytes(b"PK not really a document")
    with pytest.raises(ConversionError) as excinfo:
        to_pdf(junk)
    assert excinfo.value.code == "unknown_format"


def test_conversion_stops_on_cancel(fixture, to_pdf) -> None:
    cancel = CancelToken()
    cancel.trip("cancel")
    with pytest.raises(Cancelled):
        to_pdf([fixture("sample.png"), fixture("sample.jpg")], cancel=cancel)


# --------------------------------------------------------------------------- #
# End to end through the engine
# --------------------------------------------------------------------------- #

def test_the_engine_combines_a_group_of_images_into_one_pdf(engine, fixture, tmp_path) -> None:
    engine.registry.register(PdfFromConverter)
    destination = tmp_path / "combined"
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=destination)
    sources = [fixture("sample.png"), fixture("sample.jpg"), fixture("sample.webp")]
    jobs = engine.run(sources, "pdf", combine=True, output_policy=policy)
    assert [job.state.value for job in jobs] == ["done"]
    output = jobs[0].outputs[0]
    assert output.name == "sample_merged.pdf" and output.parent == destination
    doc = opened(output)
    try:
        assert doc.page_count == 3
    finally:
        doc.close()
    assert engine.temp_leftovers(destination) == []


def test_the_engine_keeps_the_plain_name_for_a_single_image(engine, fixture, tmp_path) -> None:
    engine.registry.register(PdfFromConverter)
    destination = tmp_path / "single"
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=destination)
    jobs = engine.run([fixture("sample.png")], "pdf", output_policy=policy)
    assert [job.state.value for job in jobs] == ["done"]
    assert jobs[0].outputs[0].name == "sample.pdf"
    assert engine.temp_leftovers(destination) == []
