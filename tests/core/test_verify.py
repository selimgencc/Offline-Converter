"""Output verification tests (DESIGN 4.7 / 9.2) against the generated fixtures."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from offconv.core import verify
from offconv.core.formats import FOLDER
from offconv.core.verify import verify_output
from offconv.i18n import t

# (fixture file, format id) - one per format family we can generate offline
CASES: list[tuple[str, str]] = [
    ("sample.pdf", "pdf"),
    ("sample_scanned.pdf", "pdf"),
    ("sample.png", "png"),
    ("sample.jpg", "jpg"),
    ("sample_large.jpg", "jpg"),
    ("sample.webp", "webp"),
    ("sample.bmp", "bmp"),
    ("sample.gif", "gif"),
    ("sample.tiff", "tiff"),
    ("sample.ico", "ico"),
    ("sample.tga", "tga"),
    ("sample.heic", "heic"),
    ("sample.avif", "avif"),
    ("sample.svg", "svg"),
    ("sample.zip", "zip"),
    ("sample.7z", "7z"),
    ("sample.tar.gz", "tar.gz"),
    ("sample.json", "json"),
    ("sample.yaml", "yaml"),
    ("sample.csv", "csv"),
    ("sample.xml", "xml"),
    ("sample.toml", "toml"),
    ("sample.txt", "txt"),
    ("sample.md", "md"),
    ("sample.html", "html"),
    ("sample.rtf", "rtf"),
    ("sample.srt", "srt"),
    ("sample.vtt", "vtt"),
    ("sample.ass", "ass"),
    ("sample.docx", "docx"),
    ("sample.xlsx", "xlsx"),
    ("sample.pptx", "pptx"),
    ("sample.epub", "epub"),
    ("sample.ttf", "ttf"),
    ("sample.woff2", "woff2"),
]

MEDIA_CASES: list[tuple[str, str]] = [
    ("sample.wav", "wav"),
    ("sample.mp3", "mp3"),
    ("sample.flac", "flac"),
    ("sample.m4a", "m4a"),
    ("sample.ogg", "ogg"),
    ("sample.opus", "opus"),
    ("sample.mp4", "mp4"),
    ("sample.mkv", "mkv"),
    ("sample.webm", "webm"),
    ("sample.mov", "mov"),
    ("sample.avi", "avi"),
]


@pytest.mark.parametrize(("name", "format_id"), CASES, ids=[f"{n}->{f}" for n, f in CASES])
def test_generated_fixtures_verify_clean(fixture, name: str, format_id: str) -> None:
    assert verify_output(fixture(name), format_id) == []


@pytest.mark.parametrize(("name", "format_id"), MEDIA_CASES, ids=[f"{n}->{f}" for n, f in MEDIA_CASES])
def test_media_fixtures_verify_clean(fixture, name: str, format_id: str) -> None:
    assert verify_output(fixture(name), format_id) == []


# --------------------------------------------------------------------------- #
# Existence and size
# --------------------------------------------------------------------------- #

def test_a_missing_file_is_reported(tmp_path) -> None:
    assert verify_output(tmp_path / "nope.png", "png") == [t("verify.missing")]


def test_an_empty_file_is_reported(tmp_path) -> None:
    empty = tmp_path / "empty.png"
    empty.touch()
    assert verify_output(empty, "png") == [t("verify.empty")]


def test_a_directory_is_not_a_file_output(tmp_path) -> None:
    assert verify_output(tmp_path, "png") == [t("verify.missing")]


def test_folder_outputs_must_be_directories(tmp_path) -> None:
    folder = tmp_path / "extracted"
    folder.mkdir()
    assert verify_output(folder, FOLDER) == []
    assert verify_output(tmp_path / "missing", FOLDER) == [t("verify.missing")]


def test_an_unknown_format_id_is_accepted_as_is(tmp_path) -> None:
    path = tmp_path / "thing.bin"
    path.write_bytes(b"\x00\x01\x02")
    assert verify_output(path, "not-a-format") == []


# --------------------------------------------------------------------------- #
# Container mismatch
# --------------------------------------------------------------------------- #

def test_a_png_is_not_accepted_as_a_jpg(fixture) -> None:
    problems = verify_output(fixture("sample.png"), "jpg")
    assert problems == [t("verify.format_mismatch", expected="JPG", found="PNG")]


def test_a_plain_zip_is_not_accepted_as_a_docx(fixture) -> None:
    assert verify_output(fixture("sample.zip"), "docx") == [
        t("verify.format_mismatch", expected="DOCX", found="ZIP")]


def test_format_variants_are_the_same_family(fixture, tmp_path) -> None:
    """``jpg``/``jpeg`` and friends must not trip the magic check."""
    from offconv.core import formats as F

    for detected, expected in F.VARIANTS.items():
        assert verify._same_family(detected, expected)
        assert verify._same_family(expected, detected)
    copy = tmp_path / "photo.jpeg"
    copy.write_bytes(fixture("sample.jpg").read_bytes())
    assert verify_output(copy, "jpeg") == []


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #

def test_a_truncated_pdf_fails_verification(fixture, tmp_path) -> None:
    data = fixture("sample.pdf").read_bytes()
    broken = tmp_path / "truncated.pdf"
    broken.write_bytes(data[: len(data) // 2])
    problems = verify_output(broken, "pdf")
    assert problems, "a truncated PDF must not verify"
    assert "damaged" in problems[0]


def test_a_pdf_page_count_can_be_asserted(fixture) -> None:
    import pymupdf

    path = fixture("sample.pdf")
    with pymupdf.open(str(path)) as doc:
        pages = doc.page_count
    assert verify_output(path, "pdf", {"pages": pages}) == []
    assert verify_output(path, "pdf", {"pages": pages + 4}) == [
        t("verify.pdf_page_count", expected=pages + 4, found=pages)]


def test_a_pdf_that_is_not_a_pdf_fails(tmp_path) -> None:
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"%PDF-1.7\nnot really a pdf at all\n")
    assert verify_output(fake, "pdf") != []


def test_an_encrypted_pdf_is_accepted_without_a_password(fixture) -> None:
    assert verify_output(fixture("sample_encrypted.pdf"), "pdf") == []


def test_a_wrong_password_is_reported(fixture) -> None:
    assert verify_output(fixture("sample_encrypted.pdf"), "pdf", {"password": "wrong"}) == [
        t("verify.pdf_password")]


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #

def test_image_size_can_be_asserted(fixture) -> None:
    from PIL import Image

    path = fixture("sample.png")
    with Image.open(path) as im:
        size = im.size
    assert verify_output(path, "png", {"size": size}) == []
    assert verify_output(path, "png", {"size": (size[0] + 7, size[1])}) == [
        t("verify.image_size", expected=f"{size[0] + 7}x{size[1]}", found=f"{size[0]}x{size[1]}")]


def test_a_corrupt_image_is_reported(fixture, tmp_path) -> None:
    data = fixture("sample.png").read_bytes()
    broken = tmp_path / "broken.png"
    broken.write_bytes(data[:60] + b"\x00" * 40)
    assert verify_output(broken, "png") != []


def test_an_svg_without_svg_content_is_reported(tmp_path) -> None:
    path = tmp_path / "not.svg"
    path.write_text("<html><body>hello</body></html>", encoding="utf-8")
    assert verify_output(path, "svg") == [t("verify.text_marker", marker="<svg")]


# --------------------------------------------------------------------------- #
# Archives and ebooks
# --------------------------------------------------------------------------- #

def test_a_truncated_zip_is_reported(fixture, tmp_path) -> None:
    broken = tmp_path / "broken.zip"
    broken.write_bytes(fixture("sample.zip").read_bytes()[:80])
    problems = verify_output(broken, "zip")
    assert problems and "BadZipFile" in problems[0]


def _password_7z(path: Path, password: str = "gizli") -> Path:
    """A header-encrypted (AES-256) 7z archive - what the "password" option produces."""
    py7zr = pytest.importorskip("py7zr")
    filters = [{"id": py7zr.FILTER_LZMA2, "preset": 6}, {"id": py7zr.FILTER_CRYPTO_AES256_SHA256}]
    with py7zr.SevenZipFile(str(path), "w", filters=filters, password=password,
                            header_encryption=True) as archive:
        archive.writestr("merhaba dünya\n", "not.txt")
    return path


def test_a_password_protected_7z_is_a_valid_archive(tmp_path) -> None:
    """Listing it needs the password; that must not fail a job the app itself just finished."""
    py7zr = pytest.importorskip("py7zr")
    path = _password_7z(tmp_path / "gizli.7z")
    with pytest.raises(py7zr.exceptions.PasswordRequired), py7zr.SevenZipFile(str(path), "r") as archive:
        archive.getnames()
    assert verify_output(path, "7z") == []


def test_a_password_protected_7z_is_listed_when_the_password_is_known(tmp_path) -> None:
    path = _password_7z(tmp_path / "gizli.7z", "gizli")
    assert verify_output(path, "7z", {"password": "gizli"}) == []
    assert verify_output(path, "7z", {"password": "yanlış"}) == []      # still a valid archive


def test_an_encrypted_archive_without_the_7z_signature_is_reported(tmp_path) -> None:
    """The fallback still checks what it can: the container header."""
    path = tmp_path / "fake.7z"
    path.write_bytes(b"NOT-A-7Z" + bytes(64))

    def angry(*args, **kwargs):
        raise RuntimeError("password required for the header")

    import py7zr

    original = py7zr.SevenZipFile
    py7zr.SevenZipFile = angry
    try:
        problems = verify_output(path, "7z")
    finally:
        py7zr.SevenZipFile = original
    assert problems and "signature" in problems[0]


def test_a_broken_7z_is_still_reported(tmp_path, fixture) -> None:
    """Only "needs a password" is forgiven - a truncated archive is not."""
    broken = tmp_path / "broken.7z"
    broken.write_bytes(fixture("sample.7z").read_bytes()[:64])
    assert verify_output(broken, "7z")


def test_an_empty_epub_is_reported(tmp_path) -> None:
    path = tmp_path / "empty.epub"
    with zipfile.ZipFile(path, "w"):
        pass
    assert verify_output(path, "epub") == [t("verify.archive_empty")]


def test_a_cbz_is_a_zip(tmp_path) -> None:
    path = tmp_path / "book.cbz"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("001.png", b"\x89PNG\r\n\x1a\n")
    assert verify_output(path, "cbz") == []


# --------------------------------------------------------------------------- #
# Text, data and subtitles
# --------------------------------------------------------------------------- #

def test_undecodable_text_is_reported(tmp_path) -> None:
    path = tmp_path / "broken.txt"
    path.write_bytes(b"\x80\x81\x82\x83 not text")
    assert verify_output(path, "txt") == [t("verify.text_undecodable")]


def test_a_declared_encoding_is_honoured(fixture) -> None:
    """A non-UTF-8 output only verifies when the converter reports the encoding it wrote."""
    path = fixture("sample_cp1254.txt")
    assert verify_output(path, "txt", {"encoding": "cp1254"}) == []
    assert verify_output(path, "txt") == [t("verify.text_undecodable")]


def test_a_declared_output_encoding_is_honoured(tmp_path) -> None:
    """Converters that write a file declare ``output_encoding``; verification must accept it."""
    path = tmp_path / "sheet.csv"
    path.write_bytes("ad,puan\nAyşe,91\nÇağla,88\n".encode("cp1254"))
    assert verify_output(path, "csv", {"output_encoding": "cp1254"}) == []
    assert verify_output(path, "csv", {"encoding": "cp1254"}) == []
    assert verify_output(path, "csv", {"encoding": "auto"}) == [t("verify.text_undecodable")]
    # the media group calls the same option "encoding_out" (extracted subtitles)
    vtt = tmp_path / "altyazi.vtt"
    vtt.write_bytes("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nGüzel bir gün\n".encode("cp1254"))
    assert verify_output(vtt, "vtt", {"encoding_out": "cp1254", "encoding": "auto"}) == []
    assert verify.ENCODING_KEYS == ("output_encoding", "encoding_out", "encoding")


def test_broken_json_is_reported(tmp_path) -> None:
    path = tmp_path / "broken.json"
    path.write_text('{"a": 1,,}', encoding="utf-8")
    problems = verify_output(path, "json")
    assert problems and "JSONDecodeError" in problems[0]


def test_broken_yaml_is_reported(tmp_path) -> None:
    path = tmp_path / "broken.yaml"
    path.write_text("a: [1, 2\nb: :\n", encoding="utf-8")
    assert verify_output(path, "yaml") != []


def test_broken_xml_is_reported(tmp_path) -> None:
    path = tmp_path / "broken.xml"
    path.write_text("<root><child></root>", encoding="utf-8")
    assert verify_output(path, "xml") != []


def test_broken_toml_is_reported(tmp_path) -> None:
    path = tmp_path / "broken.toml"
    path.write_text("a = = 1\n", encoding="utf-8")
    assert verify_output(path, "toml") != []


def test_jsonl_only_needs_its_first_line(tmp_path) -> None:
    path = tmp_path / "rows.jsonl"
    path.write_text('{"a": 1}\n{"b": 2}\n', encoding="utf-8")
    assert verify_output(path, "jsonl") == []


def test_an_ini_file_round_trips(tmp_path) -> None:
    path = tmp_path / "settings.ini"
    path.write_text("[bölüm]\nanahtar = değer\n", encoding="utf-8")
    assert verify_output(path, "ini") == []


def test_a_sqlite_output_is_opened_read_only(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "data.sqlite"
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE t (a TEXT)")
    con.commit()
    con.close()
    assert verify_output(path, "sqlite") == []


def test_a_vtt_without_its_header_is_reported(tmp_path) -> None:
    path = tmp_path / "subs.vtt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nmerhaba\n", encoding="utf-8")
    assert verify_output(path, "vtt") == [t("verify.text_marker", marker="WEBVTT")]


def test_an_html_output_needs_markup(tmp_path) -> None:
    path = tmp_path / "page.html"
    path.write_text("just some text, no tags at all", encoding="utf-8")
    assert verify_output(path, "html") == [t("verify.text_marker", marker="<html")]


def test_a_json_output_survives_a_bom(tmp_path) -> None:
    path = tmp_path / "bom.json"
    path.write_text(json.dumps({"tr": "şğüöçİ"}), encoding="utf-8-sig")
    assert verify_output(path, "json") == []


# --------------------------------------------------------------------------- #
# Media
# --------------------------------------------------------------------------- #

def test_a_bogus_media_file_is_reported(tmp_path) -> None:
    if not verify._ffprobe_path():
        pytest.skip("ffprobe not available; media verification is skipped by design")
    path = tmp_path / "bogus.mp4"
    path.write_bytes(b"\x00\x11\x22\x33" * 512)
    problems = verify_output(path, "mp4")
    assert problems, "ffprobe should refuse a file that is not a media container"


def test_media_verification_is_skipped_without_ffprobe(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(verify, "_ffprobe_path", lambda: None)
    path = tmp_path / "bogus.mp4"
    path.write_bytes(b"\x00\x11\x22\x33" * 512)
    assert verify_output(path, "mp4") == []


# --------------------------------------------------------------------------- #
# Fonts
# --------------------------------------------------------------------------- #

def test_a_broken_font_is_reported(fixture, tmp_path) -> None:
    data = fixture("sample.ttf").read_bytes()
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(data[:100])
    assert verify_output(broken, "ttf") != []


def test_a_verifier_crash_never_escapes(monkeypatch, fixture) -> None:
    def boom(path: Path, fmt, expect):
        raise RuntimeError("verifier exploded")

    monkeypatch.setitem(verify._CHECKERS, verify.Category.IMAGE, boom)
    problems = verify_output(fixture("sample.png"), "png")
    assert problems == [t("verify.unreadable", detail="RuntimeError: verifier exploded")]
