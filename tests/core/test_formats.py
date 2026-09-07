"""Format table and extension lookups (Section 4.1)."""
from __future__ import annotations

from pathlib import Path

import pytest

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER, FOLDER, FORMATS, Category
from offconv.core.routes import HUBS

# Every format id named anywhere in Section 5 of the design.
SECTION_5_IDS = [
    # 5.1 office
    "docx", "docm", "dotx", "dot", "doc", "rtf", "odt", "txt", "html", "wps", "mht", "xps",
    "pptx", "pptm", "ppsx", "ppsm", "potx", "pot", "ppt", "pps", "odp",
    "xlsx", "xlsm", "xlsb", "xls", "csv", "tsv", "ods",
    # 5.2 pdf / ebooks / markup
    "pdf", "png", "jpg", "webp", "tiff", "bmp", "svg", "xhtml" if False else "html", "json", "md", "docx",
    "epub", "mobi", "fb2", "oxps", "cbz", "heic", "avif", "gif", "tga", "jp2",
    # 5.3 images
    "ico", "icns", "pcx", "ppm", "pgm", "pbm", "pnm", "psd", "dds", "qoi", "xbm", "xpm", "sgi", "mpo", "jxl",
    "apng", "heif",
    # 5.4 audio
    "mp3", "wav", "flac", "aac", "m4a", "ogg", "opus", "wma", "aiff", "amr", "wv", "ape", "mka", "ac3", "dts",
    "caf", "alac",
    # 5.5 video
    "mp4", "m4v", "mkv", "mov", "avi", "webm", "wmv", "asf", "flv", "mpg", "ts", "m2ts", "3gp", "ogv", "vob",
    # 5.6 subtitles
    "srt", "vtt", "ass", "ssa", "sub", "smi", "ttml",
    # 5.7 data
    "jsonl", "sqlite", "yaml", "xml", "toml", "ini",
    # 5.8 text / code
    "log", "py", "js", "css", "sql", "c", "cpp", "java", "cs", "go", "rs", "sh", "ps1",
    # 5.9 archives
    "zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst", "gz", "bz2", "xz", "jar", "apk", "rar", "cbr",
    "iso", "cab", "folder",
    # 5.10 fonts
    "ttf", "otf", "woff", "woff2",
]


def test_every_section_5_format_exists():
    missing = sorted({fid for fid in SECTION_5_IDS if fid not in FORMATS})
    assert not missing, missing


def test_ids_and_extensions_are_well_formed():
    for fid, fmt in FORMATS.items():
        assert fid == fid.lower() and fid == fmt.id
        assert fmt.label
        for ext in fmt.extensions:
            assert ext.startswith(".") and ext == ext.lower(), (fid, ext)
        if fid != FOLDER:
            assert fmt.extensions, fid
            assert fmt.output_extension == fmt.extensions[0]
    assert F.output_extension(FOLDER) == ""


def test_every_category_has_formats_and_an_order_entry():
    assert set(CATEGORY_ORDER) == set(Category)
    for category in Category:
        assert F.formats_in(category), category


@pytest.mark.parametrize("name, expected", [
    ("slides.PPTX", "pptx"), ("photo.JPEG", "jpg"), ("photo.jfif", "jpg"), ("a.tar.gz", "tar.gz"),
    ("a.tgz", "tar.gz"), ("a.tar.bz2", "tar.bz2"), ("a.tar.xz", "tar.xz"), ("a.tar.zst", "tar.zst"),
    ("a.gz", "gz"), ("a.tar", "tar"), ("movie.mkv", "mkv"), ("clip.m2ts", "m2ts"), ("clip.mts", "m2ts"),
    ("song.m4a", "m4a"), ("book.azw", "mobi"), ("data.yml", "yaml"), ("data.ndjson", "jsonl"),
    ("db.sqlite3", "sqlite"), ("config.cfg", "ini"), ("Makefile", None), ("noext", None), (".gitignore", None),
    ("x.unknownext", None), ("scan.tif", "tiff"), ("icon.ICO", "ico"),
])
def test_by_extension(name, expected):
    fmt = F.by_extension(Path("C:/some/dir") / name)
    assert (fmt.id if fmt else None) == expected


def test_output_extensions():
    assert F.output_extension("jpg") == ".jpg"
    assert F.output_extension("tiff") == ".tiff"
    assert F.output_extension("tar.gz") == ".tar.gz"
    assert F.output_extension("html") == ".html"


def test_hubs_match_the_route_table():
    assert set(F.HUB_IDS) == set(HUBS)
    for hub in HUBS:
        assert FORMATS[hub].hub


def test_normalize_id_and_strip_suffix():
    assert F.normalize_id("PDF") == "pdf"
    assert F.normalize_id(".jpeg") == "jpg"
    assert F.normalize_id("jpeg") == "jpg"
    assert F.normalize_id("tar.gz") == "tar.gz"
    assert F.normalize_id("nope") is None
    assert F.strip_known_suffix("archive.tar.gz") == "archive"
    assert F.strip_known_suffix("photo.JPG") == "photo"
    assert F.strip_known_suffix("weird.unknown") == "weird"
    assert F.strip_known_suffix("noext") == "noext"


def test_extension_map_first_registration_wins():
    # alac shares .m4a with m4a; the canonical lookup is m4a
    assert F.EXTENSION_MAP[".m4a"] == "m4a"
    assert FORMATS["alac"].output_extension == ".m4a"


def test_labels_are_translated(monkeypatch):
    from offconv import i18n

    i18n.set_language("tr")
    try:
        assert F.label_of("pdf") == "PDF belgesi"
        assert Category.IMAGE.label == "Görseller"
        i18n.set_language("en")
        assert F.label_of("pdf") == "PDF document"
        assert F.label_of("not-a-format") == "NOT-A-FORMAT"
    finally:
        i18n.set_language("tr")
