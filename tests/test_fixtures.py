"""Smoke tests for the offline fixture generator.

Every other test module relies on these sample files, so this one makes sure
they exist, are non-empty and are accepted by real parsers.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tarfile
import time
import zipfile

import pytest

# Everything the generator is expected to produce on a machine with the project
# venv + ffmpeg.  HEIC/AVIF are excluded because their encoders are optional.
HEADLINE = [
    # documents
    "sample.docx", "sample.xlsx", "sample.pptx", "sample.txt", "sample_cp1254.txt", "sample.md",
    "sample.html", "sample.csv", "sample.json", "sample.yaml", "sample.toml", "sample.xml",
    "sample.rtf", "sample.epub", "sample.svg", "sample.pdf", "sample_encrypted.pdf", "sample_scanned.pdf",
    # images
    "sample.png", "sample.jpg", "sample.webp", "sample.bmp", "sample.gif", "sample.tiff", "sample.ico",
    "sample.tga", "sample_large.jpg",
    # audio
    "sample.wav", "sample.mp3", "sample.flac", "sample.m4a", "sample.ogg", "sample.opus", "sample_stereo.wav",
    # video
    "sample.mp4", "sample.avi", "sample.mkv", "sample.mov", "sample.webm", "sample_silent.mp4", "sample_video.gif",
    # subtitles / archives / fonts
    "sample.srt", "sample.vtt", "sample.ass",
    "sample.zip", "sample.7z", "sample.tar.gz",
    "sample.ttf", "sample.woff2",
]
OPTIONAL = ["sample.heic", "sample.avif"]


def _ffprobe(path) -> dict:
    exe = shutil.which("ffprobe")
    if not exe:
        pytest.fail("ffprobe is required for the media fixtures but is not on PATH")
    out = subprocess.run(
        [exe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,channels:format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60,
    ).stdout
    return json.loads(out)


# --------------------------------------------------------------------------- #
# Generation itself
# --------------------------------------------------------------------------- #

def test_headline_files_exist(fixtures_dir, fixture_paths):
    missing = [
        name for name in HEADLINE
        if name not in fixture_paths or not (fixtures_dir / name).is_file() or (fixtures_dir / name).stat().st_size == 0
    ]
    assert not missing, f"fixtures that failed to generate: {missing}"
    assert set(fixture_paths) <= set(HEADLINE) | set(OPTIONAL), "registry contains unlisted fixtures"


def test_manifest_matches_files(fixtures_dir, fixture_paths):
    manifest = json.loads((fixtures_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["count"] == len(fixture_paths)
    assert set(manifest["files"]) == set(fixture_paths)
    assert manifest["total_bytes"] == sum(p.stat().st_size for p in fixture_paths.values())
    assert manifest["total_bytes"] < 5 * 1024 * 1024, "fixture set grew beyond the 5 MB budget"
    for name in ("sample.txt", "sample.pdf", "sample.mp4"):
        expected = hashlib.sha256((fixtures_dir / name).read_bytes()).hexdigest()
        assert manifest["files"][name]["sha256"] == expected


def test_generate_is_idempotent(fixture_module, fixture_paths):
    before = {name: path.stat().st_mtime_ns for name, path in fixture_paths.items()}
    t0 = time.perf_counter()
    again = fixture_module.generate()
    assert time.perf_counter() - t0 < 5, "second generate() should only hash existing files"
    assert set(again) == set(fixture_paths)
    after = {name: path.stat().st_mtime_ns for name, path in again.items()}
    assert after == before, "existing fixtures must not be rewritten without force=True"


def test_failed_generator_is_isolated(fixture_module, tmp_path, monkeypatch, caplog):
    """One broken generator must only log a warning and drop that name."""
    def boom(path):
        raise RuntimeError("encoder exploded")

    # keep this fast: only run one broken and one healthy generator
    monkeypatch.setattr(fixture_module, "_REGISTRY",
                        {"sample.txt": boom, "sample.csv": fixture_module.gen_csv})
    with caplog.at_level("WARNING", logger="offconv.fixtures"):
        result = fixture_module.generate(tmp_path)
    assert set(result) == {"sample.csv"}
    assert not (tmp_path / "sample.txt").exists()
    assert "sample.txt" in caplog.text and "encoder exploded" in caplog.text
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert "sample.txt" in manifest["failed"]


# --------------------------------------------------------------------------- #
# Documents
# --------------------------------------------------------------------------- #

def test_docx_opens_with_python_docx(fixture):
    import docx

    d = docx.Document(str(fixture("sample.docx")))
    texts = [p.text for p in d.paragraphs]
    assert texts[0].startswith("Offline Converter")
    assert any("şğüçöı" in t for t in texts)
    assert len(d.tables) == 1 and len(d.tables[0].rows) == 2 and len(d.tables[0].columns) == 2
    assert len(d.inline_shapes) == 1


def test_xlsx_opens_with_openpyxl(fixture):
    from openpyxl import load_workbook

    wb = load_workbook(str(fixture("sample.xlsx")))
    assert wb.sheetnames == ["Veriler", "Özet"]
    ws = wb["Veriler"]
    assert ws.max_row == 8 and ws["A1"].value == "id"
    assert str(ws["D8"].value).startswith("=SUM(")


def test_pptx_opens_with_python_pptx(fixture):
    from pptx import Presentation

    prs = Presentation(str(fixture("sample.pptx")))
    assert len(prs.slides) == 3
    pictures = [s for slide in prs.slides for s in slide.shapes if s.shape_type == 13]  # MSO_SHAPE_TYPE.PICTURE
    assert len(pictures) == 1


def test_pdf_has_three_pages(fixture):
    import pymupdf

    doc = pymupdf.open(str(fixture("sample.pdf")))
    assert doc.page_count == 3
    assert "sayfa 1/3" in doc[0].get_text()
    assert len(doc[0].get_images()) == 1


def test_encrypted_pdf_requires_password(fixture):
    import pymupdf

    doc = pymupdf.open(str(fixture("sample_encrypted.pdf")))
    assert doc.needs_pass
    assert doc.authenticate("wrong") == 0
    assert doc.authenticate("test123") > 0
    assert doc.page_count == 3


def test_scanned_pdf_is_image_only(fixture):
    import pymupdf

    doc = pymupdf.open(str(fixture("sample_scanned.pdf")))
    assert doc.page_count == 1
    assert doc[0].get_text().strip() == ""
    assert len(doc[0].get_images()) == 1


def test_text_encodings(fixture):
    utf8 = fixture("sample.txt").read_text(encoding="utf-8")
    assert len(utf8.splitlines()) == 20 and "şğüçöı" in utf8
    assert fixture("sample_cp1254.txt").read_bytes().decode("cp1254") == utf8


def test_structured_text_formats(fixture):
    import csv
    import tomllib
    import xml.etree.ElementTree as ET

    import yaml

    rows = list(csv.reader(fixture("sample.csv").read_text(encoding="utf-8").splitlines()))
    assert len(rows) == 6 and rows[1][2] == "İstanbul, Kadıköy"
    assert json.loads(fixture("sample.json").read_text(encoding="utf-8"))["nested"]["inner"]["key"] == "değer"
    assert yaml.safe_load(fixture("sample.yaml").read_text(encoding="utf-8"))["türkçe"] == "şğüçöı"
    assert tomllib.loads(fixture("sample.toml").read_text(encoding="utf-8"))["nested"]["level"] == 2
    assert ET.parse(str(fixture("sample.xml"))).getroot().tag == "catalog"
    rtf = fixture("sample.rtf").read_bytes()
    assert rtf.startswith(rb"{\rtf1") and rb"{\b bold}" in rtf and rb"\u351?" in rtf
    assert b"data:image/png;base64," in fixture("sample.html").read_bytes()
    assert b"<circle" in fixture("sample.svg").read_bytes()
    md = fixture("sample.md").read_text(encoding="utf-8")
    assert "```python" in md and "| id |" in md and "![Test deseni](sample.png)" in md


def test_epub_is_valid_container(fixture):
    path = fixture("sample.epub")
    raw = path.read_bytes()
    assert raw[30:38] == b"mimetype" and raw[38:58] == b"application/epub+zip"
    with zipfile.ZipFile(path) as z:
        first = z.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        names = set(z.namelist())
        assert {"META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml", "OEBPS/chapter1.xhtml"} <= names
        assert b'version="3.0"' in z.read("OEBPS/content.opf")


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["sample.png", "sample.jpg", "sample.webp", "sample.bmp", "sample.tiff", "sample.tga"])
def test_images_open_with_pillow(fixture, name):
    from PIL import Image

    with Image.open(fixture(name)) as im:
        im.load()
        assert im.size == (320, 200)


def test_png_has_transparent_corner(fixture):
    from PIL import Image

    with Image.open(fixture("sample.png")) as im:
        assert im.mode == "RGBA"
        assert im.getpixel((0, 0))[3] == 255
        assert im.getpixel((319, 199))[3] == 0


def test_jpg_has_exif(fixture):
    from PIL import Image

    with Image.open(fixture("sample.jpg")) as im:
        exif = im.getexif()
        assert exif.get(0x0112) == 1  # Orientation
        assert b"offconv fixture comment" in exif.get_ifd(0x8769).get(0x9286, b"")  # UserComment


def test_animated_gifs_and_ico(fixture):
    from PIL import Image

    with Image.open(fixture("sample.gif")) as im:
        assert im.n_frames == 5 and im.size == (320, 200)
    with Image.open(fixture("sample_video.gif")) as im:
        assert im.n_frames == 10 and im.size == (160, 120)
    with Image.open(fixture("sample.ico")) as im:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= set(im.info["sizes"])
    with Image.open(fixture("sample_large.jpg")) as im:
        assert im.size == (4000, 2500)


def test_heic_opens(fixture):
    import pillow_heif
    from PIL import Image

    pillow_heif.register_heif_opener()
    with Image.open(fixture("sample.heic")) as im:
        im.load()
        assert im.size == (320, 200)


def test_avif_opens(fixture):
    from PIL import Image

    with Image.open(fixture("sample.avif")) as im:
        im.load()
        assert im.size == (320, 200)


# --------------------------------------------------------------------------- #
# Media (ffprobe)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name, video, audio", [
    ("sample.avi", "mpeg4", "mp3"),
    ("sample.mp4", "h264", "aac"),
    ("sample.mkv", "h264", "aac"),
    ("sample.mov", "h264", "aac"),
])
def test_video_has_video_and_audio_streams(fixture, name, video, audio):
    info = _ffprobe(fixture(name))
    codecs = {s["codec_type"]: s["codec_name"] for s in info["streams"]}
    assert codecs.get("video") == video, codecs
    assert codecs.get("audio") == audio, codecs
    vs = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (vs["width"], vs["height"]) == (320, 240)
    assert 2.5 < float(info["format"]["duration"]) < 3.5


def test_webm_has_streams(fixture):
    info = _ffprobe(fixture("sample.webm"))
    codecs = {s["codec_type"]: s["codec_name"] for s in info["streams"]}
    assert codecs.get("video") in ("vp9", "vp8"), codecs
    assert codecs.get("audio") == "opus", codecs


def test_silent_mp4_has_no_audio(fixture):
    info = _ffprobe(fixture("sample_silent.mp4"))
    assert [s["codec_type"] for s in info["streams"]] == ["video"]


@pytest.mark.parametrize("name, codec, channels", [
    ("sample.wav", "pcm_s16le", 1),
    ("sample_stereo.wav", "pcm_s16le", 2),
    ("sample.mp3", "mp3", 1),
    ("sample.flac", "flac", 1),
    ("sample.m4a", "aac", 1),
    ("sample.ogg", "vorbis", 1),
    ("sample.opus", "opus", 1),
])
def test_audio_streams(fixture, name, codec, channels):
    info = _ffprobe(fixture(name))
    streams = [s for s in info["streams"] if s["codec_type"] == "audio"]
    assert len(streams) == 1 and streams[0]["codec_name"] == codec and streams[0]["channels"] == channels
    assert 1.8 < float(info["format"]["duration"]) < 2.3


# --------------------------------------------------------------------------- #
# Subtitles, archives, fonts
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["sample.srt", "sample.vtt", "sample.ass"])
def test_subtitles_load_with_pysubs2(fixture, name):
    import pysubs2

    subs = pysubs2.load(str(fixture(name)), encoding="utf-8")
    assert len(subs) == 3
    assert "şğüçöı" in subs[1].text
    assert subs[0].start == 500 and subs[0].end == 2000


def test_archives_list_members(fixture):
    import py7zr

    expected = {"sample.txt", "nested/sample.csv"}
    with zipfile.ZipFile(fixture("sample.zip")) as z:
        assert z.testzip() is None and set(z.namelist()) == expected
    with py7zr.SevenZipFile(str(fixture("sample.7z"))) as z:
        assert set(z.getnames()) == expected
    with tarfile.open(fixture("sample.tar.gz"), "r:gz") as t:
        assert set(t.getnames()) == expected


def test_fonts_load_with_fonttools(fixture):
    from fontTools.ttLib import TTFont

    ttf = TTFont(str(fixture("sample.ttf")))
    assert ttf["name"].getDebugName(1) == "OffConvTest"
    assert {"A", "B", "O", "space"} <= set(ttf.getGlyphOrder())
    woff2 = TTFont(str(fixture("sample.woff2")))
    assert woff2.flavor == "woff2" and "O" in woff2.getGlyphOrder()
