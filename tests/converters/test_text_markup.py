"""Text and markup converter tests (DESIGN 5.8 and the re-encoding row of 5.7).

The produced files are parsed back (HTML markers, Markdown structure, decoded bytes) and every
assertion looks for the Turkish characters of the fixture set.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from offconv.converters import text_markup as M
from offconv.converters.text_markup import TextMarkupConverter
from offconv.core import errors
from offconv.core.converter import Arity
from offconv.core.naming import OutputPlan

CONVERTER = TextMarkupConverter()
TURKISH = "şğüçöı ŞĞÜÇÖİ"


@pytest.fixture
def markup_ctx(app_settings, fake_backends, tmp_path):
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    def _make(final: Path, *, job_id: str = "MARKJOB1") -> ConvertContext:
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        plan = OutputPlan((final,), Arity.ONE_TO_ONE, extension=final.suffix)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=work, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan)

    return _make


def run(ctx, source, target, *, op=None, **opts) -> Path:
    values = CONVERTER.options.validate(opts, strict=True)
    result = CONVERTER.convert(ctx, [Path(source)], target, op, values)
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0
    return out


# --------------------------------------------------------------------------- #
# Markdown -> HTML
# --------------------------------------------------------------------------- #

def test_markdown_to_html_is_a_standalone_document(fixture, markup_ctx, tmp_path):
    out = run(markup_ctx(tmp_path / "out.html"), fixture("sample.md"), "html")
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>") and '<meta charset="utf-8">' in html
    assert "<title>Offline Converter örnek belge</title>" in html      # title from the first heading
    assert "<table>" in html and "<th>şehir</th>" in html              # table plugin
    assert "İkinci madde" in html and TURKISH in html
    assert '<span class="k">def</span>' in html or 'class="highlight"' in html
    assert "font-family" in html                                       # css theme embedded


def test_markdown_html_options(fixture, markup_ctx, tmp_path):
    source = fixture("sample.md")
    out = run(markup_ctx(tmp_path / "toc.html"), source, "html", toc=True, css_theme="github",
              title="Elle verilen başlık")
    html = out.read_text(encoding="utf-8")
    assert '<nav class="toc">' in html and 'href="#giris"' in html.replace("giriş", "giris")
    assert "<title>Elle verilen başlık</title>" in html
    assert "#0969da" in html                                           # github theme
    assert re.search(r'<h2 id="[^"]+">Giriş</h2>', html)


def test_markdown_embeds_images_as_data_uris(markup_ctx, fixture, tmp_path):
    work = tmp_path / "belge"
    work.mkdir()
    png = Path(fixture("sample.png")).read_bytes()
    (work / "resim.png").write_bytes(png)
    source = work / "yazi.md"
    source.write_text("# Başlık\n\n![deneme](resim.png)\n", encoding="utf-8")

    plain = run(markup_ctx(tmp_path / "plain.html"), source, "html")
    assert 'src="resim.png"' in plain.read_text(encoding="utf-8")

    embedded = run(markup_ctx(tmp_path / "embed.html"), source, "html", embed_images=True)
    html = embedded.read_text(encoding="utf-8")
    assert "src=\"data:image/png;base64," in html and "resim.png" not in html


def test_markdown_to_html_is_a_hub_edge():
    edge = next(cap for cap in TextMarkupConverter.capabilities
                if cap.target == "html" and "md" in cap.sources)
    assert edge.hub is True and edge.arity is Arity.ONE_TO_ONE


# --------------------------------------------------------------------------- #
# HTML -> Markdown / text
# --------------------------------------------------------------------------- #

def test_html_to_markdown(fixture, markup_ctx, tmp_path):
    out = run(markup_ctx(tmp_path / "out.md"), fixture("sample.html"), "md")
    md = out.read_text(encoding="utf-8")
    assert md.startswith("# Offline Converter örnek HTML")
    assert "**kalın**" in md and TURKISH in md
    assert "[bir bağlantı](https://example.com/)" in md


def test_html_to_markdown_can_strip_images_and_links(fixture, markup_ctx, tmp_path):
    out = run(markup_ctx(tmp_path / "clean.md"), fixture("sample.html"), "md",
              strip_images=True, strip_links=True)
    md = out.read_text(encoding="utf-8")
    assert "](" not in md and "![" not in md
    assert "bir bağlantı" in md            # the text stays, the address is gone


def test_html_and_markdown_to_plain_text(fixture, markup_ctx, tmp_path):
    text = run(markup_ctx(tmp_path / "page.txt"), fixture("sample.html"), "txt") \
        .read_text(encoding="utf-8")
    assert "<" not in text and "Offline Converter örnek HTML" in text
    assert "İstanbul, Kadıköy" in text     # the table cells survive

    text = run(markup_ctx(tmp_path / "doc.txt"), fixture("sample.md"), "txt") \
        .read_text(encoding="utf-8")
    assert "Offline Converter örnek belge" in text and "**" not in text


# --------------------------------------------------------------------------- #
# Office text paths (no COM)
# --------------------------------------------------------------------------- #

def test_docx_to_text_keeps_paragraphs_and_tables(fixture, markup_ctx, tmp_path):
    out = run(markup_ctx(tmp_path / "doc.txt"), fixture("sample.docx"), "txt")
    text = out.read_text(encoding="utf-8")
    assert text.startswith("Offline Converter örnek belge")
    assert f"Birinci paragraf: Türkçe karakterler {TURKISH} sorunsuz görünmeli." in text
    assert "Başlık A\tBaşlık B" in text and "Değer 1\tDeğer 2" in text

    out = run(markup_ctx(tmp_path / "notab.txt"), fixture("sample.docx"), "txt", keep_tables=False)
    assert "Başlık A" not in out.read_text(encoding="utf-8")


def test_docx_to_html_and_markdown(fixture, markup_ctx, tmp_path):
    html = run(markup_ctx(tmp_path / "doc.html"), fixture("sample.docx"), "html") \
        .read_text(encoding="utf-8")
    assert "<h1" in html and "<strong>kalın</strong>" in html and "<table>" in html
    assert "Değer 2" in html

    md = run(markup_ctx(tmp_path / "doc.md"), fixture("sample.docx"), "md").read_text(encoding="utf-8")
    assert md.startswith("# Offline Converter örnek belge")
    assert "**kalın**" in md and "*italik*" in md


def test_pptx_to_text_and_markdown(fixture, markup_ctx, tmp_path):
    text = run(markup_ctx(tmp_path / "slides.txt"), fixture("sample.pptx"), "txt") \
        .read_text(encoding="utf-8")
    assert "Offline Converter" in text and f"Örnek sunum — {TURKISH}" in text
    assert "Üçüncü madde: Çağrı & Gökçe" in text

    md = run(markup_ctx(tmp_path / "slides.md"), fixture("sample.pptx"), "md") \
        .read_text(encoding="utf-8")
    assert md.count("## ") == 3                       # one heading per slide
    assert "## Maddeler" in md and "- Birinci madde: şğüçöı" in md


def test_rtf_to_text(fixture, markup_ctx, tmp_path):
    out = run(markup_ctx(tmp_path / "out.txt"), fixture("sample.rtf"), "txt")
    text = out.read_text(encoding="utf-8")
    assert "This is a sample RTF file with a bold word." in text
    assert f"Türkçe karakterler: {TURKISH}" in text


# --------------------------------------------------------------------------- #
# Source code and plain text
# --------------------------------------------------------------------------- #

def test_source_code_to_html_uses_pygments(markup_ctx, tmp_path):
    source = tmp_path / "kod.py"
    source.write_text('def merhaba(ad: str) -> str:\n    return f"Merhaba {ad}"\n', encoding="utf-8")
    html = run(markup_ctx(tmp_path / "kod.html"), source, "html", linenos=True) \
        .read_text(encoding="utf-8")
    assert 'class="highlight"' in html and "merhaba" in html
    assert "linenos" in html
    assert ".highlight" in html                       # pygments style sheet embedded


def test_plain_text_to_html(fixture, markup_ctx, tmp_path):
    html = run(markup_ctx(tmp_path / "metin.html"), fixture("sample.txt"), "html") \
        .read_text(encoding="utf-8")
    assert "<pre" in html and "Offline Converter örnek metin dosyası" in html


# --------------------------------------------------------------------------- #
# Re-encoding
# --------------------------------------------------------------------------- #

def test_reencode_cp1254_to_utf8_bom_with_crlf(fixture, markup_ctx, tmp_path):
    source = fixture("sample_cp1254.txt")
    out = run(markup_ctx(tmp_path / "utf8.txt"), source, "txt", op="reencode",
              output_encoding="utf-8-sig", newline="crlf")
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    text = raw.decode("utf-8-sig")
    assert "Bu dosya Türkçe karakterler içerir: şğüçöı ŞĞÜÇÖİ" in text
    assert text == source.read_bytes().decode("cp1254").replace("\r\n", "\n").replace("\n", "\r\n")


def test_reencode_back_to_cp1254_with_lf(fixture, markup_ctx, tmp_path):
    source = fixture("sample.txt")
    out = run(markup_ctx(tmp_path / "cp1254.txt"), source, "txt", op="reencode",
              output_encoding="cp1254", newline="lf")
    raw = out.read_bytes()
    assert b"\r\n" not in raw
    assert raw.decode("cp1254") == source.read_text(encoding="utf-8")


def test_reencode_strips_an_existing_bom(markup_ctx, tmp_path):
    source = tmp_path / "bom.txt"
    source.write_bytes(b"\xef\xbb\xbf" + "Türkçe\n".encode())
    out = run(markup_ctx(tmp_path / "clean.txt"), source, "txt", op="reencode")
    assert out.read_bytes() == "Türkçe\n".encode()


def test_reencode_csv_keeps_the_data(fixture, markup_ctx, tmp_path):
    out = run(markup_ctx(tmp_path / "out.csv"), fixture("sample.csv"), "csv", op="reencode",
              output_encoding="utf-8-sig")
    text = out.read_bytes().decode("utf-8-sig")
    assert text.splitlines()[1].startswith("1,Ayşe")


# --------------------------------------------------------------------------- #
# Encoding detection
# --------------------------------------------------------------------------- #

def test_detect_encoding(fixture):
    assert M.detect_encoding(b"merhaba") == "utf-8"
    assert M.detect_encoding("Türkçe şğüçöı".encode()) == "utf-8"
    assert M.detect_encoding(b"\xef\xbb\xbfmerhaba") == "utf-8-sig"
    assert M.detect_encoding("merhaba".encode("utf-16")) == "utf-16"
    assert M.detect_encoding(b"\x81\x8d", "cp1254") == "cp1254"

    data = fixture("sample_cp1254.txt").read_bytes()
    detected = M.detect_encoding(data)
    assert detected == "cp1254"
    text, used = M.read_text(fixture("sample_cp1254.txt"))
    assert used == "cp1254"
    assert text == fixture("sample.txt").read_text(encoding="utf-8")


def test_read_text_normalises_newlines(tmp_path):
    source = tmp_path / "crlf.txt"
    source.write_bytes("bir\r\niki\riki buçuk\nüç\n".encode())
    text, _ = M.read_text(source)
    assert text == "bir\niki\niki buçuk\nüç\n"


def test_write_text_replaces_unmappable_characters(tmp_path):
    out = tmp_path / "ascii.txt"
    M.write_text(out, "Türkçe €\n", "ascii", "lf")
    assert out.read_bytes() == b"T?rk?e ?\n"


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

def test_reencode_capabilities_cover_the_text_formats():
    ops = {next(iter(cap.sources)): cap for cap in TextMarkupConverter.capabilities
           if cap.op == "reencode"}
    for fid in ("txt", "md", "html", "csv", "json", "yaml", "ini", "py"):
        assert fid in ops and ops[fid].target == fid
    CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)


def test_unsupported_pair_raises(markup_ctx, fixture, tmp_path):
    with pytest.raises(errors.ConversionError):
        run(markup_ctx(tmp_path / "out.md"), fixture("sample.txt"), "md")
