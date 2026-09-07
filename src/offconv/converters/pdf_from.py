"""Everything that becomes a PDF (DESIGN 5.2): images, e-books / fixed layouts and markup.

Three routes live here:

* images -> one PDF page each (``page_size=auto`` keeps the pixel size, any other paper size
  places the picture on a real page with margins and a ``contain`` / ``cover`` fit);
* e-books and fixed layouts (epub, mobi, fb2, xps, oxps, cbz) -> PDF or plain text, with the
  table of contents copied into the PDF outline;
* markup (html, md, txt) -> PDF through markdown-it-py and the PyMuPDF Story renderer, which
  draws Turkish correctly with the built-in faces.
"""
from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from offconv import paths
from offconv.backends import mupdf, pillow
from offconv.converters.pdf_ops import msg, page_indexes, save_pdf
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.errors import ConversionError
from offconv.core.naming import OutputPlan, PlanContext
from offconv.core.options import OptionsSchema, make_spec

log = logging.getLogger("offconv.converters.pdf")

#: Image formats that become a PDF page (DESIGN 5.2 "Images -> PDF").
IMAGE_SOURCES: frozenset[str] = frozenset({
    "png", "jpg", "webp", "heic", "heif", "avif", "tiff", "bmp", "gif", "tga", "jp2", "svg",
})
#: Image formats MuPDF opens itself - no Pillow round-trip and no recompression for those.
MUPDF_NATIVE_IMAGES: frozenset[str] = frozenset({"png", "jpg", "bmp", "gif", "tiff", "jp2", "svg"})
#: E-books and fixed layouts PyMuPDF can paginate.
EBOOK_SOURCES: frozenset[str] = frozenset({"epub", "mobi", "fb2", "xps", "oxps", "cbz"})
#: Text markup rendered through the Story engine.
MARKUP_SOURCES: frozenset[str] = frozenset({"html", "md", "txt"})
#: Everything this converter accepts, used to resolve a file name to one of the three routes.
SUPPORTED_SOURCES: frozenset[str] = IMAGE_SOURCES | EBOOK_SOURCES | MARKUP_SOURCES

#: Page size used when ``page_size`` is left on ``auto``.
DEFAULT_MARKUP_PAGE = "a4"
DEFAULT_EBOOK_PAGE = "a5"
#: DPI used when a vector image has to be rasterised before it can be placed on a page.
SVG_RASTER_DPI = 150
#: Single-byte encodings preferred over their look-alikes when the text is auto-detected.
TURKISH_ENCODINGS: frozenset[str] = frozenset({"cp1254", "iso8859_9", "windows_1254"})

_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_MD_H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)

#: ``css_theme`` -> extra CSS handed to the Story renderer (MuPDF understands a CSS subset).
CSS_THEMES: dict[str, str] = {
    "plain": "",
    "github": (
        "h1, h2, h3 { color: #1f2328; margin-top: 12pt; }\n"
        "h1 { border-bottom: 1px solid #d0d7de; }\n"
        "h2 { border-bottom: 1px solid #d8dee4; }\n"
        "a { color: #0969da; }\n"
        "code, pre { background-color: #f6f8fa; font-family: monospace; }\n"
        "pre { padding: 6pt; }\n"
        "blockquote { color: #59636e; border-left: 3px solid #d0d7de; padding-left: 8pt; }\n"
        "th, td { border: 1px solid #d0d7de; padding: 3pt 5pt; }\n"
        "th { background-color: #f6f8fa; }\n"
    ),
    "print": (
        "body { color: #000000; }\n"
        "h1, h2, h3 { color: #000000; margin-top: 10pt; }\n"
        "a { color: #000000; }\n"
        "code, pre { font-family: monospace; }\n"
        "th, td { border: 1px solid #000000; padding: 3pt 5pt; }\n"
    ),
}

OPTIONS = OptionsSchema([
    make_spec("page_size", "choice", "auto",
              choices=(("auto", "opt.page_size.auto"), ("a4", "opt.page_size.a4"),
                       ("a5", "opt.page_size.a5"), ("letter", "opt.page_size.letter"),
                       ("6in", "pdf.opt.page_size.6in"))),
    make_spec("orientation", "choice", "auto",
              choices=(("auto", "opt.orientation.auto"), ("portrait", "opt.orientation.portrait"),
                       ("landscape", "opt.orientation.landscape"))),
    make_spec("margin_mm", "float", 20.0, min=0, max=60, unit="mm"),
    make_spec("fit", "choice", "contain", label="pdf.opt.fit", help="pdf.opt.fit.help",
              choices=(("contain", "pdf.opt.fit.contain"), ("cover", "pdf.opt.fit.cover"))),
    make_spec("order", "choice", "queue", label="pdf.opt.order", help="pdf.opt.order.help",
              choices=(("queue", "pdf.opt.order.queue"), ("name", "pdf.opt.order.name"),
                       ("date", "pdf.opt.order.date"))),
    make_spec("quality", "int", 90, min=1, max=100),
    make_spec("background", "color", "#ffffff", group="advanced"),
    make_spec("font_size", "float", 11.0, min=6, max=32, unit="pt", label="pdf.opt.font_size",
              help="pdf.opt.font_size.help"),
    make_spec("base_font", "choice", "auto", label="pdf.opt.base_font", help="pdf.opt.base_font.help",
              choices=(("auto", "pdf.opt.base_font.auto"), ("sans", "pdf.opt.base_font.sans"),
                       ("serif", "pdf.opt.base_font.serif"), ("mono", "pdf.opt.base_font.mono"))),
    make_spec("css_theme", "choice", "plain", label="pdf.opt.css_theme", help="pdf.opt.css_theme.help",
              choices=(("plain", "pdf.opt.css_theme.plain"), ("github", "pdf.opt.css_theme.github"),
                       ("print", "pdf.opt.css_theme.print"))),
    make_spec("title_from_heading", "bool", True, label="pdf.opt.title_from_heading",
              help="pdf.opt.title_from_heading.help"),
    make_spec("toc", "bool", True, label="pdf.opt.toc", help="pdf.opt.toc.help"),
    make_spec("pages", "pages", "", group="advanced"),
    make_spec("encoding", "encoding", "auto", group="advanced"),
])


class PdfFromConverter(Converter):
    """Images, e-books and markup -> PDF (and e-books -> plain text)."""

    id = "pdf_from"
    name = "pdf.conv.from"
    capabilities = (
        # One image per page.  The edge is MANY_TO_ONE so that "Images -> one PDF" (the combine
        # flag of the queue and of the built-in preset) can use it; a single input is planned and
        # named as an ordinary 1:1 job, see output_plan().
        Capability(IMAGE_SOURCES, "pdf", requires=("pymupdf", "pillow"), arity=Arity.MANY_TO_ONE,
                   fidelity=Fidelity.NATIVE, lane="cpu", timeout_s=900, label="pdf.label.image_to_pdf"),
        Capability(EBOOK_SOURCES, "pdf", requires=("pymupdf",), fidelity=Fidelity.NATIVE, lane="cpu",
                   hub=True, timeout_s=900, label="pdf.label.ebook_to_pdf"),
        Capability(EBOOK_SOURCES, "txt", requires=("pymupdf",), fidelity=Fidelity.GOOD, lane="cpu",
                   timeout_s=600, label="pdf.label.ebook_to_txt"),
        # Word also converts html/txt to PDF at the same fidelity; the negative priority makes that
        # the deterministic winner when Office is installed, and this the fallback when it is not.
        Capability(MARKUP_SOURCES, "pdf", requires=("pymupdf",), fidelity=Fidelity.GOOD, priority=-5,
                   lane="cpu", hub=True, timeout_s=600, label="pdf.label.markup_to_pdf"),
    )
    options = OPTIONS

    # ------------------------------------------------------------- contract
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        if not inputs:
            raise errors.input_missing()
        source_format = self._format_of(inputs[0])
        ctx.progress(0.0)
        if source_format in IMAGE_SOURCES:
            return self._images_to_pdf(ctx, inputs, opts)
        if source_format in EBOOK_SOURCES:
            return self._ebook(ctx, Path(inputs[0]), target, opts)
        if source_format and source_format not in MARKUP_SOURCES:
            raise ConversionError(msg("pdf.err.unsupported_input", name=Path(inputs[0]).name),
                                  kind="input", code="unknown_format", detail=source_format)
        return self._markup_to_pdf(ctx, Path(inputs[0]), source_format or "txt", opts)

    def output_plan(self, ctx_plan: PlanContext) -> OutputPlan:
        """A single image is a plain 1:1 job; only a real combine uses the "merged" template."""
        if ctx_plan.arity is Arity.MANY_TO_ONE and len(ctx_plan.inputs) == 1 and ctx_plan.op is None:
            return replace(ctx_plan, arity=Arity.ONE_TO_ONE).default_plan()
        return ctx_plan.default_plan()

    @staticmethod
    def _format_of(path: Path) -> str:
        """The format id of *path*: its extension first, then the sniffed content.

        A container variant is only used when the id itself is not one this converter handles -
        ``.cbz`` must stay a comic archive even though it sniffs as a plain ZIP.
        """
        candidates: list[str] = []
        fmt = F.by_extension(path)
        if fmt is not None:
            candidates.append(fmt.id)
        else:
            try:
                from offconv.core import sniff

                detected = sniff.detect(Path(path)).format_id
            except Exception as exc:                  # an unreadable input is reported when it is read
                log.debug("cannot sniff %s: %s", path, exc)
                detected = ""
            if detected:
                candidates.append(detected)
        candidates.extend(F.VARIANTS[fid] for fid in list(candidates) if fid in F.VARIANTS)
        for candidate in candidates:
            if candidate in SUPPORTED_SOURCES:
                return candidate
        return candidates[0] if candidates else ""

    # --------------------------------------------------------------- images
    def _images_to_pdf(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        pymupdf = mupdf.require()
        out = ctx.temp_output(ctx.planned_outputs[0])
        ordered = self._ordered(inputs, str(opts.get("order") or "queue"))
        page_size = str(opts.get("page_size") or "auto")
        doc = pymupdf.open()
        total = len(ordered)
        try:
            for index, source in enumerate(ordered):
                ctx.check_cancel()
                ctx.progress(index / (total + 1), msg("pdf.msg.file", index=index + 1, total=total))
                if page_size == "auto":
                    self._append_native(ctx, doc, Path(source), opts)
                else:
                    self._append_on_page(ctx, doc, Path(source), opts, page_size)
            if doc.page_count < 1:
                raise ConversionError(msg("pdf.err.empty_document"), kind="input", code="generic")
            ctx.progress(total / (total + 1), msg("pdf.msg.saving"))
            save_pdf(doc, out, garbage=4, clean=True)
            pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages, "sources": total})

    @staticmethod
    def _ordered(inputs: list[Path], order: str) -> list[Path]:
        paths_list = [Path(p) for p in inputs]
        if order == "name":
            return sorted(paths_list, key=lambda p: p.name.lower())
        if order == "date":
            return sorted(paths_list, key=lambda p: (_mtime(p), p.name.lower()))
        return paths_list

    def _append_native(self, ctx: ConvertContext, doc: Any, source: Path, opts: dict[str, Any]) -> None:
        """``page_size=auto``: one page exactly as large as the picture."""
        pymupdf = mupdf.require()
        prepared, _size = self._readable_image(ctx, source, opts)
        try:
            image = mupdf.open_document(prepared)
        except ConversionError as exc:
            raise ConversionError(msg("pdf.err.unsupported_input", name=source.name), kind="input",
                                  code="unknown_format", detail=exc.detail or exc.message) from exc
        try:
            data = image.convert_to_pdf()
        finally:
            image.close()
        converted = pymupdf.open("pdf", data)
        try:
            doc.insert_pdf(converted)
        finally:
            converted.close()

    def _append_on_page(self, ctx: ConvertContext, doc: Any, source: Path, opts: dict[str, Any],
                        page_size: str) -> None:
        """Any other paper size: the picture is placed inside the margins of a real page."""
        pymupdf = mupdf.require()
        prepared, size = self._readable_image(ctx, source, opts, raster=True)
        orientation = self._orientation(str(opts.get("orientation") or "auto"), size)
        rect = mupdf.paper_rect(page_size, orientation)
        margin = mupdf.mm_to_points(float(opts.get("margin_mm") or 0.0))
        area = pymupdf.Rect(rect.x0 + margin, rect.y0 + margin, rect.x1 - margin, rect.y1 - margin)
        if area.width <= 1 or area.height <= 1:
            area = pymupdf.Rect(rect)
        if str(opts.get("fit") or "contain") == "cover":
            prepared, size = self._cropped(ctx, prepared, area.width / area.height, opts)
            target = pymupdf.Rect(area)
        else:
            target = _fitted(area, size)
        page = doc.new_page(width=rect.width, height=rect.height)
        background = str(opts.get("background") or "#ffffff")
        page.draw_rect(page.rect, color=None, fill=_rgb(background))
        page.insert_image(target, filename=paths.fs_path(prepared), keep_proportion=True)

    def _readable_image(self, ctx: ConvertContext, source: Path, opts: dict[str, Any], *,
                        raster: bool = False) -> tuple[Path, tuple[int, int]]:
        """A file MuPDF can open, plus its pixel size (converts HEIC/AVIF/WebP/TGA with Pillow).

        ``raster`` is set when the file goes through ``insert_image``, which needs real pixels:
        an SVG stays vector for the ``page_size=auto`` route and is rasterised for every other one.
        """
        fid = self._format_of(source)
        if fid == "svg" and raster:
            rasterized = self._rasterize_svg(ctx, source)
            return rasterized, _mupdf_size(rasterized) or (1, 1)
        if fid in MUPDF_NATIVE_IMAGES:
            size = _mupdf_size(source)
            if size is not None:
                return source, size
        image = pillow.load_image(source)
        try:
            flat = pillow.flatten_alpha(image, str(opts.get("background") or "#ffffff"))
            size = flat.size
            out = ctx.scratch(".jpg")
            pillow.save_image(flat, out, "jpg", {"quality": int(opts.get("quality") or 90),
                                                 "keep_metadata": False})
        finally:
            image.close()
        return out, size

    @staticmethod
    def _rasterize_svg(ctx: ConvertContext, source: Path) -> Path:
        doc = mupdf.open_document(source)
        try:
            pixmap = doc[0].get_pixmap(dpi=SVG_RASTER_DPI)
        finally:
            doc.close()
        out = ctx.scratch(".png")
        pixmap.save(paths.fs_path(out))
        return out

    def _cropped(self, ctx: ConvertContext, source: Path, aspect: float,
                 opts: dict[str, Any]) -> tuple[Path, tuple[int, int]]:
        """Centre-crop *source* to *aspect* so that ``fit=cover`` fills the page without distortion."""
        image = pillow.load_image(source)
        try:
            width, height = image.size
            if width <= 0 or height <= 0 or aspect <= 0:
                return source, (max(1, width), max(1, height))
            if width / height > aspect:
                new_width = max(1, round(height * aspect))
                box = ((width - new_width) // 2, 0, (width - new_width) // 2 + new_width, height)
            else:
                new_height = max(1, round(width / aspect))
                box = (0, (height - new_height) // 2, width, (height - new_height) // 2 + new_height)
            cropped = pillow.flatten_alpha(image.crop(box), str(opts.get("background") or "#ffffff"))
            out = ctx.scratch(".jpg")
            pillow.save_image(cropped, out, "jpg", {"quality": int(opts.get("quality") or 90),
                                                    "keep_metadata": False})
            size = cropped.size
        finally:
            image.close()
        return out, size

    @staticmethod
    def _orientation(orientation: str, size: tuple[int, int]) -> str:
        if orientation in ("portrait", "landscape"):
            return orientation
        return "landscape" if size[0] > size[1] else "portrait"

    # --------------------------------------------------------------- ebooks
    def _ebook(self, ctx: ConvertContext, source: Path, target: str, opts: dict[str, Any]) -> ConvertResult:
        pymupdf = mupdf.require()
        out = ctx.temp_output(ctx.planned_outputs[0])
        page_size = str(opts.get("page_size") or "auto")
        if page_size == "auto":
            page_size = DEFAULT_EBOOK_PAGE
        book = mupdf.open_document(source)
        warnings: list[str] = []
        try:
            if book.is_reflowable:
                rect = mupdf.paper_rect(page_size, str(opts.get("orientation") or "auto"))
                book.layout(rect=rect, fontsize=float(opts.get("font_size") or 11.0))
            ctx.progress(0.3)
            ctx.check_cancel()
            if target == "txt":
                pages = self._ebook_text(ctx, book, out, opts)
                return ConvertResult([out], info={"pages": pages})
            toc = book.get_toc() if bool(opts.get("toc", True)) else []
            if bool(opts.get("toc", True)) and not toc:
                warnings.append("pdf.warn.no_toc")
            data = book.convert_to_pdf()
        finally:
            book.close()
        doc = pymupdf.open("pdf", data)
        try:
            spec = str(opts.get("pages") or "")
            if spec:
                doc.select(page_indexes(doc, spec))
                toc = []
            if toc:
                doc.set_toc(toc)
            ctx.progress(0.8, msg("pdf.msg.saving"))
            save_pdf(doc, out, garbage=4, clean=True)
            pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], warnings=warnings, info={"pages": pages})

    @staticmethod
    def _ebook_text(ctx: ConvertContext, book: Any, out: Path, opts: dict[str, Any]) -> int:
        indexes = page_indexes(book, str(opts.get("pages") or ""))
        chunks: list[str] = []
        for position, index in enumerate(indexes):
            ctx.check_cancel()
            chunks.append(book[index].get_text("text"))
            ctx.progress((position + 1) / (len(indexes) + 1),
                         msg("pdf.msg.page", page=index + 1, total=len(indexes)))
        text = "\n".join(chunk.rstrip("\n") for chunk in chunks).strip() + "\n"
        Path(paths.fs_path(out)).write_text(text, encoding="utf-8", newline="\r\n")
        ctx.progress(1.0)
        return len(indexes)

    # --------------------------------------------------------------- markup
    def _markup_to_pdf(self, ctx: ConvertContext, source: Path, source_format: str,
                       opts: dict[str, Any]) -> ConvertResult:
        out = ctx.temp_output(ctx.planned_outputs[0])
        text = read_text(source, str(opts.get("encoding") or "auto"))
        ctx.progress(0.2)
        html, css = self._to_html(text, source_format, opts)
        title = self._title(text, html, source_format, source) if bool(
            opts.get("title_from_heading", True)) else ""
        page_size = str(opts.get("page_size") or "auto")
        if page_size == "auto":
            page_size = DEFAULT_MARKUP_PAGE
        base_font = str(opts.get("base_font") or "auto")
        if base_font == "auto":
            base_font = "mono" if source_format == "txt" else "sans"
        ctx.progress(0.5)
        ctx.check_cancel()
        try:
            pages = mupdf.render_html_to_pdf(
                html, out, page_size=page_size, orientation=str(opts.get("orientation") or "auto"),
                margin_mm=float(opts.get("margin_mm") or 0.0), font_size=float(opts.get("font_size") or 11.0),
                base_font=base_font, css=css, base_dir=source.parent, title=title)
        except ValueError as exc:
            raise ConversionError(msg("pdf.err.unsupported_input", name=source.name), kind="input",
                                  code="generic", detail=str(exc)) from exc
        except Exception as exc:
            raise errors.map_exception(exc, mupdf.BACKEND_ID) from exc
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages})

    def _to_html(self, text: str, source_format: str, opts: dict[str, Any]) -> tuple[str, str]:
        """(html document, extra CSS) for the Story renderer."""
        theme = CSS_THEMES.get(str(opts.get("css_theme") or "plain"), "")
        if source_format == "html":
            return text, theme
        if source_format == "md":
            body, code_css = render_markdown(text)
            return f"<html><body>{body}</body></html>", theme + code_css
        escaped = (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        return f"<html><body><pre>{escaped}</pre></body></html>", theme + "pre { font-family: monospace; }\n"

    @staticmethod
    def _title(text: str, html: str, source_format: str, source: Path) -> str:
        if source_format == "md":
            match = _MD_H1_RE.search(text)
            if match:
                return match.group(1).strip()
        for pattern in (_H1_RE, _TITLE_RE):
            match = pattern.search(html)
            if match:
                stripped = _TAG_RE.sub("", match.group(1)).strip()
                if stripped:
                    return stripped
        return source.stem


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def read_text(path: Path, encoding: str = "auto") -> str:
    """Decode a text file: the given encoding, else UTF-8, else charset-normalizer, else cp1254.

    Turkish single-byte encodings win over the equally plausible Baltic/Western ones when
    charset-normalizer ranks them together: cp1257 and cp1254 differ only in a handful of letters,
    and on this app's files those letters are always the Turkish ones.
    """
    data = Path(paths.fs_path(path)).read_bytes()
    if encoding and encoding != "auto":
        return data.decode(encoding, errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes

        matches = from_bytes(data)
        for match in matches:
            if str(match.encoding).replace("-", "_") in TURKISH_ENCODINGS:
                return str(match)
        best = matches.best()
        if best is not None:
            return str(best)
    except ImportError:                               # the extra is optional; cp1254 is the local guess
        log.debug("charset-normalizer is unavailable; falling back to cp1254")
    return data.decode("cp1254", errors="replace")


def render_markdown(text: str) -> tuple[str, str]:
    """Markdown -> (html body, Pygments CSS) with tables, strikethrough and highlighted code."""
    from markdown_it import MarkdownIt

    code_css = ""
    try:
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import get_lexer_by_name

        def _highlight(code: str, language: str, _attrs: Any) -> str:
            try:
                lexer = get_lexer_by_name(language or "text")
            except Exception:                          # unknown language: let markdown-it escape it
                return ""
            return highlight(code, lexer, HtmlFormatter(nowrap=False))

        code_css = HtmlFormatter().get_style_defs(".highlight")
        parser = MarkdownIt("commonmark", {"highlight": _highlight})
    except ImportError:                               # Pygments is a hard dependency, but never fail on it
        parser = MarkdownIt("commonmark")
    parser.enable("table").enable("strikethrough")
    return parser.render(text), code_css


def _fitted(area: Any, size: tuple[int, int]) -> Any:
    """The sub-rectangle of *area*, centred, that has the aspect ratio of *size*."""
    pymupdf = mupdf.require()
    width, height = max(1, size[0]), max(1, size[1])
    scale = min(area.width / width, area.height / height)
    new_width, new_height = width * scale, height * scale
    x0 = area.x0 + (area.width - new_width) / 2
    y0 = area.y0 + (area.height - new_height) / 2
    return pymupdf.Rect(x0, y0, x0 + new_width, y0 + new_height)


def _mupdf_size(path: Path) -> tuple[int, int] | None:
    try:
        doc = mupdf.require().open(paths.fs_path(path))
    except Exception as exc:
        log.debug("MuPDF cannot size %s: %s", path, exc)
        return None
    try:
        rect = doc[0].rect
        return (max(1, round(rect.width)), max(1, round(rect.height)))
    except Exception as exc:
        log.debug("MuPDF cannot size %s: %s", path, exc)
        return None
    finally:
        doc.close()


def _rgb(color: str) -> tuple[float, float, float]:
    text = str(color or "#ffffff").lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) < 6 or any(ch not in "0123456789abcdefABCDEF" for ch in text[:6]):
        return (1.0, 1.0, 1.0)
    return tuple(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _mtime(path: Path) -> float:
    try:
        return Path(paths.fs_path(path)).stat().st_mtime
    except OSError:
        return 0.0


CONVERTERS: list[type[Converter]] = [PdfFromConverter]
