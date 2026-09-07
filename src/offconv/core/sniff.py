"""Content detection: magic bytes, zip/OLE containers, ISO-BMFF brands, text markers (Section 4.1).

Magic / container evidence wins over the extension; the extension refines a
container (``docm`` vs ``docx``, ``heif`` vs ``heic``) without being flagged
as a mismatch.  Media containers are never ``ffprobe``-d here.
"""
from __future__ import annotations

import bz2
import gzip
import lzma
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from offconv import paths
from offconv.core import formats as F
from offconv.core.formats import FOLDER, FORMATS, VARIANTS, ZIP_MIMETYPES, Format

HEAD_SIZE = 4096
MAX_CONTROL_RATIO = 0.05      # control characters tolerated in a decoded text prefix
MIN_ASCII_RATIO = 0.70        # ASCII printable bytes required before a legacy code page is assumed
ISO_OFFSET = 0x8001
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ASF_GUID = b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c"
_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_ZIP_MARKER_PRIORITY = ("docx", "pptx", "xlsx", "xlsb", "xps", "apk", "jar")
_HEIC_BRANDS = {b"heic", b"heix", b"mif1", b"msf1", b"hevc", b"hevx", b"heim", b"heis"}
_AVIF_BRANDS = {b"avif", b"avis"}

_SRT_RE = re.compile(r"^\s*\d+\s*\r?\n\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->", re.MULTILINE)
_MICRODVD_RE = re.compile(r"^\{\d+\}\{\d+\}")
_TTML_RE = re.compile(r"<tt[\s>]", re.IGNORECASE)
_HTML_RE = re.compile(r"<!doctype\s+html|<html[\s>]|<head[\s>]|<body[\s>]", re.IGNORECASE)


@dataclass(frozen=True)
class Detection:
    """Result of :func:`detect`."""

    format_id: str | None
    confidence: float           # 1.0 magic/container, 0.6 extension only, 0.0 unknown
    extension_format: str | None
    mismatch: bool              # extension says X, content says Y

    @property
    def format(self) -> Format | None:
        return FORMATS.get(self.format_id) if self.format_id else None


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def detect(path: Path) -> Detection:
    """Detect the format of *path* (directories are reported as the ``folder`` pseudo-format)."""
    path = Path(path)
    fs = Path(paths.fs_path(path))      # keeps the long-path prefix of over-long names
    if fs.is_dir():
        return Detection(FOLDER, 1.0, None, False)
    ext_fmt = F.by_extension(path)
    ext_id = ext_fmt.id if ext_fmt else None
    with fs.open("rb") as fh:
        head = fh.read(HEAD_SIZE)
        iso_sig = b""
        if ext_id == "iso" or fs.stat().st_size >= ISO_OFFSET + 5:
            try:
                fh.seek(ISO_OFFSET)
                iso_sig = fh.read(5)
            except OSError:
                iso_sig = b""
    return detect_bytes(head, ext_id, path=fs, iso_signature=iso_sig)


def detect_bytes(head: bytes, ext_id: str | None, *, path: Path | None = None,
                 iso_signature: bytes = b"") -> Detection:
    """Detect from the first bytes plus the extension format id (``path`` is only needed for zip/tar peeks)."""
    if not head:
        return Detection(ext_id, 0.6 if ext_id else 0.0, ext_id, False)

    detected = _detect_container(head, ext_id, path, iso_signature)
    if detected is None:
        detected = _detect_magic(head, ext_id)
    if detected is not None:
        return _finish(detected, ext_id)

    text = _decode_text(head)
    if text is not None:
        return _detect_text(text, ext_id)

    # unknown binary content: trust the extension, low confidence
    return Detection(ext_id, 0.6 if ext_id else 0.0, ext_id, False)


def is_variant(ext_id: str | None, detected: str) -> bool:
    """True when *ext_id* is an accepted refinement of the detected container *detected*."""
    return ext_id is not None and VARIANTS.get(ext_id) == detected


# --------------------------------------------------------------------------- #
# Containers
# --------------------------------------------------------------------------- #

def _finish(detected: str, ext_id: str | None) -> Detection:
    if ext_id is None or ext_id == detected:
        return Detection(detected, 1.0, ext_id, False)
    if is_variant(ext_id, detected):
        return Detection(ext_id, 1.0, ext_id, False)
    if VARIANTS.get(detected) == ext_id:
        # the content proved a *more specific* member of the extension's family: a ``.gz`` that holds a
        # tar is a tar.gz, a ``.zip`` that holds AndroidManifest.xml is an apk.  Magic wins over the
        # extension (4.1), so keep the sharper id - the extension is not wrong, hence no mismatch.
        return Detection(detected, 1.0, ext_id, False)
    return Detection(detected, 1.0, ext_id, True)


def _detect_container(head: bytes, ext_id: str | None, path: Path | None, iso_sig: bytes) -> str | None:
    if head.startswith(_OLE_MAGIC):
        fmt = FORMATS.get(ext_id) if ext_id else None
        return ext_id if fmt is not None and fmt.ole else "doc"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return _detect_zip(path, ext_id)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return _detect_ftyp(head)
    if head.startswith(_EBML_MAGIC):
        window = head[:256]
        if b"webm" in window:
            return "webm"
        return "mka" if ext_id == "mka" else "mkv"
    if head.startswith(b"RIFF") and len(head) >= 12:
        form = head[8:12]
        if form == b"WAVE":
            return "wav"
        if form == b"AVI ":
            return "avi"
        if form == b"WEBP":
            return "webp"
        return None
    if head.startswith(b"OggS"):
        window = head[:1024]
        if b"OpusHead" in window:
            return "opus"
        if b"theora" in window:
            return "ogv"
        return "ogg"
    if head.startswith(_ASF_GUID):
        return ext_id if ext_id in ("wma", "wmv", "asf") else "asf"
    if head.startswith(b"FORM") and len(head) >= 12 and head[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"
    if head.startswith(b"\x1f\x8b"):
        return _compressed_tar(path, "gz", "tar.gz", ext_id)
    if head.startswith(b"BZh"):
        return _compressed_tar(path, "bz2", "tar.bz2", ext_id)
    if head.startswith(b"\xfd7zXZ\x00"):
        return _compressed_tar(path, "xz", "tar.xz", ext_id)
    if head.startswith(b"\x28\xb5\x2f\xfd"):
        return "tar.zst" if ext_id == "tar.zst" else "zst"
    if len(head) >= 68 and head[60:68] in (b"BOOKMOBI", b"TEXtREAd"):
        return "mobi"
    if iso_sig == b"CD001":
        return "iso"
    if len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return "m2ts" if ext_id == "m2ts" else "ts"
    return None


def _detect_zip(path: Path | None, ext_id: str | None) -> str:
    names: set[str] = set()
    mimetype = ""
    if path is not None:
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
                if "mimetype" in names:
                    mimetype = zf.read("mimetype")[:120].decode("ascii", "replace").strip()
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
            names = set()
    for fid in _ZIP_MARKER_PRIORITY:
        marker = FORMATS[fid].zip_marker
        if marker and marker in names:
            return fid
    if mimetype:
        for mime, fid in ZIP_MIMETYPES.items():
            if mimetype.startswith(mime):
                return fid
    if ext_id is not None:
        fmt = FORMATS[ext_id]
        if fmt.zip_marker or ext_id == "zip" or VARIANTS.get(ext_id) == "zip":
            return ext_id
    return "zip"


def _detect_ftyp(head: bytes) -> str:
    size = int.from_bytes(head[:4], "big")
    box = head[8: max(12, min(size, len(head)))]
    major = head[8:12]
    brands = {box[i:i + 4] for i in range(0, len(box) - 3, 4)}
    if major in _AVIF_BRANDS or brands & _AVIF_BRANDS:
        return "avif"
    if major in _HEIC_BRANDS or brands & _HEIC_BRANDS:
        return "heic"
    if major == b"M4A ":
        return "m4a"
    if major == b"M4V ":
        return "m4v"
    if major == b"qt  ":
        return "mov"
    if major.startswith(b"3g"):
        return "3gp"
    return "mp4"


def _compressed_tar(path: Path | None, plain: str, tarred: str, ext_id: str | None) -> str:
    if path is None:
        return tarred if ext_id == tarred else plain
    opener = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}[plain]
    try:
        with opener(path, "rb") as fh:
            block = fh.read(512)
    except (OSError, EOFError, lzma.LZMAError, ValueError):
        return tarred if ext_id == tarred else plain
    if len(block) >= 262 and block[257:262] == b"ustar":
        return tarred
    return tarred if ext_id == tarred else plain


def _detect_magic(head: bytes, ext_id: str | None) -> str | None:
    matches = [fmt.id for fmt in F.iter_formats() if fmt.magic and any(head.startswith(m) for m in fmt.magic)]
    if not matches:
        return None
    if ext_id in matches:
        return ext_id
    first = matches[0]
    base = VARIANTS.get(first)
    if base in matches:
        return base
    return first


# --------------------------------------------------------------------------- #
# Text
# --------------------------------------------------------------------------- #

def _decode_text(head: bytes) -> str | None:
    """The decoded prefix of *head*, or ``None`` when the bytes do not look like text.

    Being decodable is not enough: unknown binary content must stay unknown (``format_id`` ``None``,
    confidence ``0.0``) instead of being reported as ``txt``, so the decoded prefix also has to be
    predominantly printable, and a legacy single-byte code page is only assumed for byte streams that
    are dominated by plain ASCII.
    """
    if head.startswith(b"\xef\xbb\xbf"):
        return _printable(head[3:].decode("utf-8", "replace"))
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _printable(head.decode("utf-16", "replace"))
    if b"\x00" in head:
        return None
    try:
        return _printable(head.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    printable_ascii = sum(1 for b in head if 32 <= b < 127 or b in (9, 10, 12, 13))
    if printable_ascii < len(head) * MIN_ASCII_RATIO:
        return None
    return _printable(head.decode("cp1254", "replace"))


def _printable(text: str) -> str | None:
    """*text* when its control-character (and replacement-character) ratio is low enough."""
    if not text:
        return None
    control = sum(1 for ch in text if (ch < " " and ch not in "\t\n\r\f\v") or ch in ("\x7f", "\ufffd"))
    if control > len(text) * MAX_CONTROL_RATIO:
        return None
    return text


def _detect_text(text: str, ext_id: str | None) -> Detection:
    ext_fmt = FORMATS.get(ext_id) if ext_id else None
    stripped = text.lstrip("﻿ \t\r\n")
    lowered = stripped[:4096].lower()
    marker = _text_marker(stripped, lowered, ext_id)
    if marker is not None:
        if ext_id is None or ext_id == marker:
            return Detection(marker, 1.0, ext_id, False)
        if is_variant(ext_id, marker) or VARIANTS.get(marker) == ext_id:
            return Detection(ext_id, 1.0, ext_id, False)
        if ext_id == "xml" and marker in ("ttml", "svg", "fb2", "smi", "html"):
            return Detection(marker, 1.0, ext_id, False)
        if ext_id in ("html", "md") and marker == "html":
            return Detection(ext_id, 1.0, ext_id, False)
        return Detection(marker, 1.0, ext_id, True)
    if ext_fmt is not None and ext_fmt.text:
        return Detection(ext_id, 0.6, ext_id, False)
    if ext_fmt is not None:
        # a binary extension on a text file (e.g. notes saved as .jpg)
        return Detection("txt", 0.5, ext_id, True)
    return Detection("txt", 0.5, None, False)


def _text_marker(stripped: str, lowered: str, ext_id: str | None) -> str | None:
    if lowered.startswith("webvtt"):
        return "vtt"
    if "[script info]" in lowered:
        return "ssa" if ext_id == "ssa" else "ass"
    if lowered.startswith("<?xml"):
        if "<svg" in lowered:
            return "svg"
        if "<fictionbook" in lowered:
            return "fb2"
        if _TTML_RE.search(lowered):
            return "ttml"
        if _HTML_RE.search(lowered):
            return "html"
        if "<sami" in lowered:
            return "smi"
        return "xml"
    if lowered.startswith("<svg") or ("<svg" in lowered and "xmlns" in lowered):
        return "svg"
    if "<sami" in lowered[:512]:
        return "smi"
    if _HTML_RE.search(lowered):
        return "html"
    if lowered.startswith("{\\rtf"):
        return "rtf"
    if _SRT_RE.match(stripped):
        return "srt"
    if _MICRODVD_RE.match(stripped):
        return "sub"
    if lowered.startswith("/* xpm */"):
        return "xpm"
    if lowered.startswith("#define") and "_width" in lowered[:200]:
        return "xbm"
    if stripped[:1] in ("{", "["):
        ext_fmt = FORMATS.get(ext_id) if ext_id else None
        if ext_fmt is None or not ext_fmt.text:
            return "json"
        if ext_id in ("json", "jsonl"):
            return ext_id
    return None
