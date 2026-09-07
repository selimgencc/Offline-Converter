"""Format vocabulary: :class:`Category`, :class:`Format` and the ``FORMATS`` table (Section 4.1).

Format ids are the shared vocabulary of capabilities, presets, the CLI
``--to`` flag, settings and history.  Multi-extension ids (``tar.gz`` ...)
are matched longest-suffix-first by :func:`by_extension`.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from offconv.i18n import has_key, t


class Category(str, Enum):
    """Coarse file family used for grouping, default targets and icons."""

    DOCUMENT = "document"
    PRESENTATION = "presentation"
    SPREADSHEET = "spreadsheet"
    PDF = "pdf"
    EBOOK = "ebook"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    SUBTITLE = "subtitle"
    DATA = "data"
    ARCHIVE = "archive"
    FONT = "font"

    @property
    def label_key(self) -> str:
        return f"cat.{self.value}"

    @property
    def label(self) -> str:
        return t(self.label_key)


# Display order of groups in the queue (Section 6.2).
CATEGORY_ORDER: tuple[Category, ...] = (
    Category.PRESENTATION, Category.DOCUMENT, Category.SPREADSHEET, Category.PDF, Category.EBOOK,
    Category.IMAGE, Category.AUDIO, Category.VIDEO, Category.SUBTITLE, Category.DATA, Category.ARCHIVE,
    Category.FONT,
)


@dataclass(frozen=True)
class Format:
    """One file format; ``id`` is the canonical lowercase identifier."""

    id: str
    category: Category
    extensions: tuple[str, ...]      # first entry is the output extension
    label: str                       # English label; use :func:`label_of` for the translated one
    magic: tuple[bytes, ...] = ()    # leading byte prefixes
    zip_marker: str | None = None    # entry proving a zip container ("mimetype" = check ZIP_MIMETYPES)
    ole: bool = False                # OLE2 container - decided by extension
    text: bool = False               # text format - sniffed by decoding
    hub: bool = False                # may be a chain intermediate (Section 4.5)

    @property
    def output_extension(self) -> str:
        return self.extensions[0] if self.extensions else ""


# Pseudo-format produced by archive extraction (a directory).
FOLDER = "folder"

# Content of the ``mimetype`` zip entry -> format id.
ZIP_MIMETYPES: dict[str, str] = {
    "application/epub+zip": "epub",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
}

# Extension-only refinements of a sniffed container: (extension format -> detected format) pairs that are
# NOT reported as a mismatch (the extension wins, with full confidence).
VARIANTS: dict[str, str] = {
    "docm": "docx", "dotx": "docx",
    "pptm": "pptx", "ppsx": "pptx", "ppsm": "pptx", "potx": "pptx",
    "xlsm": "xlsx",
    "dot": "doc", "pot": "ppt", "pps": "ppt", "wps": "doc",
    "heif": "heic", "apng": "png", "mpo": "jpg", "oxps": "xps",
    "m4v": "mp4", "3gp": "mp4", "mka": "mkv", "vob": "mpg", "m2ts": "ts",
    "alac": "m4a", "aac": "m4a",
    "tar.gz": "gz", "tar.bz2": "bz2", "tar.xz": "xz", "tar.zst": "zst",
    "cbz": "zip", "jar": "zip", "apk": "zip", "cbr": "rar",
    "log": "txt", "tsv": "csv", "jsonl": "json", "ssa": "ass",
}


def _f(fid: str, category: Category, extensions: tuple[str, ...] | str, label: str, *,
       magic: tuple[bytes, ...] = (), zip_marker: str | None = None, ole: bool = False, text: bool = False,
       hub: bool = False) -> Format:
    exts = (extensions,) if isinstance(extensions, str) else extensions
    return Format(fid, category, exts, label, magic, zip_marker, ole, text, hub)


_PNM = lambda prefix: tuple(prefix + sep for sep in (b"\n", b" ", b"\r", b"\t"))  # noqa: E731

D, P, S, PDF, E, IMG, A, V, SUB, DATA, AR, F = (
    Category.DOCUMENT, Category.PRESENTATION, Category.SPREADSHEET, Category.PDF, Category.EBOOK,
    Category.IMAGE, Category.AUDIO, Category.VIDEO, Category.SUBTITLE, Category.DATA, Category.ARCHIVE,
    Category.FONT,
)

_TABLE: tuple[Format, ...] = (
    # ---- documents -------------------------------------------------------
    _f("docx", D, ".docx", "Word document", zip_marker="word/document.xml"),
    _f("docm", D, ".docm", "Word macro-enabled document", zip_marker="word/document.xml"),
    _f("dotx", D, ".dotx", "Word template", zip_marker="word/document.xml"),
    _f("doc", D, ".doc", "Word 97-2003 document", ole=True),
    _f("dot", D, ".dot", "Word 97-2003 template", ole=True),
    _f("rtf", D, ".rtf", "Rich Text document", magic=(b"{\\rtf",), text=True),
    _f("odt", D, ".odt", "OpenDocument text", zip_marker="mimetype"),
    _f("txt", D, (".txt", ".text"), "Plain text", text=True),
    _f("log", D, ".log", "Log file", text=True),
    _f("md", D, (".md", ".markdown", ".mdown"), "Markdown", text=True),
    _f("html", D, (".html", ".htm", ".xhtml"), "HTML page", text=True, hub=True),
    _f("mht", D, (".mht", ".mhtml"), "Web archive (MHTML)", text=True),
    _f("wps", D, ".wps", "Works document", ole=True),
    # source code (Pygments highlighting -> html / pdf)
    _f("py", D, (".py", ".pyw"), "Python source", text=True),
    _f("js", D, (".js", ".mjs"), "JavaScript source", text=True),
    _f("css", D, ".css", "CSS stylesheet", text=True),
    _f("sql", D, ".sql", "SQL script", text=True),
    _f("c", D, (".c", ".h"), "C source", text=True),
    _f("cpp", D, (".cpp", ".cc", ".cxx", ".hpp"), "C++ source", text=True),
    _f("java", D, ".java", "Java source", text=True),
    _f("cs", D, ".cs", "C# source", text=True),
    _f("go", D, ".go", "Go source", text=True),
    _f("rs", D, ".rs", "Rust source", text=True),
    _f("sh", D, (".sh", ".bash"), "Shell script", text=True),
    _f("ps1", D, (".ps1", ".psm1"), "PowerShell script", text=True),
    # ---- presentations ---------------------------------------------------
    _f("pptx", P, ".pptx", "PowerPoint presentation", zip_marker="ppt/presentation.xml"),
    _f("pptm", P, ".pptm", "PowerPoint macro-enabled presentation", zip_marker="ppt/presentation.xml"),
    _f("ppsx", P, ".ppsx", "PowerPoint show", zip_marker="ppt/presentation.xml"),
    _f("ppsm", P, ".ppsm", "PowerPoint macro-enabled show", zip_marker="ppt/presentation.xml"),
    _f("potx", P, ".potx", "PowerPoint template", zip_marker="ppt/presentation.xml"),
    _f("ppt", P, ".ppt", "PowerPoint 97-2003 presentation", ole=True),
    _f("pps", P, ".pps", "PowerPoint 97-2003 show", ole=True),
    _f("pot", P, ".pot", "PowerPoint 97-2003 template", ole=True),
    _f("odp", P, ".odp", "OpenDocument presentation", zip_marker="mimetype"),
    # ---- spreadsheets ----------------------------------------------------
    _f("xlsx", S, ".xlsx", "Excel workbook", zip_marker="xl/workbook.xml"),
    _f("xlsm", S, ".xlsm", "Excel macro-enabled workbook", zip_marker="xl/workbook.xml"),
    _f("xlsb", S, ".xlsb", "Excel binary workbook", zip_marker="xl/workbook.bin"),
    _f("xls", S, ".xls", "Excel 97-2003 workbook", ole=True),
    _f("ods", S, ".ods", "OpenDocument spreadsheet", zip_marker="mimetype"),
    # ---- pdf ---------------------------------------------------------------
    _f("pdf", PDF, ".pdf", "PDF document", magic=(b"%PDF",), hub=True),
    # ---- ebooks / fixed layouts -------------------------------------------
    _f("epub", E, ".epub", "EPUB e-book", zip_marker="mimetype"),
    _f("mobi", E, (".mobi", ".prc", ".azw"), "Mobipocket e-book"),
    _f("fb2", E, ".fb2", "FictionBook e-book", text=True),
    _f("xps", E, ".xps", "XPS document", zip_marker="FixedDocumentSequence.fdseq"),
    _f("oxps", E, ".oxps", "OpenXPS document", zip_marker="FixedDocumentSequence.fdseq"),
    _f("cbz", E, ".cbz", "Comic book archive (zip)", hub=True),
    _f("cbr", E, ".cbr", "Comic book archive (rar)", magic=(b"Rar!\x1a\x07",)),
    # ---- images ------------------------------------------------------------
    _f("png", IMG, ".png", "PNG image", magic=(b"\x89PNG\r\n\x1a\n",), hub=True),
    _f("apng", IMG, ".apng", "Animated PNG image", magic=(b"\x89PNG\r\n\x1a\n",)),
    _f("jpg", IMG, (".jpg", ".jpeg", ".jfif", ".jpe"), "JPEG image", magic=(b"\xff\xd8\xff",)),
    _f("gif", IMG, ".gif", "GIF image", magic=(b"GIF87a", b"GIF89a")),
    _f("bmp", IMG, (".bmp", ".dib"), "Bitmap image", magic=(b"BM",)),
    _f("tiff", IMG, (".tiff", ".tif"), "TIFF image", magic=(b"II*\x00", b"MM\x00*")),
    _f("webp", IMG, ".webp", "WebP image"),
    _f("avif", IMG, ".avif", "AVIF image"),
    _f("heic", IMG, ".heic", "HEIC image"),
    _f("heif", IMG, (".heif", ".hif"), "HEIF image"),
    _f("ico", IMG, ".ico", "Windows icon", magic=(b"\x00\x00\x01\x00",)),
    _f("icns", IMG, ".icns", "macOS icon", magic=(b"icns",)),
    _f("tga", IMG, (".tga", ".icb", ".vda", ".vst"), "Targa image"),
    _f("pcx", IMG, ".pcx", "PCX image"),
    _f("ppm", IMG, ".ppm", "Portable pixmap", magic=_PNM(b"P6") + _PNM(b"P3")),
    _f("pgm", IMG, ".pgm", "Portable graymap", magic=_PNM(b"P5") + _PNM(b"P2")),
    _f("pbm", IMG, ".pbm", "Portable bitmap", magic=_PNM(b"P4") + _PNM(b"P1")),
    _f("pnm", IMG, ".pnm", "Portable anymap"),
    _f("psd", IMG, (".psd", ".psb"), "Photoshop image", magic=(b"8BPS",)),
    _f("dds", IMG, ".dds", "DirectDraw surface", magic=(b"DDS ",)),
    _f("jp2", IMG, (".jp2", ".j2k", ".jpx", ".jpf", ".j2c"), "JPEG 2000 image",
       magic=(b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\xff\x4f\xff\x51")),
    _f("qoi", IMG, ".qoi", "QOI image", magic=(b"qoif",)),
    _f("xbm", IMG, ".xbm", "X bitmap", text=True),
    _f("xpm", IMG, ".xpm", "X pixmap", magic=(b"/* XPM */",), text=True),
    _f("sgi", IMG, (".sgi", ".rgb", ".bw"), "SGI image", magic=(b"\x01\xda",)),
    _f("mpo", IMG, ".mpo", "Multi-picture JPEG"),
    _f("jxl", IMG, ".jxl", "JPEG XL image", magic=(b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n")),
    _f("svg", IMG, ".svg", "SVG vector image", text=True),
    # ---- audio -------------------------------------------------------------
    _f("mp3", A, ".mp3", "MP3 audio", magic=(b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")),
    _f("wav", A, (".wav", ".wave"), "WAV audio", hub=True),
    _f("flac", A, ".flac", "FLAC audio", magic=(b"fLaC",)),
    _f("aac", A, ".aac", "AAC audio (ADTS)", magic=(b"\xff\xf1", b"\xff\xf9")),
    _f("m4a", A, ".m4a", "MPEG-4 audio"),
    _f("alac", A, ".m4a", "Apple Lossless audio"),
    _f("ogg", A, (".ogg", ".oga"), "Ogg Vorbis audio"),
    _f("opus", A, ".opus", "Opus audio"),
    _f("wma", A, ".wma", "Windows Media audio"),
    _f("aiff", A, (".aiff", ".aif", ".aifc"), "AIFF audio"),
    _f("amr", A, ".amr", "AMR audio", magic=(b"#!AMR",)),
    _f("wv", A, ".wv", "WavPack audio", magic=(b"wvpk",)),
    _f("ape", A, ".ape", "Monkey's Audio", magic=(b"MAC ",)),
    _f("mka", A, ".mka", "Matroska audio"),
    _f("ac3", A, ".ac3", "Dolby Digital audio", magic=(b"\x0b\x77",)),
    _f("dts", A, ".dts", "DTS audio", magic=(b"\x7f\xfe\x80\x01",)),
    _f("caf", A, ".caf", "Core Audio file", magic=(b"caff",)),
    # ---- video -------------------------------------------------------------
    _f("mp4", V, ".mp4", "MP4 video"),
    _f("m4v", V, ".m4v", "M4V video"),
    _f("mkv", V, ".mkv", "Matroska video"),
    _f("mov", V, (".mov", ".qt"), "QuickTime video"),
    _f("avi", V, ".avi", "AVI video"),
    _f("webm", V, ".webm", "WebM video"),
    _f("wmv", V, ".wmv", "Windows Media video"),
    _f("asf", V, ".asf", "ASF container"),
    _f("flv", V, ".flv", "Flash video", magic=(b"FLV",)),
    _f("mpg", V, (".mpg", ".mpeg", ".mpe", ".m1v", ".m2v"), "MPEG video",
       magic=(b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3")),
    _f("ts", V, ".ts", "MPEG transport stream"),
    _f("m2ts", V, (".m2ts", ".mts"), "Blu-ray transport stream"),
    _f("3gp", V, (".3gp", ".3g2"), "3GPP video"),
    _f("ogv", V, ".ogv", "Ogg video"),
    _f("vob", V, ".vob", "DVD video object"),
    # ---- subtitles ---------------------------------------------------------
    _f("srt", SUB, ".srt", "SubRip subtitles", text=True),
    _f("vtt", SUB, ".vtt", "WebVTT subtitles", text=True),
    _f("ass", SUB, ".ass", "ASS subtitles", text=True),
    _f("ssa", SUB, ".ssa", "SSA subtitles", text=True),
    _f("sub", SUB, ".sub", "MicroDVD subtitles", text=True),
    _f("smi", SUB, (".smi", ".sami"), "SAMI subtitles", text=True),
    _f("ttml", SUB, (".ttml", ".dfxp"), "TTML subtitles", text=True),
    # ---- data --------------------------------------------------------------
    _f("csv", DATA, ".csv", "CSV table", text=True, hub=True),
    _f("tsv", DATA, (".tsv", ".tab"), "Tab-separated table", text=True),
    _f("json", DATA, ".json", "JSON", text=True, hub=True),
    _f("jsonl", DATA, (".jsonl", ".ndjson"), "JSON lines", text=True),
    _f("yaml", DATA, (".yaml", ".yml"), "YAML", text=True),
    _f("xml", DATA, ".xml", "XML", text=True),
    _f("toml", DATA, ".toml", "TOML", text=True),
    _f("ini", DATA, (".ini", ".cfg", ".conf"), "INI configuration", text=True),
    _f("sqlite", DATA, (".sqlite", ".db", ".sqlite3"), "SQLite database", magic=(b"SQLite format 3\x00",)),
    # ---- archives ----------------------------------------------------------
    _f("zip", AR, ".zip", "ZIP archive", magic=(b"PK\x03\x04", b"PK\x05\x06")),
    _f("7z", AR, ".7z", "7-Zip archive", magic=(b"7z\xbc\xaf\x27\x1c",)),
    _f("tar", AR, ".tar", "TAR archive"),
    _f("tar.gz", AR, (".tar.gz", ".tgz"), "Gzipped TAR archive"),
    _f("tar.bz2", AR, (".tar.bz2", ".tbz2", ".tbz"), "Bzip2 TAR archive"),
    _f("tar.xz", AR, (".tar.xz", ".txz"), "XZ TAR archive"),
    _f("tar.zst", AR, (".tar.zst", ".tzst"), "Zstandard TAR archive"),
    _f("gz", AR, ".gz", "Gzip file", magic=(b"\x1f\x8b",)),
    _f("bz2", AR, ".bz2", "Bzip2 file", magic=(b"BZh",)),
    _f("xz", AR, ".xz", "XZ file", magic=(b"\xfd7zXZ\x00",)),
    _f("zst", AR, ".zst", "Zstandard file", magic=(b"\x28\xb5\x2f\xfd",)),
    _f("jar", AR, ".jar", "Java archive", zip_marker="META-INF/MANIFEST.MF"),
    _f("apk", AR, ".apk", "Android package", zip_marker="AndroidManifest.xml"),
    _f("rar", AR, ".rar", "RAR archive", magic=(b"Rar!\x1a\x07",)),
    _f("iso", AR, ".iso", "ISO disc image"),
    _f("cab", AR, ".cab", "Windows cabinet", magic=(b"MSCF",)),
    _f(FOLDER, AR, (), "Folder"),
    # ---- fonts -------------------------------------------------------------
    _f("ttf", F, ".ttf", "TrueType font", magic=(b"\x00\x01\x00\x00", b"true")),
    _f("otf", F, ".otf", "OpenType font", magic=(b"OTTO",)),
    _f("woff", F, ".woff", "WOFF font", magic=(b"wOFF",)),
    _f("woff2", F, ".woff2", "WOFF2 font", magic=(b"wOF2",)),
)

FORMATS: dict[str, Format] = {}
for _fmt in _TABLE:
    if _fmt.id in FORMATS:
        raise RuntimeError(f"duplicate format id {_fmt.id!r}")
    FORMATS[_fmt.id] = _fmt
del _fmt

# extension (lowercase, with dot) -> format id; first registration wins (m4a before alac, ...)
EXTENSION_MAP: dict[str, str] = {}
for _fmt in _TABLE:
    for _ext in _fmt.extensions:
        EXTENSION_MAP.setdefault(_ext.lower(), _fmt.id)
del _fmt, _ext

# Extensions sorted longest first so ".tar.gz" beats ".gz".
_EXTENSIONS_BY_LENGTH: tuple[str, ...] = tuple(sorted(EXTENSION_MAP, key=lambda e: (-e.count("."), -len(e), e)))

HUB_IDS: tuple[str, ...] = tuple(f.id for f in _TABLE if f.hub)


# --------------------------------------------------------------------------- #
# Lookups
# --------------------------------------------------------------------------- #

def get(format_id: str) -> Format:
    """The :class:`Format` for *format_id*; raises ``KeyError`` for unknown ids."""
    return FORMATS[format_id.lower()]


def is_known(format_id: str | None) -> bool:
    return bool(format_id) and format_id.lower() in FORMATS


def normalize_id(value: str) -> str | None:
    """Accept ``"PDF"``, ``".jpeg"``, ``"jpeg"`` or ``"tar.gz"`` and return the canonical id (or ``None``)."""
    if not value:
        return None
    text = value.strip().lower()
    if text in FORMATS:
        return text
    ext = text if text.startswith(".") else "." + text
    return EXTENSION_MAP.get(ext)


def by_extension(path: Path | str) -> Format | None:
    """Format implied by the file name (longest multi-part suffix first)."""
    name = Path(path).name.lower()
    for ext in _EXTENSIONS_BY_LENGTH:
        if name.endswith(ext) and len(name) > len(ext):
            return FORMATS[EXTENSION_MAP[ext]]
    return None


def output_extension(format_id: str) -> str:
    """The extension (with dot) written for *format_id*; ``""`` for the folder pseudo-format."""
    return FORMATS[format_id.lower()].output_extension


def category_of(format_id: str) -> Category:
    return FORMATS[format_id.lower()].category


def formats_in(category: Category) -> list[Format]:
    return [f for f in _TABLE if f.category is category]


def ids_in(category: Category) -> tuple[str, ...]:
    return tuple(f.id for f in _TABLE if f.category is category)


def all_ids() -> tuple[str, ...]:
    return tuple(FORMATS)


def label_of(format_id: str) -> str:
    """Translated label (``fmt.<id>``), falling back to the English label in the table."""
    key = f"fmt.{format_id}"
    if has_key(key) or has_key(key, "en"):
        return t(key)
    fmt = FORMATS.get(format_id)
    return fmt.label if fmt else format_id.upper()


def strip_known_suffix(name: str) -> str:
    """File name without its known (possibly multi-part) extension: ``a.tar.gz`` -> ``a``."""
    lowered = name.lower()
    for ext in _EXTENSIONS_BY_LENGTH:
        if lowered.endswith(ext) and len(lowered) > len(ext):
            return name[: -len(ext)]
    stem, _, _ = name.rpartition(".")
    return stem or name


def iter_formats(categories: Iterable[Category] | None = None) -> list[Format]:
    """Formats in table order, optionally filtered by category."""
    if categories is None:
        return list(_TABLE)
    wanted = set(categories)
    return [f for f in _TABLE if f.category in wanted]
