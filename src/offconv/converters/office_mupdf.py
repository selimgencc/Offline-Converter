"""Office-free tier-3 fallback: Office documents -> PDF with PyMuPDF alone (DESIGN 5.1).

MuPDF renders OOXML documents itself, so ``docx`` / ``xlsx`` / ``pptx`` reach PDF on a machine with
no Microsoft Office at all.  The layout is approximate - this is the ``BASIC`` fidelity that makes
the "basic" badge appear in the target picker - but it keeps text selectable, Turkish characters
intact, and it is what turns the whole document family into a hub for the PDF-based chains
(``docx -> pdf -> png`` without Office).

Reflowable documents honour the page geometry: ``Document.layout(rect, fontsize)`` is applied before
``convert_to_pdf()``, which is why ``page_size`` / ``orientation`` / ``font_size`` work here at all.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from offconv import paths
from offconv.backends import mupdf
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import Capability, ConvertContext, Converter, ConvertResult, Fidelity
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.i18n import t

BACKEND = "pymupdf"
STEP_TIMEOUT_S = 600

#: OOXML containers MuPDF opens on its own (the legacy binary formats need Office).
SOURCES: frozenset[str] = frozenset({
    "docx", "docm", "dotx",
    "xlsx", "xlsm",
    "pptx", "pptm", "ppsx", "ppsm", "potx",
})

PAGE_SIZES: tuple[tuple[Any, str], ...] = (
    ("a4", "opt.page_size.a4"),
    ("letter", "opt.page_size.letter"),
    ("a5", "opt.page_size.a5"),
)


def _tr(key: str, **kw: Any) -> str:
    """Translate a key of the ``office`` catalog fragment (see :mod:`offconv.converters.office_word`)."""
    return t(key, **kw)


class OfficeMupdfConverter(Converter):
    """docx / xlsx / pptx -> pdf without Office (BASIC fidelity, below every COM route)."""

    id = "office_mupdf"
    name = "office.conv.mupdf"
    capabilities = (
        Capability(SOURCES, "pdf", requires=(BACKEND,), fidelity=Fidelity.BASIC, priority=0, lane="cpu",
                   hub=True, timeout_s=STEP_TIMEOUT_S, label="office.label.mupdf_pdf"),
    )
    options = OptionsSchema([
        OptionSpec("page_size", "choice", "a4", label="opt.page_size", help="opt.page_size.help",
                   choices=PAGE_SIZES),
        OptionSpec("orientation", "choice", "auto", label="opt.orientation", help="opt.orientation.help",
                   choices=(("auto", "opt.orientation.auto"), ("portrait", "opt.orientation.portrait"),
                            ("landscape", "opt.orientation.landscape"))),
        OptionSpec("font_size", "float", 11.0, label="office.opt.font_size", help="office.opt.font_size.help",
                   min=6, max=32, step=0.5, unit="pt"),
    ])

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        pymupdf = mupdf.require()
        source = Path(inputs[0])
        ctx.check_cancel()
        ctx.progress(0.05)
        document = mupdf.open_document(source)
        try:
            ctx.check_cancel()
            self._layout(ctx, document, opts)
            ctx.progress(0.4)
            data = document.convert_to_pdf()
        except errors.ConversionError:
            raise
        except Exception as exc:
            raise errors.map_exception(exc, BACKEND) from exc
        finally:
            document.close()

        ctx.check_cancel()
        ctx.progress(0.8)
        out = ctx.temp_output(ctx.planned_outputs[0]) if ctx.planned_outputs \
            else ctx.scratch(F.output_extension(target) or ".pdf")
        pdf = pymupdf.open("pdf", data)
        try:
            pages = int(pdf.page_count)
            if pages < 1:
                raise errors.ConversionError(_tr("office.err.empty_document"),
                                             hint=_tr("office.err.empty_document_hint"), kind="input",
                                             code="generic", detail=str(source))
            pdf.save(paths.fs_path(out), garbage=3, deflate=True)
        finally:
            pdf.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages, "route_note": "mupdf.office"})

    # ------------------------------------------------------------- helpers
    def _layout(self, ctx: ConvertContext, document: Any, opts: dict[str, Any]) -> None:
        """Reflow the document onto the requested paper before it is converted."""
        if not getattr(document, "is_reflowable", False):
            return
        rect = mupdf.paper_rect(str(opts.get("page_size") or mupdf.DEFAULT_PAGE_SIZE),
                                str(opts.get("orientation") or "auto"))
        font_size = float(opts.get("font_size") or 11.0)
        try:
            document.layout(rect=rect, fontsize=font_size)
        except Exception as exc:          # a non-reflowable variant simply keeps its own geometry
            ctx.log.debug("mupdf: layout(%s) failed: %s", rect, exc)


CONVERTERS = [OfficeMupdfConverter]
