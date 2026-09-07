"""PowerPoint COM converter: the presentation exports of DESIGN 5.1 (lane ``office.powerpoint``).

The heart of the application - a folder of lecture decks turned into PDFs - goes through here, so the
fast path matters: a plain "slides, print, everything" export is ``Presentation.SaveAs(path, 32)``,
which is measurably the quickest way PowerPoint writes a PDF.  Every other combination (handouts,
notes, outline, screen intent, framed slides, hidden slides, a slide range, colour, PDF/A) needs
``ExportAsFixedFormat`` with all fifteen positional arguments and - when a range is requested - a real
``PrintOptions.Ranges`` object; passing a tuple or a string there is rejected by PowerPoint.

Slide images (``png`` / ``jpg``) are ONE_TO_MANY: one file per exported slide, written straight into
the job's output folder with :meth:`ConvertContext.multi_output`.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from offconv.backends import office
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import Arity, Capability, ConvertContext, Converter, ConvertResult, Fidelity
from offconv.core.options import OptionSpec, OptionsSchema, parse_pages
from offconv.i18n import t

LANE = "office.powerpoint"
BACKEND = "office.powerpoint"
STEP_TIMEOUT_S = 300

SOURCES: frozenset[str] = frozenset({"pptx", "pptm", "ppsx", "ppsm", "potx", "ppt", "pps", "pot", "odp"})

#: ``layout`` + ``handout_slides`` -> ``ppPrintOutput*`` (Section 4.10 constants).
HANDOUT_OUTPUTS: dict[int, int] = {
    1: office.PP.ppPrintOutputOneSlideHandouts,
    2: office.PP.ppPrintOutputTwoSlideHandouts,
    3: office.PP.ppPrintOutputThreeSlideHandouts,
    4: office.PP.ppPrintOutputFourSlideHandouts,
    6: office.PP.ppPrintOutputSixSlideHandouts,
    9: office.PP.ppPrintOutputNineSlideHandouts,
}
LAYOUT_OUTPUTS: dict[str, int] = {
    "slides": office.PP.ppPrintOutputSlides,
    "notes": office.PP.ppPrintOutputNotesPages,
    "outline": office.PP.ppPrintOutputOutline,
}
COLOR_TYPES: dict[str, int] = {
    "color": office.PP.ppPrintColor,
    "grayscale": office.PP.ppPrintBlackAndWhite,
    "bw": office.PP.ppPrintPureBlackAndWhite,
}
#: ``SaveAs`` file formats.
SAVE_FORMATS: dict[str, int] = {
    "pptx": office.PP.ppSaveAsOpenXMLPresentation,
    "ppt": office.PP.ppSaveAsPresentation,
    "ppsx": office.PP.ppSaveAsOpenXMLShow,
    "odp": office.PP.ppSaveAsOpenDocumentPresentation,
    "pdf": office.PP.ppSaveAsPDF,
    "xps": office.PP.ppSaveAsXPS,
}
SAVE_LABELS: dict[str, str] = {
    "pptx": "office.label.ppt_pptx",
    "ppt": "office.label.ppt_ppt",
    "ppsx": "office.label.ppt_ppsx",
    "odp": "office.label.ppt_odp",
}
FIXED_TYPES: dict[str, int] = {
    "pdf": office.PP.ppFixedFormatTypePDF,
    "xps": office.PP.ppFixedFormatTypeXPS,
}
IMAGE_FILTERS: dict[str, str] = {"png": "PNG", "jpg": "JPG"}

#: ``SlideShowTransition.Hidden`` is ``msoTrue`` on a hidden slide.
HIDDEN = office.MSO.msoTrue


def _tr(key: str, **kw: Any) -> str:
    """Translate a key of the ``office`` catalog fragment (see :mod:`offconv.converters.office_word`)."""
    return t(key, **kw)


def _capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = [
        Capability(SOURCES, "pdf", requires=(BACKEND,), fidelity=Fidelity.NATIVE, priority=10, lane=LANE,
                   hub=True, timeout_s=STEP_TIMEOUT_S, label="office.label.ppt_pdf"),
        Capability(SOURCES, "xps", requires=(BACKEND,), fidelity=Fidelity.NATIVE, priority=10, lane=LANE,
                   timeout_s=STEP_TIMEOUT_S, label="office.label.ppt_xps"),
    ]
    for target, label in SAVE_LABELS.items():
        caps.append(Capability(frozenset(SOURCES - {target}), target, requires=(BACKEND,),
                               fidelity=Fidelity.NATIVE, priority=10, lane=LANE, timeout_s=STEP_TIMEOUT_S,
                               label=label))
    for target in ("png", "jpg"):
        caps.append(Capability(SOURCES, target, requires=(BACKEND,), arity=Arity.ONE_TO_MANY,
                               fidelity=Fidelity.NATIVE, priority=10, lane=LANE, timeout_s=STEP_TIMEOUT_S,
                               label=f"office.label.ppt_{target}"))
    return tuple(caps)


class OfficePowerPointConverter(Converter):
    """PowerPoint family -> pdf / xps (slides, handouts, notes, outline), pptx / ppt / ppsx / odp, png / jpg."""

    id = "office_powerpoint"
    name = "office.conv.powerpoint"
    capabilities = _capabilities()
    options = OptionsSchema([
        OptionSpec("layout", "choice", "slides", label="office.opt.layout", help="office.opt.layout.help",
                   choices=(("slides", "office.opt.layout.slides"), ("handouts", "office.opt.layout.handouts"),
                            ("notes", "office.opt.layout.notes"), ("outline", "office.opt.layout.outline"))),
        OptionSpec("handout_slides", "choice", 6, label="office.opt.handout_slides",
                   help="office.opt.handout_slides.help", visible_if={"layout": "handouts"},
                   choices=tuple((n, f"office.opt.handout_slides.{n}") for n in sorted(HANDOUT_OUTPUTS))),
        OptionSpec("handout_order", "choice", "horizontal", label="office.opt.handout_order",
                   help="office.opt.handout_order.help", visible_if={"layout": "handouts"},
                   choices=(("horizontal", "office.opt.handout_order.horizontal"),
                            ("vertical", "office.opt.handout_order.vertical"))),
        OptionSpec("intent", "choice", "print", label="office.opt.intent", help="office.opt.intent.help",
                   choices=(("print", "office.opt.intent.print"), ("screen", "office.opt.intent.screen"))),
        OptionSpec("frame_slides", "bool", False, label="office.opt.frame_slides",
                   help="office.opt.frame_slides.help"),
        OptionSpec("hidden_slides", "bool", False, label="office.opt.hidden_slides",
                   help="office.opt.hidden_slides.help"),
        OptionSpec("pages", "pages", "", label="opt.pages", help="opt.pages.help"),
        OptionSpec("color", "choice", "color", label="office.opt.color", help="office.opt.color.help",
                   choices=(("color", "office.opt.color.color"), ("grayscale", "office.opt.color.grayscale"),
                            ("bw", "office.opt.color.bw")), group="advanced"),
        OptionSpec("doc_properties", "bool", True, label="office.opt.doc_properties",
                   help="office.opt.doc_properties.help", group="advanced"),
        OptionSpec("pdf_a", "bool", False, label="office.opt.pdf_a", help="office.opt.pdf_a.help",
                   group="advanced"),
        OptionSpec("width", "int", 0, label="opt.width", help="opt.width.help", min=0, max=10000, unit="px",
                   group="advanced"),
        OptionSpec("height", "int", 0, label="opt.height", help="opt.height.help", min=0, max=10000,
                   unit="px", group="advanced"),
    ])

    # ------------------------------------------------------------------ run
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        timeout = _timeout(ctx, STEP_TIMEOUT_S)
        app = ctx.office("powerpoint")
        ctx.check_cancel()
        ctx.progress(0.05)
        src = office.scratch_copy(ctx, source)
        warnings: list[str] = []

        presentation = app.open_presentation(src, timeout=timeout, cancel=ctx.cancel)
        try:
            ctx.check_cancel()
            count = int(app.call(lambda: presentation.Slides.Count, timeout=timeout, cancel=ctx.cancel))
            if count <= 0:
                raise errors.ConversionError(_tr("office.err.empty_document"),
                                             hint=_tr("office.err.empty_document_hint"), kind="input",
                                             code="generic", detail=str(source))
            ctx.progress(0.2)
            unhidden: list[int] = []
            if target in FIXED_TYPES and opts.get("hidden_slides"):
                # only a published PDF/XPS needs the slides unhidden; a SaveAs copy keeps them as they are
                unhidden = self._unhide(ctx, app, presentation, count, timeout)
            try:
                if target in IMAGE_FILTERS:
                    outputs, info = self._export_images(ctx, app, presentation, target, opts, count,
                                                        timeout, warnings)
                elif target in FIXED_TYPES:
                    outputs, info = self._export_fixed(ctx, app, presentation, target, opts, count, timeout,
                                                       warnings)
                else:
                    outputs, info = self._save_as(ctx, app, presentation, target, opts, timeout, warnings)
            finally:
                self._rehide(ctx, app, presentation, unhidden, timeout)
        finally:
            app.close_presentation(presentation)

        ctx.progress(1.0)
        info["slides"] = count
        return ConvertResult(outputs, warnings=warnings, info=info)

    # -------------------------------------------------------------- exports
    def _export_fixed(self, ctx: ConvertContext, app: Any, presentation: Any, target: str,
                      opts: dict[str, Any], count: int, timeout: float,
                      warnings: list[str]) -> tuple[list[Path], dict[str, Any]]:
        out = office.scratch_output(ctx, F.output_extension(target) or f".{target}")
        path = office.com_path(out)
        layout = str(opts.get("layout") or "slides")
        output_type = _output_type(layout, opts)
        first, last = self._slide_range(ctx, opts, count)
        # hidden slides are handled by convert() (they are unhidden in memory), so they do not
        # disqualify the fast path
        plain = (layout == "slides" and opts.get("intent", "print") == "print" and not opts.get("frame_slides")
                 and first is None and opts.get("color", "color") == "color"
                 and not opts.get("pdf_a") and bool(opts.get("doc_properties", True)))
        if plain:
            # Verified fast path: SaveAs(..., ppSaveAsPDF) with PowerPoint's own defaults.
            app.call(lambda: presentation.SaveAs(path, SAVE_FORMATS[target]), timeout=timeout,
                     cancel=ctx.cancel)
            ctx.progress(0.9)
            return ([out], {"layout": layout, "route_note": f"powerpoint.saveas.{target}"})

        intent = (office.PP.ppFixedFormatIntentScreen if opts.get("intent") == "screen"
                  else office.PP.ppFixedFormatIntentPrint)
        frame = office.MSO.msoTrue if opts.get("frame_slides") else office.MSO.msoFalse
        order = (office.PP.ppPrintHandoutVerticalFirst if opts.get("handout_order") == "vertical"
                 else office.PP.ppPrintHandoutHorizontalFirst)
        hidden = office.MSO.msoTrue if opts.get("hidden_slides") else office.MSO.msoFalse
        include_props = bool(opts.get("doc_properties", True))
        pdf_a = bool(opts.get("pdf_a"))
        fixed_type = FIXED_TYPES[target]
        if pdf_a and target != "pdf":
            warnings.append("office.warn.pdfa_ignored")
        color = COLOR_TYPES.get(str(opts.get("color") or "color"), office.PP.ppPrintColor)

        def run() -> None:
            presentation.PrintOptions.PrintColorType = color
            # The PrintRange slot only ever accepts a real ``Ranges`` object: ``None`` (and an empty
            # string) are rejected with DISP_E_TYPEMISMATCH, so the whole deck is passed as a range and
            # RangeType decides whether PowerPoint honours it.
            presentation.PrintOptions.Ranges.ClearAll()
            print_range = presentation.PrintOptions.Ranges.Add(first or 1, last or count)
            range_type = office.PP.ppPrintSlideRange if first is not None else office.PP.ppPrintAll
            # positional: Path, FixedFormatType, Intent, FrameSlides, HandoutOrder, OutputType,
            # PrintHiddenSlides, PrintRange, RangeType, SlideShowName, IncludeDocProperties, KeepIRM,
            # DocStructureTags, BitmapMissingFonts, UseISO19005_1
            presentation.ExportAsFixedFormat(path, fixed_type, intent, frame, order, output_type, hidden,
                                             print_range, range_type, "", include_props, True, True, True,
                                             pdf_a)

        app.call(run, timeout=timeout, cancel=ctx.cancel)
        ctx.progress(0.9)
        info: dict[str, Any] = {"layout": layout, "route_note": f"powerpoint.fixed.{target}"}
        if layout == "handouts":
            info["handout_slides"] = int(opts.get("handout_slides") or 6)
        if first is not None:
            info["slide_range"] = f"{first}-{last}"
        return ([out], info)

    def _export_images(self, ctx: ConvertContext, app: Any, presentation: Any, target: str,
                       opts: dict[str, Any], count: int, timeout: float,
                       warnings: list[str]) -> tuple[list[Path], dict[str, Any]]:
        """One image per slide (ONE_TO_MANY); the range and the hidden-slide filter are honoured."""
        if str(opts.get("layout") or "slides") != "slides":
            warnings.append("office.warn.handout_layout")
        numbers = self._slide_numbers(ctx, app, presentation, opts, count, timeout, warnings)
        image_filter = IMAGE_FILTERS[target]
        width = int(opts.get("width") or 0)
        height = int(opts.get("height") or 0)
        outputs: list[Path] = []
        total = len(numbers)
        for index, number in enumerate(numbers, start=1):
            ctx.check_cancel()
            out = ctx.multi_output(index, page=number, slide=number)
            target_path = office.com_path(out)

            def run(slide: int = number, dest: str = target_path) -> None:
                shape = presentation.Slides(slide)
                if width > 0 and height > 0:
                    shape.Export(dest, image_filter, width, height)
                elif width > 0:
                    shape.Export(dest, image_filter, width)
                else:
                    shape.Export(dest, image_filter)

            app.call(run, timeout=timeout, cancel=ctx.cancel)
            outputs.append(out)
            ctx.progress(0.2 + 0.75 * index / total, f"{index}/{total}")
        return (outputs, {"route_note": f"powerpoint.images.{target}", "exported": total})

    def _save_as(self, ctx: ConvertContext, app: Any, presentation: Any, target: str, opts: dict[str, Any],
                 timeout: float, warnings: list[str]) -> tuple[list[Path], dict[str, Any]]:
        out = office.scratch_output(ctx, F.output_extension(target) or f".{target}")
        path = office.com_path(out)
        file_format = SAVE_FORMATS[target]
        app.call(lambda: presentation.SaveAs(path, file_format), timeout=timeout, cancel=ctx.cancel)
        if opts.get("pdf_a"):
            warnings.append("office.warn.pdfa_ignored")
        ctx.progress(0.9)
        return ([out], {"route_note": f"powerpoint.saveas.{target}"})

    # -------------------------------------------------------- hidden slides
    def _unhide(self, ctx: ConvertContext, app: Any, presentation: Any, count: int,
                timeout: float) -> list[int]:
        """Clear the hidden flag in memory and return the slides that were changed.

        Verified on Office 16: ``PrintHiddenSlides`` has no effect on ``ExportAsFixedFormat`` (and
        ``SaveAs`` ignores hidden slides too), so the only way to publish a hidden slide is to unhide
        it before the export.  The presentation is never saved, and :meth:`_rehide` restores the flags
        for the case where the file is open in the user's own PowerPoint.
        """
        def run() -> list[int]:
            changed: list[int] = []
            for number in range(1, count + 1):
                transition = presentation.Slides(number).SlideShowTransition
                if int(transition.Hidden) == HIDDEN:
                    transition.Hidden = office.MSO.msoFalse
                    changed.append(number)
            return changed

        try:
            return list(app.call(run, timeout=timeout, cancel=ctx.cancel))
        except errors.ConversionError:
            raise
        except Exception as exc:            # an old format may not expose the transition
            ctx.log.debug("PowerPoint: cannot unhide the hidden slides: %s", exc)
            return []

    def _rehide(self, ctx: ConvertContext, app: Any, presentation: Any, numbers: list[int],
                timeout: float) -> None:
        if not numbers:
            return

        def run() -> None:
            for number in numbers:
                presentation.Slides(number).SlideShowTransition.Hidden = HIDDEN

        try:
            app.call(run, timeout=timeout, cancel=ctx.cancel)
        except Exception as exc:            # the export already happened; this is only politeness
            ctx.log.debug("PowerPoint: cannot restore the hidden slides: %s", exc)

    # --------------------------------------------------------------- ranges
    def _slide_range(self, ctx: ConvertContext, opts: dict[str, Any], count: int) -> tuple[int | None, int | None]:
        """``pages`` -> the ``(first, last)`` PowerPoint print range (``(None, None)`` = every slide)."""
        spec = str(opts.get("pages") or "").strip()
        if not spec:
            return (None, None)
        numbers = _parse_slides(spec, count)
        return (numbers[0], numbers[-1])

    def _slide_numbers(self, ctx: ConvertContext, app: Any, presentation: Any, opts: dict[str, Any],
                       count: int, timeout: float, warnings: list[str]) -> list[int]:
        """1-based slide numbers to export as images, after the range and hidden-slide filters."""
        spec = str(opts.get("pages") or "").strip()
        numbers = _parse_slides(spec, count) if spec else list(range(1, count + 1))
        if opts.get("hidden_slides"):
            return numbers
        visible: list[int] = []
        for number in numbers:
            ctx.check_cancel()
            try:
                hidden = int(app.call(lambda n=number: presentation.Slides(n).SlideShowTransition.Hidden,
                                      timeout=timeout, cancel=ctx.cancel))
            except errors.ConversionError:
                raise
            except Exception as exc:                    # an old format may not expose the transition
                ctx.log.debug("PowerPoint: cannot read the hidden flag of slide %s: %s", number, exc)
                hidden = 0
            if hidden == HIDDEN:
                continue
            visible.append(number)
        if not visible:
            raise errors.ConversionError(_tr("office.err.empty_document"),
                                         hint=_tr("office.err.empty_document_hint"), kind="input",
                                         code="generic", detail="every slide is hidden")
        if len(visible) != len(numbers):
            warnings.append("office.warn.hidden_slides_skipped")
        return visible

    # ------------------------------------------------------------ metadata
    def estimate(self, inputs: list[Path]) -> float:
        # slide decks carry their media inline, so size is a fair weight; keep a floor for tiny decks
        return max(super().estimate(inputs), 1.0)


def _output_type(layout: str, opts: dict[str, Any]) -> int:
    if layout == "handouts":
        per_page = int(opts.get("handout_slides") or 6)
        return HANDOUT_OUTPUTS.get(per_page, office.PP.ppPrintOutputSixSlideHandouts)
    return LAYOUT_OUTPUTS.get(layout, office.PP.ppPrintOutputSlides)


def _parse_slides(spec: str, count: int) -> list[int]:
    """A ``pages`` spec as 1-based slide numbers, validated against the deck."""
    try:
        return [index + 1 for index in parse_pages(spec, count)]
    except ValueError as exc:
        raise errors.ConversionError(_tr("office.err.slide_range", pages=spec),
                                     hint=_tr("office.err.slide_range_hint", count=count), detail=str(exc),
                                     kind="input", code="generic") from exc


def _timeout(ctx: ConvertContext, limit: float) -> float:
    budget = float(ctx.timeout_s) if ctx.timeout_s else float(limit)
    return min(budget, float(limit))


def handout_pages(slides: int, per_page: int) -> int:
    """Pages a handout export produces (used by the tests and by the progress estimate)."""
    return math.ceil(slides / max(1, per_page))


CONVERTERS = [OfficePowerPointConverter]
