"""Offline test-fixture generator for the offconv test-suite.

Writes small, deterministic sample files for every format family the
converter handles into ``tests/fixtures/generated/`` (by default) and a
``manifest.json`` next to them.  Everything is produced locally with the
libraries in the project venv plus ``ffmpeg`` on PATH -- no network access,
no reliance on system fonts or pre-existing sample data.

Usage as a script::

    python tests/fixtures/make_fixtures.py [--out DIR] [--force] [-v]

Usage from Python / pytest::

    from make_fixtures import generate
    paths = generate()            # {"sample.docx": Path(...), ...}

``generate`` is idempotent: files that already exist (and are non-empty) are
left untouched unless ``force=True``.  Every generator is isolated, so a
missing encoder for one format only logs a warning and that name is simply
absent from the returned mapping.
"""
from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

log = logging.getLogger("offconv.fixtures")

HERE = Path(__file__).resolve().parent
DEFAULT_OUT_DIR = HERE / "generated"
MANIFEST_NAME = "manifest.json"

# A fixed timestamp used wherever a container format records one, so that
# re-generating yields byte-identical files where the underlying library allows.
FIXED_DT = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
FIXED_ZIP_DT = (2024, 1, 1, 12, 0, 0)
FIXED_EPOCH = int(FIXED_DT.timestamp())

TURKISH = "şğüçöı ŞĞÜÇÖİ"

# --------------------------------------------------------------------------- #
# Shared sample content
# --------------------------------------------------------------------------- #

TEXT_LINES = [
    "Offline Converter örnek metin dosyası",
    "Bu dosya Türkçe karakterler içerir: şğüçöı ŞĞÜÇÖİ",
    "Satır 3: İstanbul, Ankara, İzmir, Çanakkale, Şanlıurfa",
    "Satır 4: Dönüşüm testleri için kullanılır.",
    "Satır 5: The quick brown fox jumps over the lazy dog.",
    "Satır 6: 0123456789 !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~",
    "Satır 7: Güneş doğudan doğar, batıdan batar.",
    "Satır 8: Çocuklar bahçede oynuyor.",
    "Satır 9: Öğretmen sınıfa girdi.",
    "Satır 10: Işık hızı yaklaşık 300.000 km/s'dir.",
    "Satır 11: Üzüm, şeftali, çilek ve karpuz.",
    "Satır 12: Tab\tile ayrılmış\talanlar.",
    "Satır 13: Boşluklu    satır   örneği.",
    "Satır 14: Sayılar: 3,14 ve 2.718 ve 1.000.000",
    "Satır 15: Tırnak \"içinde\" ve 'tek tırnak'.",
    "Satır 16: Uzun bir cümle, virgülle ayrılmış, birkaç yan cümlecik içeren, sonunda nokta olan.",
    "Satır 17: Kısa.",
    "Satır 18: Şiir gibi, satır satır, ölçülü.",
    "Satır 19: Son satırdan bir önceki satır.",
    "Satır 20: Son satır — bitti.",
]
TEXT = "\n".join(TEXT_LINES) + "\n"

CSV_ROWS = [
    ["id", "name", "city", "score", "note"],
    ["1", "Ayşe", "İstanbul, Kadıköy", "91.5", "ilk kayıt"],
    ["2", "Çağrı", "Ankara", "78", "orta"],
    ["3", "Gökçe", "İzmir", "85.25", "\"tırnaklı\" alan"],
    ["4", "Şule", "Şanlıurfa", "66", ""],
    ["5", "Ömer", "Çorum", "100", "tam puan"],
]

CUES = [  # (start_ms, end_ms, text)
    (500, 2000, "Merhaba dünya! Bu bir altyazı örneği."),
    (2500, 4000, "Türkçe karakterler: şğüçöı ŞĞÜÇÖİ"),
    (4500, 6000, "Üçüncü ve son satır."),
]

DATA_OBJ = {
    "name": "offconv fixture",
    "version": 1,
    "enabled": True,
    "ratio": 0.75,
    "türkçe": "şğüçöı",
    "tags": ["a", "b", "ç"],
    "nested": {"level": 2, "items": [1, 2, 3], "inner": {"key": "değer"}},
    "records": [
        {"id": 1, "label": "bir"},
        {"id": 2, "label": "iki"},
    ],
}


def _ms(ms: int, sep: str) -> str:
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


# --------------------------------------------------------------------------- #
# Image helpers
# --------------------------------------------------------------------------- #

@cache
def make_pattern(width: int = 320, height: int = 200, label: str = "offconv", alpha_corner: bool = False):
    """Colourful deterministic test pattern with a bit of text.  Cached."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    grad_v = Image.linear_gradient("L").resize((width, height))
    grad_h = Image.linear_gradient("L").rotate(90, expand=True).resize((width, height))
    radial = ImageOps.invert(Image.radial_gradient("L").resize((width, height)))
    img = Image.merge("RGB", (grad_h, grad_v, radial))
    draw = ImageDraw.Draw(img)

    bars = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0),
            (255, 0, 255), (0, 255, 255), (255, 255, 255), (0, 0, 0)]
    bar_w = width / len(bars)
    bar_h = height // 6
    for i, colour in enumerate(bars):
        draw.rectangle([int(i * bar_w), 0, int((i + 1) * bar_w) - 1, bar_h], fill=colour)

    lw = max(1, width // 160)
    draw.ellipse([width * 0.62, height * 0.40, width * 0.92, height * 0.92],
                 fill=(255, 140, 0), outline=(0, 0, 0), width=lw)
    draw.rectangle([width * 0.06, height * 0.48, width * 0.42, height * 0.90],
                   outline=(255, 255, 255), width=lw)

    size = max(10, height // 10)
    try:
        font = ImageFont.load_default(size=size)
    except Exception:  # very old Pillow without sized default font
        font = ImageFont.load_default()
    draw.text((width * 0.06, height * 0.22), f"{label} {TURKISH.split()[0]}",
              fill=(255, 255, 255), font=font, stroke_width=max(1, size // 12), stroke_fill=(0, 0, 0))
    draw.text((width * 0.06, height * 0.22 + size * 1.2), f"{width}x{height}",
              fill=(255, 255, 0), font=font, stroke_width=max(1, size // 12), stroke_fill=(0, 0, 0))

    if alpha_corner:
        img = img.convert("RGBA")
        mask = Image.new("L", (width, height), 255)
        ImageDraw.Draw(mask).rectangle([width * 0.75, height * 0.75, width, height], fill=0)
        img.putalpha(mask)
    return img


def _png_bytes(width: int, height: int, label: str = "offconv") -> bytes:
    buf = io.BytesIO()
    make_pattern(width, height, label).save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _jpeg_bytes(width: int, height: int, label: str = "offconv", quality: int = 80) -> bytes:
    buf = io.BytesIO()
    make_pattern(width, height, label).save(buf, "JPEG", quality=quality)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #

Generator = Callable[[Path], None]
_REGISTRY: dict[str, Generator] = {}


def fixture(name: str) -> Callable[[Generator], Generator]:
    def deco(fn: Generator) -> Generator:
        if name in _REGISTRY:
            raise RuntimeError(f"duplicate fixture name {name!r}")
        _REGISTRY[name] = fn
        return fn
    return deco


def _write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.write_bytes(text.encode(encoding))


def _normalize_zip(path: Path) -> None:
    """Rewrite a zip in place with fixed member timestamps (order and content kept).

    python-docx / openpyxl / python-pptx stamp every member with "now", which is
    the only thing that makes their output differ from run to run.
    """
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w") as zout:
        for zi in zin.infolist():
            nz = zipfile.ZipInfo(zi.filename, date_time=FIXED_ZIP_DT)
            nz.compress_type = zipfile.ZIP_DEFLATED
            nz.external_attr = zi.external_attr
            zout.writestr(nz, zin.read(zi))
    tmp.replace(path)


_PDF_ID_RE = re.compile(rb"/ID\s*\[\s*<([0-9A-Fa-f]{32})>\s*<([0-9A-Fa-f]{32})>\s*\]")


def _pin_pdf_id(path: Path, seed: str) -> None:
    """Replace MuPDF's random trailer ``/ID`` with a fixed one of identical length.

    Only the two 16-byte hex strings change, so every byte offset in the xref
    table stays valid.  Not used for encrypted files, whose key material is
    random by design anyway.
    """
    data = path.read_bytes()
    matches = list(_PDF_ID_RE.finditer(data))
    if len(matches) != 1:
        return
    fixed = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32].upper().encode("ascii")
    m = matches[0]
    data = data[:m.start(1)] + fixed + data[m.end(1):m.start(2)] + fixed + data[m.end(2):]
    path.write_bytes(data)


# --------------------------------------------------------------------------- #
# Documents
# --------------------------------------------------------------------------- #

@fixture("sample.txt")
def gen_txt(path: Path) -> None:
    _write_text(path, TEXT)


@fixture("sample_cp1254.txt")
def gen_txt_cp1254(path: Path) -> None:
    _write_text(path, TEXT, encoding="cp1254")


@fixture("sample.md")
def gen_md(path: Path) -> None:
    md = f"""# Offline Converter örnek belge

## Giriş

Bu bir **Markdown** belgesidir ve Türkçe karakterler içerir: {TURKISH}.
Bir [bağlantı](https://example.com/offconv) ve bir görsel referansı:

![Test deseni](sample.png)

## Liste

- Birinci madde
- İkinci madde
  - İç içe madde
- Üçüncü madde

1. Sıralı bir
2. Sıralı iki

## Tablo

| id | ad    | şehir     | puan |
|---:|-------|-----------|-----:|
| 1  | Ayşe  | İstanbul  | 91.5 |
| 2  | Çağrı | Ankara    | 78   |
| 3  | Gökçe | İzmir     | 85.25|

## Kod

```python
def merhaba(ad: str) -> str:
    return f"Merhaba, {{ad}}!"
```

> Alıntı satırı — *italik* ve `satır içi kod`.
"""
    _write_text(path, md)


@fixture("sample.html")
def gen_html(path: Path) -> None:
    img_uri = base64.b64encode(_png_bytes(64, 40, "html")).decode("ascii")
    rows = "\n".join(
        "      <tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in CSV_ROWS[1:]
    )
    head = "".join(f"<th>{c}</th>" for c in CSV_ROWS[0])
    html = f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="utf-8">
  <title>Offline Converter örnek sayfa</title>
  <style>body{{font-family:sans-serif;margin:2em}} table{{border-collapse:collapse}} td,th{{border:1px solid #888;padding:4px 8px}}</style>
</head>
<body>
  <h1>Offline Converter örnek HTML</h1>
  <p>Bu sayfa Türkçe karakterler içerir: {TURKISH}.</p>
  <p>İkinci paragraf: <strong>kalın</strong>, <em>italik</em> ve <a href="https://example.com/">bir bağlantı</a>.</p>
  <table>
    <thead><tr>{head}</tr></thead>
    <tbody>
{rows}
    </tbody>
  </table>
  <p><img alt="test deseni" width="64" height="40" src="data:image/png;base64,{img_uri}"></p>
</body>
</html>
"""
    _write_text(path, html)


@fixture("sample.csv")
def gen_csv(path: Path) -> None:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(CSV_ROWS)
    _write_text(path, buf.getvalue())


@fixture("sample.json")
def gen_json(path: Path) -> None:
    _write_text(path, json.dumps(DATA_OBJ, ensure_ascii=False, indent=2) + "\n")


@fixture("sample.yaml")
def gen_yaml(path: Path) -> None:
    import yaml
    _write_text(path, yaml.safe_dump(DATA_OBJ, allow_unicode=True, sort_keys=False))


@fixture("sample.toml")
def gen_toml(path: Path) -> None:
    import tomli_w
    _write_text(path, tomli_w.dumps(DATA_OBJ))


@fixture("sample.xml")
def gen_xml(path: Path) -> None:
    import xml.etree.ElementTree as ET
    root = ET.Element("catalog", {"name": "offconv fixture", "lang": "tr"})
    for row in CSV_ROWS[1:]:
        rec = ET.SubElement(root, "record", {"id": row[0]})
        for key, val in zip(CSV_ROWS[0][1:], row[1:], strict=True):
            ET.SubElement(rec, key).text = val
    note = ET.SubElement(root, "note")
    note.text = f"Türkçe karakterler: {TURKISH}"
    ET.indent(root)
    body = ET.tostring(root, encoding="unicode")
    _write_text(path, '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n")


@fixture("sample.rtf")
def gen_rtf(path: Path) -> None:
    def esc(s: str) -> str:
        return "".join(ch if ord(ch) < 128 else f"\\u{ord(ch)}?" for ch in s)
    rtf = (
        "{\\rtf1\\ansi\\ansicpg1254\\deff0{\\fonttbl{\\f0\\fswiss Arial;}}\n"
        "\\f0\\fs24 This is a sample RTF file with a {\\b bold} word.\\par\n"
        + esc(f"T\u00fcrk\u00e7e karakterler: {TURKISH}") + "\\par\n"
        + esc("\u0130kinci paragraf, ") + "{\\i italik} ve {\\ul " + esc("altı çizili") + "}.\\par\n"
        "}\n"
    )
    _write_text(path, rtf, encoding="ascii")


@fixture("sample.svg")
def gen_svg(path: Path) -> None:
    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200" viewBox="0 0 320 200">
  <rect x="0" y="0" width="320" height="200" fill="#1e3a8a"/>
  <rect x="20" y="20" width="120" height="80" rx="8" fill="#f59e0b" stroke="#000" stroke-width="3"/>
  <circle cx="230" cy="110" r="60" fill="#10b981" stroke="#fff" stroke-width="4"/>
  <text x="20" y="160" font-family="sans-serif" font-size="24" fill="#fff">offconv {TURKISH.split()[0]}</text>
</svg>
"""
    _write_text(path, svg)


@fixture("sample.docx")
def gen_docx(path: Path) -> None:
    import docx
    from docx.shared import Inches

    d = docx.Document()
    d.core_properties.author = "offconv fixtures"
    d.core_properties.title = "Offline Converter örnek belge"
    d.core_properties.created = FIXED_DT.replace(tzinfo=None)
    d.core_properties.modified = FIXED_DT.replace(tzinfo=None)
    d.add_heading("Offline Converter örnek belge", level=1)
    d.add_paragraph(f"Birinci paragraf: Türkçe karakterler {TURKISH} sorunsuz görünmeli.")
    p = d.add_paragraph("İkinci paragraf: ")
    p.add_run("kalın").bold = True
    p.add_run(" ve ")
    p.add_run("italik").italic = True
    p.add_run(" metin; çğıöşü ÇĞİÖŞÜ.")
    table = d.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    for r, row in enumerate([["Başlık A", "Başlık B"], ["Değer 1", "Değer 2"]]):
        for c, val in enumerate(row):
            table.cell(r, c).text = val
    d.add_paragraph("Gömülü görsel:")
    d.add_picture(io.BytesIO(_png_bytes(160, 100, "docx")), width=Inches(2.5))
    d.save(str(path))
    _normalize_zip(path)


@fixture("sample.xlsx")
def gen_xlsx(path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    wb.properties.creator = "offconv fixtures"
    wb.properties.created = FIXED_DT.replace(tzinfo=None)
    wb.properties.modified = FIXED_DT.replace(tzinfo=None)
    ws = wb.active
    ws.title = "Veriler"
    ws.append(["id", "ad", "şehir", "puan"])
    for row in CSV_ROWS[1:]:
        ws.append([int(row[0]), row[1], row[2], float(row[3])])
    ws["C8"] = "Toplam"
    ws["D8"] = "=SUM(D2:D6)"
    ws2 = wb.create_sheet("Özet")
    ws2.append(["anahtar", "değer"])
    ws2.append(["kayıt sayısı", "=COUNTA(Veriler!A2:A6)"])
    ws2.append(["ortalama", "=AVERAGE(Veriler!D2:D6)"])
    ws2.append(["not", f"Türkçe: {TURKISH}"])
    ws2.append(["tarih", FIXED_DT.replace(tzinfo=None)])
    ws2.append(["oran", 0.75])
    # Workbook.save()/save_workbook() overwrite properties.modified with "now";
    # drive the writer directly so the pinned timestamp survives.
    from openpyxl.writer.excel import ExcelWriter
    ExcelWriter(wb, zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED, allowZip64=True)).save()
    _normalize_zip(path)


@fixture("sample.pptx")
def gen_pptx(path: Path) -> None:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    prs.core_properties.author = "offconv fixtures"
    prs.core_properties.created = FIXED_DT.replace(tzinfo=None)
    prs.core_properties.modified = FIXED_DT.replace(tzinfo=None)

    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = "Offline Converter"
    s1.placeholders[1].text = f"Örnek sunum — {TURKISH}"

    s2 = prs.slides.add_slide(prs.slide_layouts[1])
    s2.shapes.title.text = "Maddeler"
    tf = s2.placeholders[1].text_frame
    tf.text = "Birinci madde: şğüçöı"
    for txt in ("İkinci madde", "Üçüncü madde: Çağrı & Gökçe"):
        tf.add_paragraph().text = txt

    s3 = prs.slides.add_slide(prs.slide_layouts[6])
    s3.shapes.add_picture(io.BytesIO(_png_bytes(320, 200, "pptx")), Inches(1), Inches(1), width=Inches(6))
    tb = s3.shapes.add_textbox(Inches(1), Inches(5.2), Inches(6), Inches(0.8))
    tb.text_frame.text = "Görsel içeren slayt"
    prs.save(str(path))
    _normalize_zip(path)


@fixture("sample.epub")
def gen_epub(path: Path) -> None:
    body_paras = "\n".join(f"    <p>{line}</p>" for line in TEXT_LINES[:8])
    chapter = f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="tr" lang="tr">
  <head><title>Bölüm 1</title><meta charset="utf-8"/></head>
  <body>
    <h1>Bölüm 1: Başlangıç</h1>
{body_paras}
  </body>
</html>
"""
    nav = """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="tr" lang="tr">
  <head><title>İçindekiler</title><meta charset="utf-8"/></head>
  <body>
    <nav epub:type="toc" id="toc">
      <h1>İçindekiler</h1>
      <ol><li><a href="chapter1.xhtml">Bölüm 1: Başlangıç</a></li></ol>
    </nav>
  </body>
</html>
"""
    opf = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id" xml:lang="tr">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="pub-id">urn:uuid:9c1d1a3e-4b2f-4b7e-9d0a-0f0c0f0c0001</dc:identifier>
    <dc:title>Offline Converter örnek EPUB</dc:title>
    <dc:language>tr</dc:language>
    <dc:creator>offconv fixtures</dc:creator>
    <meta property="dcterms:modified">2024-01-01T12:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
    <item id="css" href="style.css" media-type="text/css"/>
  </manifest>
  <spine>
    <itemref idref="ch1"/>
  </spine>
</package>
"""
    container = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""
    css = "body { font-family: serif; line-height: 1.4; }\nh1 { color: #1e3a8a; }\n"

    def info(name: str, stored: bool = False) -> zipfile.ZipInfo:
        zi = zipfile.ZipInfo(name, date_time=FIXED_ZIP_DT)
        zi.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
        zi.external_attr = 0o644 << 16
        return zi

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(info("mimetype", stored=True), "application/epub+zip")
        zf.writestr(info("META-INF/container.xml"), container)
        zf.writestr(info("OEBPS/content.opf"), opf)
        zf.writestr(info("OEBPS/nav.xhtml"), nav)
        zf.writestr(info("OEBPS/chapter1.xhtml"), chapter)
        zf.writestr(info("OEBPS/style.css"), css)


def _build_pdf():
    """Build the 3-page PDF document in memory (shared by pdf + encrypted pdf)."""
    import pymupdf

    doc = pymupdf.open()
    jpeg = _jpeg_bytes(320, 200, "pdf", quality=75)
    for i in range(3):
        page = doc.new_page(width=595, height=842)  # A4 portrait, points
        page.insert_text((72, 80), f"Offline Converter örnek PDF — sayfa {i + 1}/3", fontname="helv", fontsize=18)
        y = 120
        for line in TEXT_LINES[i * 6:(i + 1) * 6]:
            page.insert_text((72, y), line, fontname="helv", fontsize=11)
            y += 16
        page.draw_rect(pymupdf.Rect(72, 230, 300, 300), color=(0.8, 0.1, 0.1), fill=(0.2, 0.4, 0.9), width=2)
        page.insert_text((80, 270), "çizilmiş dikdörtgen", fontname="helv", fontsize=12, color=(1, 1, 1))
        if i == 0:
            page.insert_image(pymupdf.Rect(72, 330, 392, 530), stream=jpeg)
            page.insert_text((72, 550), "Gömülü JPEG görsel", fontname="helv", fontsize=10)
    doc.set_metadata({
        "title": "Offline Converter örnek PDF",
        "author": "offconv fixtures",
        "creator": "make_fixtures.py",
        "producer": "PyMuPDF",
        "creationDate": "D:20240101120000Z",
        "modDate": "D:20240101120000Z",
    })
    return doc


@fixture("sample.pdf")
def gen_pdf(path: Path) -> None:
    doc = _build_pdf()
    doc.save(str(path), garbage=3, deflate=True)
    doc.close()
    _pin_pdf_id(path, "sample.pdf")


@fixture("sample_encrypted.pdf")
def gen_pdf_encrypted(path: Path) -> None:
    import pymupdf

    doc = _build_pdf()
    doc.save(
        str(path), garbage=3, deflate=True,
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="test123", owner_pw="test123-owner",
        permissions=pymupdf.PDF_PERM_ACCESSIBILITY | pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_COPY,
    )
    doc.close()


@fixture("sample_scanned.pdf")
def gen_pdf_scanned(path: Path) -> None:
    """A PDF whose single page is only a raster image of text (no text layer)."""
    import pymupdf

    src = pymupdf.open()
    page = src.new_page(width=595, height=842)
    page.insert_text((72, 80), "Taranmış belge örneği (sadece görsel)", fontname="helv", fontsize=20)
    y = 130
    for line in TEXT_LINES:
        page.insert_text((72, y), line, fontname="helv", fontsize=12)
        y += 20
    pix = page.get_pixmap(dpi=120, colorspace=pymupdf.csGRAY)
    png = pix.tobytes("png")
    src.close()

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=png)
    doc.set_metadata({"title": "Taranmış örnek", "creationDate": "D:20240101120000Z", "modDate": "D:20240101120000Z"})
    doc.save(str(path), garbage=3, deflate=True)
    doc.close()
    _pin_pdf_id(path, "sample_scanned.pdf")


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #

@fixture("sample.png")
def gen_png(path: Path) -> None:
    make_pattern(320, 200, "png", alpha_corner=True).save(str(path), "PNG", optimize=True)


@fixture("sample.jpg")
def gen_jpg(path: Path) -> None:
    from PIL import Image

    exif = Image.Exif()
    exif[0x0112] = 1                       # Orientation = normal
    exif[0x010F] = "offconv"               # Make
    exif[0x0110] = "fixture camera"        # Model
    exif[0x0131] = "make_fixtures.py"      # Software
    exif[0x0132] = "2024:01:01 12:00:00"   # DateTime
    ifd = exif.get_ifd(0x8769)             # Exif sub-IFD
    ifd[0x9003] = "2024:01:01 12:00:00"    # DateTimeOriginal
    ifd[0x9286] = b"ASCII\x00\x00\x00offconv fixture comment"  # UserComment
    make_pattern(320, 200, "jpg").save(str(path), "JPEG", quality=85, exif=exif.tobytes())


@fixture("sample.webp")
def gen_webp(path: Path) -> None:
    make_pattern(320, 200, "webp").save(str(path), "WEBP", quality=80, method=4)


@fixture("sample.bmp")
def gen_bmp(path: Path) -> None:
    make_pattern(320, 200, "bmp").save(str(path), "BMP")


@fixture("sample.gif")
def gen_gif(path: Path) -> None:
    from PIL import ImageDraw

    base = make_pattern(320, 200, "gif")
    frames = []
    for i in range(5):
        fr = base.copy()
        d = ImageDraw.Draw(fr)
        x = 20 + i * 60
        d.ellipse([x, 150, x + 40, 190], fill=(255, 255, 255), outline=(0, 0, 0), width=2)
        frames.append(fr.convert("P", palette="ADAPTIVE", colors=128))
    frames[0].save(str(path), "GIF", save_all=True, append_images=frames[1:], duration=200, loop=0, optimize=False)


@fixture("sample.tiff")
def gen_tiff(path: Path) -> None:
    img = make_pattern(320, 200, "tiff", alpha_corner=True)
    try:
        img.save(str(path), "TIFF", compression="tiff_lzw")
    except Exception:  # libtiff not compiled in
        img.save(str(path), "TIFF")


@fixture("sample.ico")
def gen_ico(path: Path) -> None:
    make_pattern(256, 256, "ico").save(str(path), "ICO", sizes=[(16, 16), (32, 32), (48, 48), (256, 256)])


@fixture("sample.heic")
def gen_heic(path: Path) -> None:
    import pillow_heif
    pillow_heif.register_heif_opener()
    make_pattern(320, 200, "heic").save(str(path), "HEIF", quality=80)


@fixture("sample.avif")
def gen_avif(path: Path) -> None:
    from PIL import features
    if not features.check("avif"):
        raise RuntimeError("Pillow was built without AVIF support")
    make_pattern(320, 200, "avif").save(str(path), "AVIF", quality=60, speed=8)


@fixture("sample.tga")
def gen_tga(path: Path) -> None:
    make_pattern(320, 200, "tga").save(str(path), "TGA", compression="tga_rle")


@fixture("sample_large.jpg")
def gen_large_jpg(path: Path) -> None:
    make_pattern(4000, 2500, "large").save(str(path), "JPEG", quality=70, optimize=True, progressive=True)


# --------------------------------------------------------------------------- #
# Audio / video via ffmpeg
# --------------------------------------------------------------------------- #

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

SINE_2S = "sine=frequency=440:sample_rate=44100:duration=2"
SINE_3S = "sine=frequency=440:sample_rate=44100:duration=3"
TESTSRC_3S = "testsrc2=size=320x240:rate=25:duration=3"


def _ffmpeg(target: Path, *args: str, timeout: float = 120) -> None:
    if not FFMPEG:
        raise RuntimeError("ffmpeg not found on PATH")
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args,
           "-fflags", "+bitexact", "-flags", "+bitexact", "-map_metadata", "-1", str(target)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()[-500:]}")


@fixture("sample.wav")
def gen_wav(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", SINE_2S, "-c:a", "pcm_s16le")


@fixture("sample_stereo.wav")
def gen_wav_stereo(path: Path) -> None:
    _ffmpeg(path,
            "-f", "lavfi", "-i", SINE_2S,
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100:duration=2",
            "-filter_complex", "[0:a][1:a]join=inputs=2:channel_layout=stereo[a]",
            "-map", "[a]", "-c:a", "pcm_s16le")


@fixture("sample.mp3")
def gen_mp3(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", SINE_2S, "-c:a", "libmp3lame", "-b:a", "128k")


@fixture("sample.flac")
def gen_flac(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", SINE_2S, "-c:a", "flac")


@fixture("sample.m4a")
def gen_m4a(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", SINE_2S, "-c:a", "aac", "-b:a", "128k")


@fixture("sample.ogg")
def gen_ogg(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", SINE_2S, "-c:a", "libvorbis", "-q:a", "4")


@fixture("sample.opus")
def gen_opus(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", SINE_2S, "-c:a", "libopus", "-b:a", "64k")


def _video(path: Path, *codec_args: str, audio: bool = True, timeout: float = 120) -> None:
    inputs = ["-f", "lavfi", "-i", TESTSRC_3S]
    if audio:
        inputs += ["-f", "lavfi", "-i", SINE_3S]
    _ffmpeg(path, *inputs, "-shortest", "-pix_fmt", "yuv420p", *codec_args, timeout=timeout)


@fixture("sample.mp4")
def gen_mp4(path: Path) -> None:
    _video(path, "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
           "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart")


@fixture("sample_silent.mp4")
def gen_mp4_silent(path: Path) -> None:
    _video(path, "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-an",
           "-movflags", "+faststart", audio=False)


@fixture("sample.avi")
def gen_avi(path: Path) -> None:
    _video(path, "-c:v", "mpeg4", "-q:v", "6", "-c:a", "libmp3lame", "-b:a", "96k")


@fixture("sample.mkv")
def gen_mkv(path: Path) -> None:
    _video(path, "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-c:a", "aac", "-b:a", "96k")


@fixture("sample.mov")
def gen_mov(path: Path) -> None:
    _video(path, "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-c:a", "aac", "-b:a", "96k")


@fixture("sample.webm")
def gen_webm(path: Path) -> None:
    try:
        _video(path, "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1",
               "-b:v", "300k", "-c:a", "libopus", "-b:a", "64k", timeout=60)
    except Exception as exc:  # fall back to VP8 if VP9 is unavailable or too slow
        log.warning("webm: VP9 failed (%s); falling back to VP8", exc)
        _video(path, "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8",
               "-b:v", "300k", "-c:a", "libopus", "-b:a", "64k")


@fixture("sample_video.gif")
def gen_video_gif(path: Path) -> None:
    _ffmpeg(path, "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=1", "-f", "gif")


# --------------------------------------------------------------------------- #
# Subtitles
# --------------------------------------------------------------------------- #

@fixture("sample.srt")
def gen_srt(path: Path) -> None:
    blocks = [f"{i}\n{_ms(s, ',')} --> {_ms(e, ',')}\n{t}\n" for i, (s, e, t) in enumerate(CUES, 1)]
    _write_text(path, "\n".join(blocks))


@fixture("sample.vtt")
def gen_vtt(path: Path) -> None:
    blocks = [f"{i}\n{_ms(s, '.')} --> {_ms(e, '.')}\n{t}\n" for i, (s, e, t) in enumerate(CUES, 1)]
    _write_text(path, "WEBVTT\n\n" + "\n".join(blocks))


@fixture("sample.ass")
def gen_ass(path: Path) -> None:
    import pysubs2

    subs = pysubs2.SSAFile()
    subs.info["Title"] = "Offline Converter örnek altyazı"
    subs.info["PlayResX"] = "320"
    subs.info["PlayResY"] = "240"
    for start, end, text in CUES:
        subs.append(pysubs2.SSAEvent(start=start, end=end, text=text))
    subs.save(str(path), format_="ass", encoding="utf-8")


# --------------------------------------------------------------------------- #
# Archives
# --------------------------------------------------------------------------- #

def _archive_members() -> list[tuple[str, bytes]]:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(CSV_ROWS)
    return [("sample.txt", TEXT.encode("utf-8")),
            ("nested/sample.csv", buf.getvalue().encode("utf-8"))]


@fixture("sample.zip")
def gen_zip(path: Path) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in _archive_members():
            zi = zipfile.ZipInfo(name, date_time=FIXED_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, data)


@fixture("sample.7z")
def gen_7z(path: Path) -> None:
    import tempfile

    import py7zr

    # py7zr stamps writestr() members with "now" but write() uses the file's
    # mtime, so stage the members on disk with a pinned mtime for stable output.
    with tempfile.TemporaryDirectory() as tmp, py7zr.SevenZipFile(str(path), "w") as z:
        for name, data in _archive_members():
            src = Path(tmp, *name.split("/"))
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(data)
            os.utime(src, (FIXED_EPOCH, FIXED_EPOCH))
            z.write(src, arcname=name)


@fixture("sample.tar.gz")
def gen_targz(path: Path) -> None:
    with path.open("wb") as fh, \
            gzip.GzipFile(filename="sample.tar", mode="wb", fileobj=fh, mtime=FIXED_EPOCH) as gz, \
            tarfile.open(fileobj=gz, mode="w") as tar:
        for name, data in _archive_members():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mtime = FIXED_EPOCH
            ti.mode = 0o644
            ti.uname = ti.gname = "offconv"
            tar.addfile(ti, io.BytesIO(data))


# --------------------------------------------------------------------------- #
# Fonts
# --------------------------------------------------------------------------- #

def _build_ttf():
    """A tiny but valid TrueType font (space, A, B, O) built with fontTools."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    def box(x0, y0, x1, y1, hole=None):
        pen = TTGlyphPen(None)
        pen.moveTo((x0, y0))
        pen.lineTo((x1, y0))
        pen.lineTo((x1, y1))
        pen.lineTo((x0, y1))
        pen.closePath()
        if hole:
            hx0, hy0, hx1, hy1 = hole
            pen.moveTo((hx0, hy0))
            pen.lineTo((hx0, hy1))
            pen.lineTo((hx1, hy1))
            pen.lineTo((hx1, hy0))
            pen.closePath()
        return pen.glyph()

    def empty():
        return TTGlyphPen(None).glyph()

    order = [".notdef", "space", "A", "B", "O"]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({0x20: "space", 0x41: "A", 0x42: "B", 0x4F: "O"})
    fb.setupGlyf({
        ".notdef": box(50, 0, 550, 700, hole=(100, 50, 500, 650)),
        "space": empty(),
        "A": box(50, 0, 600, 700),
        "B": box(50, 0, 500, 500),
        "O": box(50, 0, 600, 700, hole=(150, 100, 500, 600)),
    })
    fb.setupHorizontalMetrics({".notdef": (600, 50), "space": (300, 0), "A": (650, 50), "B": (550, 50), "O": (650, 50)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "OffConvTest", "styleName": "Regular",
                       "uniqueFontIdentifier": "OffConvTest-Regular;offconv fixtures",
                       "fullName": "OffConvTest Regular", "psName": "OffConvTest-Regular", "version": "Version 1.000"})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    fb.font["head"].created = fb.font["head"].modified = 3_913_056_000  # 2024-01-01 in Mac epoch seconds
    return fb.font


@fixture("sample.ttf")
def gen_ttf(path: Path) -> None:
    _build_ttf().save(str(path))


@fixture("sample.woff2")
def gen_woff2(path: Path) -> None:
    import brotli  # noqa: F401  (fontTools needs it for WOFF2)
    font = _build_ttf()
    font.flavor = "woff2"
    font.save(str(path))


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(out_dir: Path, paths: dict[str, Path], failed: dict[str, str]) -> Path:
    files = {}
    for name in sorted(paths):
        p = paths[name]
        files[name] = {"size": p.stat().st_size, "sha256": _sha256(p)}
    manifest = {
        "count": len(files),
        "total_bytes": sum(f["size"] for f in files.values()),
        "files": files,
        "failed": dict(sorted(failed.items())),
    }
    mpath = out_dir / MANIFEST_NAME
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return mpath


def generate(out_dir: Path | str | None = None, force: bool = False) -> dict[str, Path]:
    """Generate all fixtures into *out_dir*; return ``{name: path}`` for the ones present.

    Existing non-empty files are reused unless *force* is true.  A failing
    generator is logged as a warning and simply omitted from the result.
    """
    out_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, Path] = {}
    failed: dict[str, str] = {}
    t0 = time.perf_counter()

    for name, fn in _REGISTRY.items():
        target = out_dir / name
        if not force and target.is_file() and target.stat().st_size > 0:
            results[name] = target
            continue
        t1 = time.perf_counter()
        try:
            fn(target)
            if not target.is_file() or target.stat().st_size == 0:
                raise RuntimeError("generator produced no output")
        except Exception as exc:   # every generator is isolated: one failure must not stop the rest
            failed[name] = f"{type(exc).__name__}: {exc}"
            log.warning("fixture %s could not be generated: %s", name, failed[name])
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        results[name] = target
        log.debug("generated %s (%d bytes, %.2fs)", name, target.stat().st_size, time.perf_counter() - t1)

    write_manifest(out_dir, results, failed)
    log.info("fixtures: %d ok, %d failed, %.1fs (%s)", len(results), len(failed), time.perf_counter() - t0, out_dir)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="output directory")
    ap.add_argument("--force", action="store_true", help="regenerate even if files exist")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")

    paths = generate(args.out, force=args.force)
    manifest = json.loads((args.out / MANIFEST_NAME).read_text(encoding="utf-8"))
    width = max(len(n) for n in _REGISTRY)
    for name in _REGISTRY:
        if name in paths:
            print(f"  {name:<{width}}  {manifest['files'][name]['size']:>9,d} B")
        else:
            print(f"  {name:<{width}}  FAILED: {manifest['failed'].get(name, '?')}")
    print(f"\n{manifest['count']} files, {manifest['total_bytes'] / 1_048_576:.2f} MiB total, "
          f"{len(manifest['failed'])} failed -> {args.out}")
    return 0 if not manifest["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
