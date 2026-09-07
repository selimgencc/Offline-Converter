"""PDF -> text, HTML, JSON, Markdown and Word (DESIGN 5.2 "Text" and "PDF -> DOCX").

Everything here reads the text layer with ``page.get_text(...)``; a scanned PDF has none and the
result is announced as nearly empty instead of failing.  The DOCX route has two engines: the
built-in one (python-docx driven by ``get_text("dict")``) and ``pdf2docx`` when the optional extra
is installed.  Microsoft Word is never used.
"""
from __future__ import annotations

import importlib.util
import io
import json
import logging
import re
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any

from offconv import paths
from offconv.converters.pdf_ops import (
    PDF_SOURCES,
    encrypted_input_warnings,
    msg,
    open_pdf,
    page_indexes,
)
from offconv.core import errors
from offconv.core.converter import (
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.options import OptionsSchema, make_spec

log = logging.getLogger("offconv.converters.pdf")

PDF2DOCX_BACKEND = "pdf2docx"
#: Size ratio (span size / body size) above which a line becomes a heading of that level.
HEADING_RATIOS: tuple[tuple[float, int], ...] = ((1.6, 1), (1.35, 2), (1.15, 3))
#: Largest picture width used when the built-in DOCX engine embeds an image, in inches.
MAX_IMAGE_INCHES = 6.0
_HYPHEN_RE = re.compile(r"(\w)[-­]\n(\w)")
_NEWLINES = {"lf": "\n", "crlf": "\r\n"}

OPTIONS = OptionsSchema([
    make_spec("pages", "pages", ""),
    make_spec("sort_by_layout", "bool", False, label="pdf.opt.sort_by_layout",
              help="pdf.opt.sort_by_layout.help"),
    make_spec("join_pages", "bool", True, label="pdf.opt.join_pages", help="pdf.opt.join_pages.help"),
    make_spec("dehyphenate", "bool", False, label="pdf.opt.dehyphenate", help="pdf.opt.dehyphenate.help"),
    make_spec("html_flavor", "choice", "html", label="pdf.opt.html_flavor", help="pdf.opt.html_flavor.help",
              choices=(("html", "pdf.opt.html_flavor.html"), ("xhtml", "pdf.opt.html_flavor.xhtml"))),
    make_spec("engine", "choice", "auto",
              choices=(("auto", "opt.engine.auto"), ("basic", "opt.engine.basic"),
                       ("pdf2docx", "opt.engine.pdf2docx"))),
    make_spec("headings", "bool", True, label="pdf.opt.headings", help="pdf.opt.headings.help"),
    make_spec("keep_images", "bool", True, label="pdf.opt.keep_images", help="pdf.opt.keep_images.help"),
    make_spec("indent", "int", 2, min=0, max=8, group="advanced"),
    make_spec("newline", "choice", "crlf", group="advanced",
              choices=(("crlf", "opt.newline.crlf"), ("lf", "opt.newline.lf"))),
    make_spec("password", "str", "", group="advanced"),
])


def _capability(target: str, label: str, fidelity: Fidelity = Fidelity.NATIVE) -> Capability:
    return Capability(PDF_SOURCES, target, requires=("pymupdf",), fidelity=fidelity, lane="cpu",
                      timeout_s=600, label=label)


class PdfTextConverter(Converter):
    """Extracts the text layer of a PDF into text, markup, JSON or a Word document."""

    id = "pdf_text"
    name = "pdf.conv.text"
    capabilities = (
        _capability("txt", "pdf.label.txt"),
        _capability("html", "pdf.label.html"),
        _capability("json", "pdf.label.json"),
        _capability("md", "pdf.label.md", Fidelity.BASIC),
        _capability("docx", "pdf.label.docx", Fidelity.GOOD),
    )
    options = OPTIONS

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        doc = open_pdf(source, opts)
        try:
            indexes = page_indexes(doc, str(opts.get("pages") or ""))
            ctx.progress(0.0, msg("pdf.msg.page", page=1, total=len(indexes)))
            if target == "docx":
                out, warnings = self._to_docx(ctx, doc, source, indexes, opts)
            else:
                out, warnings = self._to_text(ctx, doc, indexes, target, opts, source.stem)
            pages = len(indexes)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], warnings=warnings, info={"pages": pages})

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        return encrypted_input_warnings(list(inputs), opts)

    # ----------------------------------------------------------------- text
    def _to_text(self, ctx: ConvertContext, doc: Any, indexes: list[int], target: str,
                 opts: dict[str, Any], title: str = "") -> tuple[Path, list[str]]:
        out = ctx.temp_output(ctx.planned_outputs[0])
        sort = bool(opts.get("sort_by_layout"))
        mode = self._extract_mode(target, opts)
        total = len(indexes)
        pages: list[str] = []
        for position, index in enumerate(indexes):
            ctx.check_cancel()
            pages.append(doc[index].get_text(mode, sort=sort))
            ctx.progress((position + 1) / (total + 1), msg("pdf.msg.page", page=index + 1, total=total))
        warnings = [] if any(p.strip() for p in pages) else ["pdf.warn.no_text_layer"]
        ctx.progress(total / (total + 1), msg("pdf.msg.saving"))
        if target == "json":
            body = self._as_json(pages, indexes, opts)
        elif target == "html":
            body = self._as_html(pages, opts, title)
        elif target == "md":
            body = self._as_markdown(ctx, doc, indexes, opts)
        else:
            body = self._as_plain(pages, opts)
        newline = _NEWLINES.get(str(opts.get("newline") or "crlf"), "\r\n")
        Path(paths.fs_path(out)).write_text(body, encoding="utf-8", newline=newline)
        return out, warnings

    @staticmethod
    def _extract_mode(target: str, opts: dict[str, Any]) -> str:
        """The ``get_text`` mode a target needs (HTML has two flavours, Markdown builds from spans)."""
        if target == "html":
            return "xhtml" if str(opts.get("html_flavor") or "html") == "xhtml" else "html"
        return target if target == "json" else "text"

    @staticmethod
    def _dehyphenate(text: str, opts: dict[str, Any]) -> str:
        return _HYPHEN_RE.sub(r"\1\2", text) if bool(opts.get("dehyphenate")) else text

    def _as_plain(self, pages: list[str], opts: dict[str, Any]) -> str:
        separator = "" if bool(opts.get("join_pages", True)) else "\f\n"
        parts = [page if page.endswith("\n") else page + "\n" for page in pages]
        return self._dehyphenate(separator.join(parts), opts)

    def _as_json(self, pages: list[str], indexes: list[int], opts: dict[str, Any]) -> str:
        blocks: list[dict[str, Any]] = []
        for index, raw in zip(indexes, pages, strict=True):
            try:
                data = json.loads(raw)
            except ValueError:                        # PyMuPDF always emits JSON; be safe anyway
                data = {"blocks": []}
            data["number"] = index + 1
            blocks.append(data)
        indent = int(opts.get("indent", 2) or 0)
        return json.dumps({"pages": blocks}, ensure_ascii=False, indent=indent or None) + "\n"

    def _as_html(self, pages: list[str], opts: dict[str, Any], title: str = "") -> str:
        flavor = str(opts.get("html_flavor") or "html")
        body = "\n".join(pages)
        heading = escape(title or "PDF")
        if flavor == "xhtml":
            head = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"\n'
                    '    "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\n'
                    '<html xmlns="http://www.w3.org/1999/xhtml">\n<head>\n'
                    '<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>\n')
            return f"{head}<title>{heading}</title>\n</head>\n<body>\n{body}\n</body>\n</html>\n"
        return ('<!DOCTYPE html>\n<html lang="tr">\n<head>\n<meta charset="utf-8">\n'
                f"<title>{heading}</title>\n</head>\n"
                f"<body>\n{body}\n</body>\n</html>\n")

    def _as_markdown(self, ctx: ConvertContext, doc: Any, indexes: list[int],
                     opts: dict[str, Any]) -> str:
        """A basic Markdown rendering: headings by font size, one paragraph per text block."""
        body_size = self._body_size(doc, indexes)
        headings = bool(opts.get("headings", True))
        lines: list[str] = []
        for index in indexes:
            ctx.check_cancel()
            for block in doc[index].get_text("dict").get("blocks", ()):
                if block.get("type") != 0:
                    continue
                for text, size, bold in self._block_lines(block):
                    level = self._heading_level(size, body_size) if headings else 0
                    if level:
                        lines.append("#" * level + " " + text)
                    elif bold:
                        lines.append(f"**{text}**")
                    else:
                        lines.append(text)
                lines.append("")
        text = "\n".join(lines).strip() + "\n"
        return self._dehyphenate(text, opts)

    @staticmethod
    def _block_lines(block: dict[str, Any]) -> list[tuple[str, float, bool]]:
        """``(text, max span size, all spans bold)`` for every line of a text block."""
        result: list[tuple[str, float, bool]] = []
        for line in block.get("lines", ()):
            spans = line.get("spans", ())
            text = "".join(span.get("text", "") for span in spans).strip()
            if not text:
                continue
            size = max((float(span.get("size", 0)) for span in spans), default=0.0)
            bold = bool(spans) and all(int(span.get("flags", 0)) & 16 for span in spans)
            result.append((text, size, bold))
        return result

    @staticmethod
    def _body_size(doc: Any, indexes: list[int]) -> float:
        """The most common span size of the selected pages (the "normal" text size)."""
        sizes: Counter[float] = Counter()
        for index in indexes[:10]:
            for block in doc[index].get_text("dict").get("blocks", ()):
                for line in block.get("lines", ()):
                    for span in line.get("spans", ()):
                        sizes[round(float(span.get("size", 0)), 1)] += len(span.get("text", ""))
        return sizes.most_common(1)[0][0] if sizes else 11.0

    @staticmethod
    def _heading_level(size: float, body_size: float) -> int:
        if body_size <= 0:
            return 0
        ratio = size / body_size
        for threshold, level in HEADING_RATIOS:
            if ratio >= threshold:
                return level
        return 0

    # ----------------------------------------------------------------- docx
    def _to_docx(self, ctx: ConvertContext, doc: Any, source: Path, indexes: list[int],
                 opts: dict[str, Any]) -> tuple[Path, list[str]]:
        engine = str(opts.get("engine") or "auto")
        warnings: list[str] = []
        available = importlib.util.find_spec("pdf2docx") is not None
        if engine == "pdf2docx" and not available:
            raise errors.backend_missing(PDF2DOCX_BACKEND)
        if engine == "auto":
            engine = "pdf2docx" if available else "basic"
            if engine == "basic":
                warnings.append("pdf.warn.pdf2docx_missing")
        out = ctx.scratch(".docx")
        if engine == "pdf2docx":
            self._docx_pdf2docx(ctx, source, out, indexes, opts)
        else:
            warnings.extend(self._docx_basic(ctx, doc, out, indexes, opts))
        return out, warnings

    @staticmethod
    def _docx_pdf2docx(ctx: ConvertContext, source: Path, out: Path, indexes: list[int],
                       opts: dict[str, Any]) -> None:
        from pdf2docx import Converter as Pdf2Docx

        ctx.progress(0.2)
        converter = Pdf2Docx(paths.fs_path(source), password=str(opts.get("password") or "") or None)
        try:
            converter.convert(paths.fs_path(out), pages=list(indexes))
        except Exception as exc:
            raise errors.map_exception(exc, PDF2DOCX_BACKEND) from exc
        finally:
            converter.close()
        ctx.progress(0.95, msg("pdf.msg.saving"))

    def _docx_basic(self, ctx: ConvertContext, doc: Any, out: Path, indexes: list[int],
                    opts: dict[str, Any]) -> list[str]:
        """Build a Word document from ``get_text("dict")``: headings, paragraphs and pictures."""
        import docx
        from docx.shared import Inches

        body_size = self._body_size(doc, indexes)
        headings = bool(opts.get("headings", True))
        keep_images = bool(opts.get("keep_images", True))
        document = docx.Document()
        total = len(indexes)
        found_text = False
        for position, index in enumerate(indexes):
            ctx.check_cancel()
            page = doc[index]
            page_width = float(page.rect.width) or 1.0
            for block in page.get_text("dict").get("blocks", ()):
                if block.get("type") == 1:
                    if keep_images:
                        share = float(block.get("width", 0)) / page_width
                        width = min(MAX_IMAGE_INCHES, max(0.5, MAX_IMAGE_INCHES * share))
                        self._add_picture(document, block, Inches(width))
                    continue
                for text, size, bold in self._block_lines(block):
                    found_text = True
                    level = self._heading_level(size, body_size) if headings else 0
                    if level:
                        document.add_heading(text, level=level)
                        continue
                    paragraph = document.add_paragraph()
                    run = paragraph.add_run(text)
                    run.bold = bold
            if position < total - 1:
                document.add_page_break()
            ctx.progress((position + 1) / (total + 1), msg("pdf.msg.page", page=index + 1, total=total))
        ctx.progress(total / (total + 1), msg("pdf.msg.saving"))
        try:
            document.save(paths.fs_path(out))
        except Exception as exc:
            raise errors.map_exception(exc) from exc
        return [] if found_text else ["pdf.warn.no_text_layer"]

    @staticmethod
    def _add_picture(document: Any, block: dict[str, Any], width: Any) -> None:
        data = block.get("image")
        if not data:
            return
        try:
            document.add_picture(io.BytesIO(data), width=width)
        except Exception as exc:                      # an exotic embedded codec is not worth failing for
            log.debug("cannot embed a %s image: %s", block.get("ext"), exc)


CONVERTERS: list[type[Converter]] = [PdfTextConverter]
