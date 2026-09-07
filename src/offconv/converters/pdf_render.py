"""PDF -> raster images and SVG (DESIGN 5.2 "Render").

Pages are rendered one by one with ``page.get_pixmap`` so that a 400-page document never needs
more than one page worth of pixels in memory; the only exception is the multipage TIFF target,
which has to hand every frame to Pillow at once.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from offconv import paths
from offconv.backends import mupdf, pillow
from offconv.converters.pdf_ops import (
    PDF_SOURCES,
    encrypted_input_warnings,
    msg,
    open_pdf,
    page_indexes,
)
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.options import OptionsSchema, make_spec

#: Raster targets rendered one file per page.
RASTER_TARGETS: tuple[tuple[str, str], ...] = (
    ("png", "pdf.label.png"), ("jpg", "pdf.label.jpg"), ("webp", "pdf.label.webp"),
    ("tiff", "pdf.label.tiff"), ("bmp", "pdf.label.bmp"),
)
#: ``op`` of the single-file multipage TIFF edge (the per-page TIFF edge is the ``op``-less one).
MULTIPAGE_OP = "multipage"
#: Pixmap channel count -> Pillow mode.
PIXMAP_MODES: dict[int, str] = {1: "L", 2: "LA", 3: "RGB", 4: "RGBA"}
#: Targets that can carry the transparent background of ``alpha``.
ALPHA_CAPABLE: frozenset[str] = frozenset({"png", "webp", "tiff"})

OPTIONS = OptionsSchema([
    make_spec("dpi", "int", mupdf.DEFAULT_DPI, min=72, max=600, unit="dpi"),
    make_spec("pages", "pages", ""),
    make_spec("grayscale", "bool", False),
    make_spec("alpha", "bool", False, label="pdf.opt.alpha", help="pdf.opt.alpha.help"),
    make_spec("quality", "int", 85, min=1, max=100),
    make_spec("background", "color", "#ffffff", group="advanced"),
    make_spec("tiff_compression", "choice", "lzw", group="advanced",
              label="pdf.opt.tiff_compression", help="pdf.opt.tiff_compression.help",
              choices=(("lzw", "pdf.opt.tiff_compression.lzw"),
                       ("deflate", "pdf.opt.tiff_compression.deflate"),
                       ("jpeg", "pdf.opt.tiff_compression.jpeg"),
                       ("none", "pdf.opt.tiff_compression.none"))),
    make_spec("password", "str", "", group="advanced"),
])


def _raster_capability(target: str, label: str) -> Capability:
    return Capability(PDF_SOURCES, target, requires=("pymupdf", "pillow"), arity=Arity.ONE_TO_MANY,
                      fidelity=Fidelity.NATIVE, lane="cpu", timeout_s=900, label=label)


class PdfRenderConverter(Converter):
    """Renders the pages of a PDF as images (DESIGN 5.2)."""

    id = "pdf_render"
    name = "pdf.conv.render"
    capabilities = (
        *(_raster_capability(target, label) for target, label in RASTER_TARGETS),
        Capability(PDF_SOURCES, "tiff", op=MULTIPAGE_OP, requires=("pymupdf", "pillow"),
                   arity=Arity.ONE_TO_ONE, fidelity=Fidelity.NATIVE, lane="cpu", timeout_s=900,
                   label="pdf.label.tiff_multipage"),
        Capability(PDF_SOURCES, "svg", requires=("pymupdf",), arity=Arity.ONE_TO_MANY,
                   fidelity=Fidelity.NATIVE, lane="cpu", timeout_s=900, label="pdf.label.svg"),
    )
    options = OPTIONS

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        doc = open_pdf(inputs[0], opts)
        try:
            indexes = page_indexes(doc, str(opts.get("pages") or ""))
            ctx.progress(0.0, msg("pdf.msg.page", page=1, total=len(indexes)))
            if target == "svg":
                outputs = self._render_svg(ctx, doc, indexes)
            elif op == MULTIPAGE_OP:
                return self._render_multipage(ctx, doc, indexes, opts)
            else:
                outputs = self._render_raster(ctx, doc, indexes, target, opts)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult(outputs, info={"pages": len(outputs)})

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        return encrypted_input_warnings(list(inputs), opts)

    # --------------------------------------------------------------- raster
    def _render_raster(self, ctx: ConvertContext, doc: Any, indexes: list[int], target: str,
                       opts: dict[str, Any]) -> list[Path]:
        outputs: list[Path] = []
        total = len(indexes)
        for position, index in enumerate(indexes):
            ctx.check_cancel()
            image = self._page_image(doc, index, target, opts)
            try:
                out = ctx.multi_output(position + 1, page=index + 1)
                pillow.save_image(image, out, target, self._save_options(opts))
            finally:
                image.close()
            outputs.append(out)
            ctx.progress((position + 1) / total, msg("pdf.msg.page", page=index + 1, total=total))
        return outputs

    def _render_multipage(self, ctx: ConvertContext, doc: Any, indexes: list[int],
                          opts: dict[str, Any]) -> ConvertResult:
        out = ctx.temp_output(ctx.planned_outputs[0])
        frames = []
        total = len(indexes)
        try:
            for position, index in enumerate(indexes):
                ctx.check_cancel()
                frames.append(self._page_image(doc, index, "tiff", opts))
                ctx.progress((position + 1) / (total + 1),
                             msg("pdf.msg.page", page=index + 1, total=total))
            ctx.progress(total / (total + 1), msg("pdf.msg.saving"))
            pillow.save_image(frames[0], out, "tiff", self._save_options(opts), save_all=True,
                              append_images=frames[1:])
        finally:
            for frame in frames:
                frame.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": total})

    def _page_image(self, doc: Any, index: int, target: str, opts: dict[str, Any]) -> Any:
        """Render one page and hand back a Pillow image in a mode *target* can store."""
        from PIL import Image

        pymupdf = mupdf.require()
        pillow.require()
        alpha = bool(opts.get("alpha")) and target in ALPHA_CAPABLE
        colorspace = pymupdf.csGRAY if bool(opts.get("grayscale")) else pymupdf.csRGB
        pixmap = doc[index].get_pixmap(dpi=int(opts.get("dpi") or mupdf.DEFAULT_DPI),
                                       colorspace=colorspace, alpha=alpha)
        mode = PIXMAP_MODES.get(pixmap.n, "RGB")
        image = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
        if target in pillow.RGB_ONLY_TARGETS and image.mode in ("LA", "RGBA"):
            flat = pillow.flatten_alpha(image, str(opts.get("background") or "#ffffff"))
            image.close()
            return flat
        return image

    @staticmethod
    def _save_options(opts: dict[str, Any]) -> dict[str, Any]:
        values = dict(opts)
        values.setdefault("keep_metadata", False)
        values["compression"] = str(opts.get("tiff_compression") or "lzw")
        return values

    # ------------------------------------------------------------------ svg
    @staticmethod
    def _render_svg(ctx: ConvertContext, doc: Any, indexes: list[int]) -> list[Path]:
        outputs: list[Path] = []
        total = len(indexes)
        for position, index in enumerate(indexes):
            ctx.check_cancel()
            svg = doc[index].get_svg_image(text_as_path=True)
            out = ctx.multi_output(position + 1, page=index + 1)
            Path(paths.fs_path(out)).write_text(svg, encoding="utf-8")
            outputs.append(out)
            ctx.progress((position + 1) / total, msg("pdf.msg.page", page=index + 1, total=total))
        return outputs


CONVERTERS: list[type[Converter]] = [PdfRenderConverter]
