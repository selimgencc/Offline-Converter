"""Post-conversion output verification (Section 4.7).

:func:`verify_output` returns a list of problem descriptions (empty = OK).  It
is deliberately cheap: it opens the file with the library that will read it
anyway and checks the most common failure modes (empty file, wrong container,
zero pages, truncated archive, undecodable text).
"""
from __future__ import annotations

import configparser
import csv
import io
import json
import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from offconv import paths
from offconv.core import formats as F
from offconv.core import sniff
from offconv.core.formats import FOLDER, Category
from offconv.i18n import t

TEXT_ENCODINGS = ("utf-8", "utf-8-sig", "utf-16")
#: Expectation keys that may name the encoding of the file that was just written, most specific
#: first: converters declare ``output_encoding`` (data group) or ``encoding_out`` (media group) for
#: what they wrote and ``encoding`` for what they read.
ENCODING_KEYS = ("output_encoding", "encoding_out", "encoding")


def verify_output(path: Path, format_id: str, expect: Mapping[str, Any] | None = None) -> list[str]:
    """Verify that *path* is a plausible *format_id* file; return human-readable problems (translated)."""
    expect = dict(expect or {})
    path = Path(paths.fs_path(path))
    problems: list[str] = []
    if format_id == FOLDER:
        if not path.is_dir():
            return [t("verify.missing")]
        return []
    if not path.is_file():
        return [t("verify.missing")]
    try:
        size = path.stat().st_size
    except OSError as exc:
        return [t("verify.unreadable", detail=str(exc))]
    if size <= 0:
        return [t("verify.empty")]
    fmt = F.FORMATS.get(format_id)
    if fmt is None:
        return problems
    if fmt.magic or fmt.zip_marker or fmt.ole:
        try:
            det = sniff.detect(path)
        except OSError as exc:
            return [t("verify.unreadable", detail=str(exc))]
        if det.format_id and det.confidence >= 1.0 and not _same_family(det.format_id, format_id):
            problems.append(t("verify.format_mismatch", expected=format_id.upper(), found=det.format_id.upper()))
            return problems
    checker = _CHECKERS.get(fmt.category)
    if checker is not None:
        try:
            problems.extend(checker(path, fmt, expect))
        except Exception as exc:  # a verifier crash is reported, never raised
            problems.append(t("verify.unreadable", detail=f"{exc.__class__.__name__}: {exc}"))
    return problems


def _same_family(detected: str, expected: str) -> bool:
    if detected == expected:
        return True
    variants = F.VARIANTS
    if variants.get(detected) == expected or variants.get(expected) == detected:
        return True
    return variants.get(detected) is not None and variants.get(detected) == variants.get(expected)


# --------------------------------------------------------------------------- #
# Per-category checks
# --------------------------------------------------------------------------- #

def _check_pdf(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        if getattr(doc, "is_repaired", False):
            # MuPDF had to rebuild the xref table: the file is truncated or damaged, even though
            # it still reports pages.  Our own converters never produce such a file.
            return [t("verify.unreadable", detail="damaged PDF (xref table had to be rebuilt)")]
        if doc.needs_pass:
            password = expect.get("password") or expect.get("user_password")
            if password and not doc.authenticate(str(password)):
                return [t("verify.pdf_password")]
            if not password:
                return []
        count = doc.page_count
        if count < 1:
            return [t("verify.pdf_no_pages")]
        wanted = expect.get("pages")
        if isinstance(wanted, int) and wanted > 0 and count != wanted:
            return [t("verify.pdf_page_count", expected=wanted, found=count)]
    finally:
        doc.close()
    return []


def _check_image(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    if fmt.id == "svg":
        return _check_text_content(path, fmt, expect, marker="<svg")
    if fmt.id in ("heic", "heif", "avif"):
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError:
            pass
    from PIL import Image

    with Image.open(path) as im:
        im.verify()
    with Image.open(path) as im:
        width, height = im.size
        if width <= 0 or height <= 0:
            return [t("verify.image_empty")]
        wanted = expect.get("size")
        if isinstance(wanted, (tuple, list)) and len(wanted) == 2 and tuple(wanted) != (width, height):
            return [t("verify.image_size", expected=f"{wanted[0]}x{wanted[1]}", found=f"{width}x{height}")]
    return []


def _ffprobe_path() -> str | None:
    try:
        from offconv.backends import ffmpeg as _ff  # type: ignore[import-not-found]

        locate = getattr(_ff, "ffprobe_path", None) or getattr(_ff, "locate_ffprobe", None)
        if locate is not None:
            found = locate()
            return str(found) if found else None
    except ImportError:
        pass
    return shutil.which("ffprobe")


def _check_media(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    exe = _ffprobe_path()
    if not exe:
        return []
    kwargs: dict[str, Any] = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            check=False, **kwargs,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return [t("verify.unreadable", detail=str(exc))]
    if out.returncode != 0:
        return [t("verify.media_unreadable", detail=out.stderr.strip()[-300:])]
    try:
        info = json.loads(out.stdout or "{}")
    except ValueError:
        return [t("verify.media_unreadable", detail="ffprobe output is not JSON")]
    streams = info.get("streams") or []
    if not streams:
        return [t("verify.media_no_streams")]
    duration = 0.0
    try:
        duration = float((info.get("format") or {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        for stream in streams:
            try:
                duration = max(duration, float(stream.get("duration") or 0.0))
            except (TypeError, ValueError):
                pass
    if duration <= 0 and fmt.id != "gif":
        return [t("verify.media_no_duration")]
    return []


def _needs_password(exc: BaseException) -> bool:
    """True when *exc* means "this archive is encrypted", not "this archive is broken"."""
    name = exc.__class__.__name__.lower()
    if "password" in name or "encrypt" in name:
        return True
    text = str(exc).lower()
    return "password" in text or "encrypted" in text


def _has_magic(path: Path, fmt: F.Format) -> bool:
    """True when *path* starts with one of the format's magic prefixes (no magic = nothing to check)."""
    if not fmt.magic:
        return True
    try:
        with path.open("rb") as handle:
            head = handle.read(max(len(m) for m in fmt.magic))
    except OSError:
        return False
    return any(head.startswith(magic) for magic in fmt.magic)


def _check_archive(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    fid = fmt.id
    password = str(expect.get("password") or "") or None
    if fid in ("zip", "jar", "apk"):
        # the central directory of an encrypted zip is still readable without the password
        with zipfile.ZipFile(path) as zf:
            zf.namelist()
        return []
    if fid == "7z":
        import py7zr

        try:
            with py7zr.SevenZipFile(str(path), "r", password=password) as z:
                z.getnames()
        except Exception as exc:
            # A header-encrypted archive (what the "password" option produces) cannot be listed
            # without the password, and a wrong password decrypts the header to garbage that is
            # indistinguishable from damage.  Neither is a defect: check what is checkable - the
            # file exists, is not empty and carries the 7z signature - and accept it.
            if not password and not _needs_password(exc):
                raise
            if not _has_magic(path, fmt):
                return [t("verify.unreadable", detail="encrypted archive without a 7z signature")]
        return []
    if fid in ("tar", "tar.gz", "tar.bz2", "tar.xz"):
        with tarfile.open(path) as tf:
            tf.getmembers()
        return []
    if fid in ("gz", "bz2", "xz", "tar.zst", "zst"):
        return []
    return []


def _check_ebook(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    if fmt.id in ("epub", "cbz", "xps", "oxps"):
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
        if not names:
            return [t("verify.archive_empty")]
        return []
    if fmt.id == "fb2":
        return _check_text_content(path, fmt, expect, marker="<FictionBook")
    return []


def _check_font(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    from fontTools.ttLib import TTFont

    font = TTFont(str(path), lazy=True)
    try:
        if not font.getGlyphOrder():
            return [t("verify.font_empty")]
    finally:
        font.close()
    return []


def _decode(path: Path, expect: Mapping[str, Any]) -> str:
    data = path.read_bytes()
    encodings: list[str] = []
    # ``output_encoding`` / ``encoding_out`` describe the file that was just written, ``encoding``
    # the one that was read; converters declare one or the other, so all of them are tried before
    # the defaults (see ``ENCODING_KEYS``).
    for key in ENCODING_KEYS:
        wanted = expect.get(key)
        if isinstance(wanted, str) and wanted and wanted != "auto" and wanted not in encodings:
            encodings.append(wanted)
    encodings.extend(e for e in TEXT_ENCODINGS if e not in encodings)
    last: Exception | None = None
    for enc in encodings:
        try:
            text = data.decode(enc)
            # a UTF-8 BOM survives a plain "utf-8" decode and would break json/toml/csv parsing
            return text.removeprefix("\ufeff")
        except (UnicodeDecodeError, LookupError) as exc:
            last = exc
            if enc == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
    raise UnicodeDecodeError("utf-8", b"", 0, 1, str(last) if last else "undecodable")


def _check_text_content(path: Path, fmt: F.Format, expect: Mapping[str, Any], marker: str | None = None) -> list[str]:
    try:
        text = _decode(path, expect)
    except UnicodeDecodeError:
        return [t("verify.text_undecodable")]
    if marker and marker.lower() not in text[:20000].lower():
        return [t("verify.text_marker", marker=marker)]
    return []


def _check_document(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    if fmt.text:
        marker = "<html" if fmt.id == "html" else None
        problems = _check_text_content(path, fmt, expect, marker=None)
        if problems:
            return problems
        if marker and fmt.id == "html":
            text = _decode(path, expect)[:20000].lower()
            if "<html" not in text and "<body" not in text and "<!doctype" not in text and "<p" not in text \
                    and "<div" not in text and "<h" not in text:
                return [t("verify.text_marker", marker="<html")]
        return []
    if fmt.zip_marker:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
        if fmt.zip_marker != "mimetype" and fmt.zip_marker not in names:
            return [t("verify.format_mismatch", expected=fmt.id.upper(), found="ZIP")]
        return []
    return []


def _check_presentation(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    return _check_document(path, fmt, expect)


def _check_spreadsheet(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    return _check_document(path, fmt, expect)


def _check_subtitle(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    marker = {"vtt": "WEBVTT", "ass": "[Script Info]", "ssa": "[Script Info]"}.get(fmt.id)
    return _check_text_content(path, fmt, expect, marker=marker)


def _check_data(path: Path, fmt: F.Format, expect: Mapping[str, Any]) -> list[str]:
    fid = fmt.id
    if fid == "sqlite":
        import sqlite3

        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            con.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
        finally:
            con.close()
        return []
    try:
        text = _decode(path, expect)
    except UnicodeDecodeError:
        return [t("verify.text_undecodable")]
    try:
        if fid == "json":
            json.loads(text)
        elif fid == "jsonl":
            for line in text.splitlines():
                if line.strip():
                    json.loads(line)
                    break
        elif fid == "yaml":
            import yaml

            yaml.safe_load(text)
        elif fid == "toml":
            tomllib.loads(text)
        elif fid == "xml":
            import xml.etree.ElementTree as ET

            ET.fromstring(text.lstrip("﻿"))
        elif fid in ("csv", "tsv"):
            reader = csv.reader(io.StringIO(text), delimiter="\t" if fid == "tsv" else ",")
            next(reader, None)
        elif fid == "ini":
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(text)
    except Exception as exc:
        return [t("verify.parse_failed", detail=f"{exc.__class__.__name__}: {str(exc)[:200]}")]
    return []


_CHECKERS = {
    Category.PDF: _check_pdf,
    Category.IMAGE: _check_image,
    Category.AUDIO: _check_media,
    Category.VIDEO: _check_media,
    Category.ARCHIVE: _check_archive,
    Category.EBOOK: _check_ebook,
    Category.FONT: _check_font,
    Category.DOCUMENT: _check_document,
    Category.PRESENTATION: _check_presentation,
    Category.SPREADSHEET: _check_spreadsheet,
    Category.SUBTITLE: _check_subtitle,
    Category.DATA: _check_data,
}
