"""PyMuPDF backend: import guard, page ranges, the Story renderer and DPI helpers.

PyMuPDF is a hard dependency of the application, but it is imported lazily here so that
the module can be imported (and probed) even in an environment where the wheel is missing.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import paths
from offconv.core import errors, options

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends.mupdf")

BACKEND_ID = "pymupdf"
POINTS_PER_MM = 72.0 / 25.4
DEFAULT_DPI = 150
BASE_DPI = 72.0

#: ``page_size`` option values -> PyMuPDF paper names (Section 5.2).
PAGE_SIZES: dict[str, str] = {
    "a4": "a4",
    "a5": "a5",
    "a3": "a3",
    "letter": "letter",
    "legal": "legal",
    "6in": "a6",          # e-reader page used by the ebook routes
}
DEFAULT_PAGE_SIZE = "a4"

#: ``base_font`` option values -> CSS font families that PyMuPDF resolves to built-in faces.
FONT_FAMILIES: dict[str, str] = {
    "sans": "sans-serif",
    "serif": "serif",
    "mono": "monospace",
}
DEFAULT_CSS = "body { font-family: sans-serif; }"


def available() -> bool:
    """True when ``pymupdf`` can be imported."""
    try:
        import pymupdf  # noqa: F401
    except ImportError:
        return False
    return True


def require() -> Any:
    """The ``pymupdf`` module, or a user-facing "needs PyMuPDF" error."""
    try:
        import pymupdf
    except ImportError as exc:
        raise errors.backend_missing(BACKEND_ID) from exc
    return pymupdf


def version() -> str:
    """``pymupdf.__version__`` (empty when the module is missing)."""
    try:
        import pymupdf
    except ImportError:
        return ""
    return str(getattr(pymupdf, "__version__", ""))


def probe(settings: AppSettings | None = None) -> Any:
    """Probe used when PyMuPDF is queried through the backend registry."""
    from offconv.core.backends import ProbeResult

    if not available():
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}")
    import pymupdf

    return ProbeResult(True, version=version(), path=str(getattr(pymupdf, "__file__", "")))


# --------------------------------------------------------------------------- #
# Page ranges (Section 4.2)
# --------------------------------------------------------------------------- #

def parse_pages(spec: str, page_count: int) -> list[int]:
    """Expand a page-range string into validated 0-based indexes (``"10-"`` = to the end).

    ``""`` / ``"all"`` / ``"*"`` select every page.  Ranges are 1-based and inclusive, duplicates
    are dropped while the given order is kept, and a spec that selects nothing (or is malformed)
    raises :class:`ValueError`.  :func:`offconv.core.options.parse_pages` is the shared
    implementation so that converters without PyMuPDF get identical semantics.
    """
    return options.parse_pages(spec, page_count)


def page_labels(pages: list[int]) -> str:
    """``[0, 1, 2, 5]`` -> ``"1-3,6"`` (for messages and output names)."""
    if not pages:
        return ""
    ordered = sorted(set(pages))
    parts: list[str] = []
    start = previous = ordered[0]
    for page in ordered[1:]:
        if page == previous + 1:
            previous = page
            continue
        parts.append(f"{start + 1}" if start == previous else f"{start + 1}-{previous + 1}")
        start = previous = page
    parts.append(f"{start + 1}" if start == previous else f"{start + 1}-{previous + 1}")
    return ",".join(parts)


# --------------------------------------------------------------------------- #
# DPI helpers
# --------------------------------------------------------------------------- #

def zoom_for_dpi(dpi: float) -> float:
    """Scale factor of a page rendered at *dpi* (PDF user space is 72 dpi)."""
    return max(1.0, float(dpi or DEFAULT_DPI)) / BASE_DPI


def matrix_for_dpi(dpi: float) -> Any:
    """``pymupdf.Matrix`` that renders a page at *dpi*."""
    pymupdf = require()
    zoom = zoom_for_dpi(dpi)
    return pymupdf.Matrix(zoom, zoom)


def pixel_size(rect: Any, dpi: float) -> tuple[int, int]:
    """Pixel dimensions a page of *rect* gets at *dpi*."""
    zoom = zoom_for_dpi(dpi)
    return (max(1, round(float(rect.width) * zoom)), max(1, round(float(rect.height) * zoom)))


def mm_to_points(millimetres: float) -> float:
    return float(millimetres) * POINTS_PER_MM


def points_to_mm(points: float) -> float:
    return float(points) / POINTS_PER_MM


def paper_rect(page_size: str = DEFAULT_PAGE_SIZE, orientation: str = "auto") -> Any:
    """The page rectangle for a ``page_size`` option value and an orientation."""
    pymupdf = require()
    name = PAGE_SIZES.get(str(page_size or "").lower(), PAGE_SIZES[DEFAULT_PAGE_SIZE])
    if str(orientation or "").lower() == "landscape":
        name += "-l"
    return pymupdf.paper_rect(name)


# --------------------------------------------------------------------------- #
# Documents
# --------------------------------------------------------------------------- #

def open_document(path: Path | str, *, password: str = "", filetype: str | None = None) -> Any:
    """Open a document, authenticating an encrypted PDF (clear error when the password is wrong)."""
    pymupdf = require()
    target = paths.fs_path(path)
    try:
        doc = pymupdf.open(target, filetype=filetype) if filetype else pymupdf.open(target)
    except Exception as exc:
        raise errors.map_exception(exc, BACKEND_ID) from exc
    if doc.needs_pass and (not password or not doc.authenticate(password)):
        doc.close()
        raise errors.encrypted_pdf(str(path))
    return doc


def page_count(path: Path | str, *, password: str = "") -> int:
    """Number of pages of *path* (0 when it cannot be opened)."""
    try:
        doc = open_document(path, password=password)
    except errors.ConversionError:
        return 0
    try:
        return int(doc.page_count)
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# HTML -> PDF (Story + DocumentWriter)
# --------------------------------------------------------------------------- #

def story_css(*, font_size: float = 11.0, base_font: str = "sans", extra_css: str = "") -> str:
    """The user CSS handed to :class:`pymupdf.Story` (Turkish renders with the built-in faces)."""
    family = FONT_FAMILIES.get(str(base_font or "").lower(), FONT_FAMILIES["sans"])
    css = [f"body {{ font-family: {family}; font-size: {float(font_size):g}pt; }}"]
    if extra_css:
        css.append(extra_css)
    return "\n".join(css)


def render_html_to_pdf(html: str, out_path: Path | str, *, page_size: str = DEFAULT_PAGE_SIZE,
                       orientation: str = "auto", margin_mm: float = 20.0, font_size: float = 11.0,
                       base_font: str = "sans", css: str = "", base_dir: Path | str | None = None,
                       title: str = "", author: str = "", max_pages: int = 5000) -> int:
    """Render *html* into a paginated PDF at *out_path*; returns the page count.

    ``margin_mm`` is applied on all four sides, ``font_size`` is the base ``em`` in points and
    ``base_dir`` (when given) lets the story resolve relative images and stylesheets.
    """
    pymupdf = require()
    rect = paper_rect(page_size, orientation)
    margin = mm_to_points(margin_mm)
    area = pymupdf.Rect(rect.x0 + margin, rect.y0 + margin, rect.x1 - margin, rect.y1 - margin)
    if area.is_empty or area.width <= 1 or area.height <= 1:
        raise ValueError(f"margin {margin_mm} mm leaves no room on a {page_size} page")
    user_css = story_css(font_size=font_size, base_font=base_font, extra_css=css)
    archive = None
    if base_dir is not None:
        try:
            archive = pymupdf.Archive(paths.fs_path(base_dir))
        except Exception as exc:      # a missing folder must not stop the render
            log.debug("story archive for %s unavailable: %s", base_dir, exc)
    story = pymupdf.Story(html=html, user_css=user_css, em=float(font_size), archive=archive)
    writer = pymupdf.DocumentWriter(paths.fs_path(out_path))
    pages = 0
    try:
        more = True
        while more and pages < max_pages:
            device = writer.begin_page(rect)
            more, _filled = story.place(area)
            story.draw(device)
            writer.end_page()
            pages += 1
    finally:
        writer.close()
    if title or author:
        _set_metadata(out_path, title=title, author=author)
    return pages


def _set_metadata(path: Path | str, *, title: str = "", author: str = "") -> None:
    pymupdf = require()
    try:
        doc = pymupdf.open(paths.fs_path(path))
    except Exception as exc:  # pragma: no cover - the file was just written
        log.debug("cannot reopen %s to set metadata: %s", path, exc)
        return
    try:
        metadata = dict(doc.metadata or {})
        if title:
            metadata["title"] = title
        if author:
            metadata["author"] = author
        doc.set_metadata(metadata)
        doc.saveIncr()
    except Exception as exc:
        log.debug("cannot set metadata on %s: %s", path, exc)
    finally:
        doc.close()
