"""Companion folders: the ``<page>_files`` / ``<page>.files`` folder that travels with an HTML page.

Word's filtered HTML and Excel's web page put their images (and, for Excel, one page per sheet) in a
folder named after the page.  A converter lists that folder in :attr:`ConvertResult.companions`; the
engine moves it next to the committed page under the page's final name and rewrites the references
between the two (:func:`rewrite_references`), so a page renamed for a name conflict
(``report (1).html``) still finds ``report (1)_files``.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import quote

from offconv import paths

#: The names Office gives the companion folder of ``<stem>.html`` (which one depends on the build).
SIDE_FOLDER_SUFFIXES: tuple[str, ...] = (".files", "_files")

#: Files inside a companion folder that may point back at the page or at the folder itself.
TEXT_SUFFIXES: frozenset[str] = frozenset({".htm", ".html", ".xhtml", ".xml", ".css", ".js", ".mht", ".mhtml"})


def find_side_folders(page: Path) -> list[Path]:
    """The non-empty ``<stem>.files`` / ``<stem>_files`` folders next to *page*."""
    found: list[Path] = []
    for suffix in SIDE_FOLDER_SUFFIXES:
        folder = page.parent / (page.stem + suffix)
        real = Path(paths.fs_path(folder))
        try:
            if real.is_dir() and any(real.iterdir()):
                found.append(folder)
        except OSError:
            continue
    return found


def companion_name(companion: str, produced_page: Path, final_page: Path) -> str:
    """The name *companion* takes when *produced_page* is committed as *final_page*.

    ``<produced stem><suffix>`` becomes ``<final stem><suffix>``; any other name is kept.
    """
    old_stem = produced_page.stem
    if old_stem and companion.startswith(old_stem):
        return final_page.stem + companion[len(old_stem):]
    return companion


def url_name(name: str) -> str:
    """*name* as one relative-URL path segment (UTF-8 percent-encoding, as browsers resolve it)."""
    return quote(name, safe="()")


def rewrite_references(files: Iterable[Path], renames: Mapping[str, str]) -> int:
    """Replace every old name of *renames* by the URL form of its new name in *files*.

    The old names are the engine's scratch names (``<jobid>-<n>.html`` / ``<jobid>-<n>_files``):
    plain ASCII and unique enough that a byte-level replacement touches nothing else, whatever the
    page's charset.  Returns the number of files changed.
    """
    pairs = [(old.encode("ascii"), url_name(new).encode("ascii"))
             for old, new in renames.items() if old != new and old.isascii()]
    pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
    if not pairs:
        return 0
    changed = 0
    for path in files:
        real = Path(paths.fs_path(path))
        try:
            data = real.read_bytes()
        except OSError:
            continue
        updated = data
        for old, new in pairs:
            updated = updated.replace(old, new)
        if updated != data:
            real.write_bytes(updated)
            changed += 1
    return changed


def text_files(folder: Path) -> list[Path]:
    """Every file below *folder* that may hold a reference (see :data:`TEXT_SUFFIXES`)."""
    real = Path(paths.fs_path(folder))
    if not real.is_dir():
        return []
    return [p for p in real.rglob("*") if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES]


__all__ = ["SIDE_FOLDER_SUFFIXES", "companion_name", "find_side_folders", "rewrite_references", "text_files",
           "url_name"]
