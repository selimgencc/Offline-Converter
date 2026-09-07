"""PyMuPDF backend tests: page ranges, DPI helpers and the Story HTML -> PDF renderer."""
from __future__ import annotations

import pytest

from offconv.backends import mupdf
from offconv.core import errors

TURKISH_HTML = (
    "<h1>İnsan-Bilgisayar Etkileşimi</h1>"
    "<p>Şeker, çilek, ığdır, öğrenci, ünite. <b>Kalın</b> ve <i>eğik</i> yazı.</p>"
    "<table><tr><th>Ders</th><th>Not</th></tr><tr><td>Görsel</td><td>95</td></tr></table>"
)


# --------------------------------------------------------------------------- #
# Import guard
# --------------------------------------------------------------------------- #

def test_available_and_probe(app_settings) -> None:
    assert mupdf.available() is True
    result = mupdf.probe(app_settings)
    assert result.available and result.version.startswith("1.")


def test_require_reports_a_missing_backend(monkeypatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pymupdf":
            raise ImportError("no pymupdf")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert mupdf.available() is False
    with pytest.raises(errors.ConversionError) as excinfo:
        mupdf.require()
    assert excinfo.value.code == "backend_missing"


# --------------------------------------------------------------------------- #
# parse_pages (Section 4.2)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("spec", "count", "expected"), [
    ("", 3, [0, 1, 2]),
    ("all", 3, [0, 1, 2]),
    ("*", 2, [0, 1]),
    ("1", 5, [0]),
    ("1-3", 5, [0, 1, 2]),
    ("1-3,7", 8, [0, 1, 2, 6]),
    ("10-", 12, [9, 10, 11]),
    ("3-", 4, [2, 3]),
    ("2,2,2", 4, [1]),
    (" 1 - 2 , 4 ", 5, [0, 1, 3]),
    (3, 5, [2]),
])
def test_parse_pages(spec, count, expected) -> None:
    assert mupdf.parse_pages(spec, count) == expected


@pytest.mark.parametrize("spec", ["0", "0-2", "abc", "1;2", "-3", "5-2"])
def test_parse_pages_rejects_bad_specs(spec) -> None:
    with pytest.raises(ValueError):
        mupdf.parse_pages(spec, 5)


def test_parse_pages_rejects_a_range_beyond_the_document() -> None:
    with pytest.raises(ValueError):
        mupdf.parse_pages("9-12", 5)


def test_page_labels_round_trip() -> None:
    assert mupdf.page_labels([0, 1, 2, 5]) == "1-3,6"
    assert mupdf.page_labels([4]) == "5"
    assert mupdf.page_labels([]) == ""
    assert mupdf.parse_pages(mupdf.page_labels([0, 1, 2, 5]), 10) == [0, 1, 2, 5]


# --------------------------------------------------------------------------- #
# DPI and page geometry
# --------------------------------------------------------------------------- #

def test_dpi_helpers() -> None:
    assert mupdf.zoom_for_dpi(72) == pytest.approx(1.0)
    assert mupdf.zoom_for_dpi(150) == pytest.approx(150 / 72)
    assert mupdf.zoom_for_dpi(0) == pytest.approx(mupdf.DEFAULT_DPI / 72)
    matrix = mupdf.matrix_for_dpi(144)
    assert matrix.a == pytest.approx(2.0) and matrix.d == pytest.approx(2.0)


def test_pixel_size_of_an_a4_page() -> None:
    rect = mupdf.paper_rect("a4")
    width, height = mupdf.pixel_size(rect, 72)
    assert (width, height) == (round(rect.width), round(rect.height))
    big_w, big_h = mupdf.pixel_size(rect, 144)
    assert (big_w, big_h) == (2 * width, 2 * height)


def test_paper_rect_sizes_and_orientation() -> None:
    a4 = mupdf.paper_rect("a4")
    assert (round(a4.width), round(a4.height)) == (595, 842)
    landscape = mupdf.paper_rect("a4", "landscape")
    assert landscape.width > landscape.height
    assert round(mupdf.paper_rect("letter").width) == 612
    assert round(mupdf.paper_rect("unknown-size").width) == round(a4.width)
    assert mupdf.mm_to_points(25.4) == pytest.approx(72.0)
    assert mupdf.points_to_mm(72.0) == pytest.approx(25.4)


# --------------------------------------------------------------------------- #
# Documents
# --------------------------------------------------------------------------- #

def test_open_document_and_page_count(fixture) -> None:
    pdf = fixture("sample.pdf")
    doc = mupdf.open_document(pdf)
    try:
        pages = doc.page_count
        assert pages >= 1
    finally:
        doc.close()
    assert mupdf.page_count(pdf) == pages


def test_an_encrypted_pdf_needs_its_password(fixture) -> None:
    encrypted = fixture("sample_encrypted.pdf")
    with pytest.raises(errors.ConversionError) as excinfo:
        mupdf.open_document(encrypted)
    assert excinfo.value.code == "pdf_encrypted"
    doc = mupdf.open_document(encrypted, password="test123")
    try:
        assert doc.page_count >= 1
    finally:
        doc.close()


def test_a_missing_document_is_reported(tmp_path) -> None:
    with pytest.raises(errors.ConversionError):
        mupdf.open_document(tmp_path / "nope.pdf")
    assert mupdf.page_count(tmp_path / "nope.pdf") == 0


# --------------------------------------------------------------------------- #
# Story renderer
# --------------------------------------------------------------------------- #

def test_render_html_to_pdf_keeps_turkish_text(tmp_path) -> None:
    out = tmp_path / "story.pdf"
    pages = mupdf.render_html_to_pdf(TURKISH_HTML, out, page_size="a4", margin_mm=20, font_size=11,
                                     title="Ders notu")
    assert pages == 1
    doc = mupdf.open_document(out)
    try:
        assert doc.page_count == 1
        text = doc[0].get_text()
        assert "İnsan-Bilgisayar Etkileşimi" in text
        assert "Şeker, çilek, ığdır" in text
        assert "Görsel" in text and "95" in text
        assert (doc.metadata or {}).get("title") == "Ders notu"
        rect = doc[0].rect
        assert (round(rect.width), round(rect.height)) == (595, 842)
    finally:
        doc.close()


def test_render_html_to_pdf_paginates_long_content(tmp_path) -> None:
    html = "".join(f"<p>Paragraf {i} - uzun bir metin satırı örneği.</p>" for i in range(300))
    out = tmp_path / "long.pdf"
    pages = mupdf.render_html_to_pdf(html, out, page_size="a5", margin_mm=15, font_size=10)
    assert pages > 1
    doc = mupdf.open_document(out)
    try:
        assert doc.page_count == pages
        assert round(doc[0].rect.width) == round(mupdf.paper_rect("a5").width)
    finally:
        doc.close()


def test_render_html_to_pdf_honours_the_margin(tmp_path) -> None:
    out_small = tmp_path / "small-margin.pdf"
    out_large = tmp_path / "large-margin.pdf"
    html = "<p>" + ("kelime " * 400) + "</p>"
    small = mupdf.render_html_to_pdf(html, out_small, margin_mm=10)
    large = mupdf.render_html_to_pdf(html, out_large, margin_mm=40)
    assert large >= small


def test_render_html_to_pdf_refuses_an_impossible_margin(tmp_path) -> None:
    with pytest.raises(ValueError):
        mupdf.render_html_to_pdf("<p>x</p>", tmp_path / "x.pdf", page_size="a5", margin_mm=200)


def test_story_css_uses_the_requested_font_family() -> None:
    assert "sans-serif" in mupdf.story_css()
    assert "monospace" in mupdf.story_css(base_font="mono")
    assert "12pt" in mupdf.story_css(font_size=12)
    assert "h1 { color: red; }" in mupdf.story_css(extra_css="h1 { color: red; }")


def test_render_html_resolves_images_from_a_base_dir(fixture, tmp_path) -> None:
    png = fixture("sample.png")
    work = tmp_path / "site"
    work.mkdir()
    (work / "logo.png").write_bytes(png.read_bytes())
    out = tmp_path / "with-image.pdf"
    pages = mupdf.render_html_to_pdf('<p>Resim:</p><img src="logo.png">', out, base_dir=work)
    assert pages >= 1
    doc = mupdf.open_document(out)
    try:
        assert doc[0].get_images(), "the image should be embedded in the page"
    finally:
        doc.close()
