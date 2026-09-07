"""Font converters (DESIGN 5.10): ttf / otf / woff / woff2 in any direction.

``woff`` and ``woff2`` are containers around the same sfnt tables, so those steps only
change the flavour (brotli does the WOFF2 compression).  ``ttf <-> otf`` really changes
the outline format: quadratic ``glyf`` curves are exactly representable as cubics
(TrueType -> CFF), and cu2qu approximates the other direction within a small error.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from offconv.converters.text_markup import data_spec, fs
from offconv.core import errors
from offconv.core.converter import (
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.options import OptionsSchema

log = logging.getLogger("offconv.converters.fonts")

FONT_FORMATS: tuple[str, ...] = ("ttf", "otf", "woff", "woff2")
#: Flavour written for each target (``None`` = plain sfnt).
FLAVOURS: dict[str, str | None] = {"ttf": None, "otf": None, "woff": "woff", "woff2": "woff2"}

#: Tables that only make sense for hinted TrueType outlines.
HINTING_TABLES: tuple[str, ...] = ("cvt ", "fpgm", "prep", "gasp", "hdmx", "LTSH", "VDMX")
#: TrueType-only tables removed when the outlines become CFF.
TRUETYPE_TABLES: tuple[str, ...] = ("glyf", "loca", *HINTING_TABLES)
#: CFF-only tables removed when the outlines become glyf.
CFF_TABLES: tuple[str, ...] = ("CFF ", "CFF2", "VORG")

_RANGE_RE = re.compile(r"^\s*(?:u\+)?([0-9a-f]{1,6})(?:\s*-\s*(?:u\+)?([0-9a-f]{1,6}))?\s*$", re.IGNORECASE)


def parse_unicode_ranges(spec: str) -> set[int]:
    """``"U+0041-005A, U+00C7"`` -> the set of code points it names."""
    points: set[int] = set()
    for part in str(spec or "").replace(";", ",").split(","):
        if not part.strip():
            continue
        match = _RANGE_RE.match(part)
        if match is None:
            raise errors.generic(detail=f"invalid unicode range: {part.strip()!r}")
        start = int(match.group(1), 16)
        end = int(match.group(2), 16) if match.group(2) else start
        if end < start or end > 0x10FFFF:
            raise errors.generic(detail=f"invalid unicode range: {part.strip()!r}")
        points.update(range(start, end + 1))
    return points


def open_font(path: Path) -> Any:
    """Open any of the four formats with fontTools (brotli handles woff2)."""
    from fontTools.ttLib import TTFont, TTLibError

    try:
        return TTFont(str(fs(path)))
    except (TTLibError, OSError, ImportError) as exc:
        raise errors.unknown_format(f"{path}: not a readable font: {exc}") from exc


def has_cff(font: Any) -> bool:
    return "CFF " in font or "CFF2" in font


def to_cff(font: Any) -> Any:
    """Replace quadratic ``glyf`` outlines with an exact cubic CFF table (ttf -> otf)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen

    order = list(font.getGlyphOrder())
    glyph_set = font.getGlyphSet()
    metrics = font["hmtx"]
    charstrings: dict[str, Any] = {}
    for name in order:
        width = metrics[name][0] if name in metrics.metrics else 0
        pen = T2CharStringPen(width, glyph_set)
        glyph_set[name].draw(pen)
        charstrings[name] = pen.getCharString()
    names = font.get("name", None)
    ps_name = (names.getDebugName(6) if names else None) or "ConvertedFont"
    full_name = (names.getDebugName(4) if names else None) or ps_name
    builder = FontBuilder(font=font)
    builder.isTTF = False
    builder.setupCFF(ps_name, {"FullName": full_name}, charstrings, {})
    for tag in TRUETYPE_TABLES:
        if tag in font:
            del font[tag]
    font.sfntVersion = "OTTO"
    return font


def to_glyf(font: Any, max_err: float = 1.0) -> Any:
    """Replace CFF outlines with quadratic ``glyf`` outlines (otf -> ttf) via cu2qu."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.cu2quPen import Cu2QuPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    order = list(font.getGlyphOrder())
    glyph_set = font.getGlyphSet()
    upem = font["head"].unitsPerEm if "head" in font else 1000
    tolerance = max_err * upem / 1000.0
    glyphs: dict[str, Any] = {}
    for name in order:
        tt_pen = TTGlyphPen(glyph_set)
        glyph_set[name].draw(Cu2QuPen(tt_pen, tolerance))
        glyphs[name] = tt_pen.glyph()
    builder = FontBuilder(font=font)
    builder.isTTF = True
    builder.setupGlyf(glyphs)
    for tag in CFF_TABLES:
        if tag in font:
            del font[tag]
    font.sfntVersion = "\x00\x01\x00\x00"
    return font


def subset_font(font: Any, *, text: str = "", unicodes: set[int] | None = None,
                drop_hinting: bool = False) -> Any:
    """Keep only the requested glyphs (``text`` and/or ``unicodes``)."""
    from fontTools import subset

    options = subset.Options()
    options.hinting = not drop_hinting
    options.desubroutinize = False
    options.notdef_outline = True
    options.name_IDs = ["*"]
    options.name_legacy = True
    options.layout_features = ["*"]
    options.drop_tables += ["DSIG"]
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(text=text or "", unicodes=sorted(unicodes or set()))
    subsetter.subset(font)
    return font


def _drop_hinting_tables(font: Any) -> None:
    for tag in HINTING_TABLES:
        if tag in font:
            del font[tag]
    if "glyf" in font:
        for name in font.getGlyphOrder():
            glyph = font["glyf"][name]
            # the attribute has to stay: glyf.compile() reads it - empty the bytecode instead
            if hasattr(glyph, "program"):
                glyph.program.fromBytecode(b"")


class FontsConverter(Converter):
    """TrueType / OpenType / WOFF / WOFF2 conversion with optional subsetting."""

    id = "fonts"
    name = "data.conv.fonts"

    capabilities = tuple(
        Capability(frozenset(src for src in FONT_FORMATS if src != target), target,
                   fidelity=Fidelity.NATIVE, lane="cpu", timeout_s=300)
        for target in FONT_FORMATS
    )

    options = OptionsSchema([
        data_spec("subset_text", "str", ""),
        data_spec("unicode_ranges", "str", ""),
        data_spec("drop_hinting", "bool", False),
        data_spec("max_error", "float", 1.0, min=0.1, max=10.0, group="advanced"),
    ])

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        ctx.progress(0.1, "")
        font = open_font(source)
        warnings: list[str] = []
        try:
            text = str(opts.get("subset_text") or "")
            unicodes = parse_unicode_ranges(str(opts.get("unicode_ranges") or ""))
            drop_hinting = bool(opts.get("drop_hinting"))
            if text or unicodes:
                font = subset_font(font, text=text, unicodes=unicodes, drop_hinting=drop_hinting)
            elif drop_hinting:
                _drop_hinting_tables(font)
            ctx.check_cancel()
            ctx.progress(0.5, "")
            if target == "otf" and not has_cff(font):
                font = to_cff(font)
            elif target == "ttf" and has_cff(font):
                font = to_glyf(font, float(opts.get("max_error", 1.0)))
            font.flavor = FLAVOURS[target]
            out = Path(ctx.temp_output(ctx.planned_outputs[0]))
            try:
                font.save(str(fs(out)))
            except ImportError as exc:                # brotli is a hard dependency of woff2
                raise errors.generic(detail=f"the woff2 encoder is unavailable: {exc}") from exc
            except Exception as exc:
                raise errors.map_exception(exc) from exc
            glyphs = len(font.getGlyphOrder())
        finally:
            font.close()
        ctx.progress(1.0, "")
        return ConvertResult([out], warnings=warnings, info={"glyphs": glyphs, "target": target})


CONVERTERS: list[type[Converter]] = [FontsConverter]
