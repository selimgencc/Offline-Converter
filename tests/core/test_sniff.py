"""Content detection over every generated fixture plus synthetic edge cases (Section 4.1)."""
from __future__ import annotations

import io
import shutil
import zipfile

import pytest

from offconv.core import sniff
from offconv.core.formats import FOLDER

EXPECTED = {
    "sample.txt": "txt", "sample_cp1254.txt": "txt", "sample.md": "md", "sample.html": "html", "sample.rtf": "rtf",
    "sample.csv": "csv", "sample.json": "json", "sample.yaml": "yaml", "sample.toml": "toml", "sample.xml": "xml",
    "sample.svg": "svg", "sample.docx": "docx", "sample.xlsx": "xlsx", "sample.pptx": "pptx", "sample.epub": "epub",
    "sample.pdf": "pdf", "sample_encrypted.pdf": "pdf", "sample_scanned.pdf": "pdf",
    "sample.png": "png", "sample.jpg": "jpg", "sample_large.jpg": "jpg", "sample.webp": "webp", "sample.bmp": "bmp",
    "sample.gif": "gif", "sample_video.gif": "gif", "sample.tiff": "tiff", "sample.ico": "ico", "sample.heic": "heic",
    "sample.avif": "avif", "sample.tga": "tga",
    "sample.wav": "wav", "sample_stereo.wav": "wav", "sample.mp3": "mp3", "sample.flac": "flac", "sample.m4a": "m4a",
    "sample.ogg": "ogg", "sample.opus": "opus",
    "sample.mp4": "mp4", "sample_silent.mp4": "mp4", "sample.avi": "avi", "sample.mkv": "mkv", "sample.mov": "mov",
    "sample.webm": "webm",
    "sample.srt": "srt", "sample.vtt": "vtt", "sample.ass": "ass",
    "sample.zip": "zip", "sample.7z": "7z", "sample.tar.gz": "tar.gz",
    "sample.ttf": "ttf", "sample.woff2": "woff2",
}
# formats without magic bytes are only known by extension
EXTENSION_ONLY = {"tga", "txt", "md", "csv", "yaml", "toml"}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_detect_every_fixture(fixture, name):
    det = sniff.detect(fixture(name))
    assert det.format_id == EXPECTED[name], det
    assert det.mismatch is False
    if EXPECTED[name] not in EXTENSION_ONLY:
        assert det.confidence == 1.0, det
    else:
        assert det.confidence >= 0.6


def test_png_renamed_to_jpg_is_flagged(fixture, tmp_path):
    fake = tmp_path / "photo.jpg"
    shutil.copyfile(fixture("sample.png"), fake)
    det = sniff.detect(fake)
    assert det.format_id == "png" and det.extension_format == "jpg"
    assert det.mismatch is True and det.confidence == 1.0


def test_pdf_renamed_to_txt_is_flagged(fixture, tmp_path):
    fake = tmp_path / "doc.txt"
    shutil.copyfile(fixture("sample.pdf"), fake)
    det = sniff.detect(fake)
    assert det.format_id == "pdf" and det.mismatch


@pytest.mark.parametrize("ext, expected, mismatch", [
    (".doc", "doc", False), (".xls", "xls", False), (".ppt", "ppt", False), (".dot", "dot", False),
    (".bin", "doc", False),   # unknown extension: OLE defaults to doc, nothing to contradict
    ("", "doc", False),       # no extension at all: same
    (".jpg", "doc", True),    # a known, incompatible extension is flagged
])
def test_ole_resolves_by_extension(tmp_path, ext, expected, mismatch):
    path = tmp_path / f"legacy{ext}"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    det = sniff.detect(path)
    assert det.format_id == expected
    assert det.confidence == 1.0
    assert det.mismatch is mismatch
    assert det.extension_format == (None if ext in ("", ".bin") else ext.lstrip("."))


def _zip_with(path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


@pytest.mark.parametrize("filename, entries, expected", [
    ("a.zip", {"word/document.xml": b"<w/>", "[Content_Types].xml": b"<t/>"}, "docx"),
    ("a.docm", {"word/document.xml": b"<w/>"}, "docm"),
    ("a.zip", {"ppt/presentation.xml": b"<p/>"}, "pptx"),
    ("a.ppsx", {"ppt/presentation.xml": b"<p/>"}, "ppsx"),
    ("a.zip", {"xl/workbook.xml": b"<x/>"}, "xlsx"),
    ("a.zip", {"xl/workbook.bin": b"\x00"}, "xlsb"),
    ("a.zip", {"mimetype": b"application/epub+zip", "META-INF/container.xml": b"<c/>"}, "epub"),
    ("a.zip", {"mimetype": b"application/vnd.oasis.opendocument.text"}, "odt"),
    ("a.zip", {"mimetype": b"application/vnd.oasis.opendocument.spreadsheet"}, "ods"),
    ("a.zip", {"mimetype": b"application/vnd.oasis.opendocument.presentation"}, "odp"),
    ("a.zip", {"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0"}, "jar"),
    ("a.zip", {"AndroidManifest.xml": b"\x00", "META-INF/MANIFEST.MF": b"x"}, "apk"),
    ("comic.cbz", {"001.jpg": b"\xff\xd8\xff"}, "cbz"),
    ("plain.zip", {"readme.txt": b"hello"}, "zip"),
    ("noext", {"readme.txt": b"hello"}, "zip"),
])
def test_zip_container_disambiguation(tmp_path, filename, entries, expected):
    path = tmp_path / filename
    _zip_with(path, entries)
    det = sniff.detect(path)
    assert det.format_id == expected, det
    assert det.confidence == 1.0


def test_docx_renamed_zip_is_a_mismatch(tmp_path):
    path = tmp_path / "renamed.zip"
    _zip_with(path, {"word/document.xml": b"<w/>"})
    det = sniff.detect(path)
    assert det.format_id == "docx" and det.extension_format == "zip" and det.mismatch


def _ftyp(major: bytes, *compat: bytes) -> bytes:
    body = b"ftyp" + major + b"\x00\x00\x00\x00" + b"".join(compat)
    box = (len(body) + 4).to_bytes(4, "big") + body
    return box + b"\x00" * 64


@pytest.mark.parametrize("major, compat, ext, expected", [
    (b"heic", (b"mif1",), ".heic", "heic"),
    (b"mif1", (b"heic",), ".heif", "heif"),
    (b"avif", (b"mif1", b"miaf"), ".avif", "avif"),
    (b"M4A ", (b"isom",), ".m4a", "m4a"),
    (b"qt  ", (), ".mov", "mov"),
    (b"isom", (b"mp42",), ".mp4", "mp4"),
    (b"isom", (b"mp42",), ".bin", "mp4"),
    (b"mp42", (), ".m4v", "m4v"),
    (b"3gp6", (), ".3gp", "3gp"),
])
def test_ftyp_brands(tmp_path, major, compat, ext, expected):
    path = tmp_path / f"clip{ext}"
    path.write_bytes(_ftyp(major, *compat))
    det = sniff.detect(path)
    assert det.format_id == expected, det
    assert det.confidence == 1.0


def test_ebml_riff_ogg_asf(tmp_path):
    ebml = b"\x1a\x45\xdf\xa3" + b"\x9f\x42\x86\x81\x01"
    (tmp_path / "a.mkv").write_bytes(ebml + b"\x42\x82\x88matroska" + b"\x00" * 100)
    (tmp_path / "a.webm").write_bytes(ebml + b"\x42\x82\x84webm" + b"\x00" * 100)
    (tmp_path / "b.bin").write_bytes(ebml + b"\x42\x82\x84webm" + b"\x00" * 100)
    (tmp_path / "a.mka").write_bytes(ebml + b"\x42\x82\x88matroska" + b"\x00" * 100)
    assert sniff.detect(tmp_path / "a.mkv").format_id == "mkv"
    assert sniff.detect(tmp_path / "a.webm").format_id == "webm"
    assert sniff.detect(tmp_path / "b.bin").format_id == "webm"
    assert sniff.detect(tmp_path / "a.mka").format_id == "mka"

    (tmp_path / "r.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 64)
    (tmp_path / "r.avi").write_bytes(b"RIFF\x00\x00\x00\x00AVI LIST" + b"\x00" * 64)
    (tmp_path / "r.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 64)
    assert sniff.detect(tmp_path / "r.wav").format_id == "wav"
    assert sniff.detect(tmp_path / "r.avi").format_id == "avi"
    assert sniff.detect(tmp_path / "r.webp").format_id == "webp"

    (tmp_path / "o.ogg").write_bytes(b"OggS" + b"\x00" * 60 + b"\x01vorbis" + b"\x00" * 100)
    (tmp_path / "o.opus").write_bytes(b"OggS" + b"\x00" * 24 + b"OpusHead" + b"\x00" * 100)
    (tmp_path / "o.ogv").write_bytes(b"OggS" + b"\x00" * 24 + b"\x80theora" + b"\x00" * 100)
    assert sniff.detect(tmp_path / "o.ogg").format_id == "ogg"
    assert sniff.detect(tmp_path / "o.opus").format_id == "opus"
    assert sniff.detect(tmp_path / "o.ogv").format_id == "ogv"

    asf = b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c" + b"\x00" * 64
    (tmp_path / "w.wma").write_bytes(asf)
    (tmp_path / "w.wmv").write_bytes(asf)
    (tmp_path / "w.bin").write_bytes(asf)
    assert sniff.detect(tmp_path / "w.wma").format_id == "wma"
    assert sniff.detect(tmp_path / "w.wmv").format_id == "wmv"
    assert sniff.detect(tmp_path / "w.bin").format_id == "asf"


def test_rar_and_cbr_share_a_signature(tmp_path):
    sig = b"Rar!\x1a\x07\x01\x00" + b"\x00" * 64
    (tmp_path / "a.rar").write_bytes(sig)
    (tmp_path / "a.cbr").write_bytes(sig)
    (tmp_path / "a.bin").write_bytes(sig)
    assert sniff.detect(tmp_path / "a.rar").format_id == "rar"
    assert sniff.detect(tmp_path / "a.cbr").format_id == "cbr"
    assert sniff.detect(tmp_path / "a.bin").format_id == "rar"


def test_gzip_tar_is_recognised_without_the_right_extension(fixture, tmp_path):
    renamed = tmp_path / "archive.gz"
    shutil.copyfile(fixture("sample.tar.gz"), renamed)
    det = sniff.detect(renamed)
    assert det.format_id == "tar.gz"
    assert det.extension_format == "gz" and det.mismatch is False  # tar.gz refines gz


def test_text_markers(tmp_path):
    (tmp_path / "notes.jpg").write_text("just some notes\n", encoding="utf-8")
    det = sniff.detect(tmp_path / "notes.jpg")
    assert det.format_id == "txt" and det.mismatch and det.extension_format == "jpg"

    (tmp_path / "noext").write_text("plain words", encoding="utf-8")
    assert sniff.detect(tmp_path / "noext").format_id == "txt"

    (tmp_path / "subs.txt").write_text("WEBVTT\n\n00:00.000 --> 00:01.000\nhi\n", encoding="utf-8")
    det = sniff.detect(tmp_path / "subs.txt")
    assert det.format_id == "vtt" and det.mismatch

    (tmp_path / "page.xml").write_text('<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>',
                                       encoding="utf-8")
    det = sniff.detect(tmp_path / "page.xml")
    assert det.format_id == "svg" and not det.mismatch

    (tmp_path / "data.json").write_text('{"a": 1}', encoding="utf-8")
    assert sniff.detect(tmp_path / "data.json").format_id == "json"
    (tmp_path / "lines.jsonl").write_text('{"a": 1}\n{"a": 2}\n', encoding="utf-8")
    assert sniff.detect(tmp_path / "lines.jsonl").format_id == "jsonl"
    (tmp_path / "table.csv").write_text("[a],b\n1,2\n", encoding="utf-8")
    assert sniff.detect(tmp_path / "table.csv").format_id == "csv"

    (tmp_path / "bom.txt").write_bytes("﻿Merhaba".encode())
    assert sniff.detect(tmp_path / "bom.txt").format_id == "txt"
    (tmp_path / "utf16.txt").write_bytes("Merhaba dünya".encode("utf-16"))
    assert sniff.detect(tmp_path / "utf16.txt").format_id == "txt"

    (tmp_path / "script.sub").write_text("{1}{25}Hello\n", encoding="utf-8")
    assert sniff.detect(tmp_path / "script.sub").format_id == "sub"


def test_binary_content_is_never_text(tmp_path):
    """Decodable is not the same as textual: unknown binary stays unknown (4.1)."""
    (tmp_path / "high.bin").write_bytes(bytes(range(200, 256)) * 8)   # maps onto cp1254, still binary
    det = sniff.detect(tmp_path / "high.bin")
    assert det.format_id is None and det.confidence == 0.0 and not det.mismatch
    (tmp_path / "control.bin").write_bytes(bytes([7, 1, 2, 3, 4, 5, 6, 27]) * 64)   # ASCII range, all control
    assert sniff.detect(tmp_path / "control.bin").format_id is None
    # ... while real Turkish text in a legacy code page (not valid UTF-8) is still text
    (tmp_path / "tr.txt").write_bytes("Günaydın dünya, ışık ve şeker.\n".encode("cp1254") * 20)
    assert sniff.detect(tmp_path / "tr.txt").format_id == "txt"
    (tmp_path / "tr.bin").write_bytes("Günaydın dünya, ışık ve şeker.\n".encode("cp1254") * 20)
    assert sniff.detect(tmp_path / "tr.bin").format_id == "txt"


def test_empty_unknown_and_directories(tmp_path):
    (tmp_path / "empty.pdf").write_bytes(b"")
    det = sniff.detect(tmp_path / "empty.pdf")
    assert det.format_id == "pdf" and det.confidence == 0.6
    (tmp_path / "empty").write_bytes(b"")
    assert sniff.detect(tmp_path / "empty").confidence == 0.0
    (tmp_path / "random.tga").write_bytes(bytes(range(256)) * 4)
    det = sniff.detect(tmp_path / "random.tga")
    assert det.format_id == "tga" and det.confidence == 0.6
    (tmp_path / "random.bin").write_bytes(bytes(range(200, 256)) * 8)
    det = sniff.detect(tmp_path / "random.bin")
    assert det.format_id is None and det.confidence == 0.0
    assert sniff.detect(tmp_path).format_id == FOLDER


def test_detect_bytes_without_a_path():
    det = sniff.detect_bytes(b"%PDF-1.7\n", "pdf")
    assert det.format_id == "pdf" and det.confidence == 1.0
    det = sniff.detect_bytes(b"PK\x03\x04" + b"\x00" * 30, "docx")
    assert det.format_id == "docx"  # extension refines an unreadable zip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.txt", "x")
    det = sniff.detect_bytes(buf.getvalue()[:64], None)
    assert det.format_id == "zip"
