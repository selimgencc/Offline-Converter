"""Font converter tests (DESIGN 5.10).

Every result is re-opened with fontTools: the flavour, the outline table, the glyph order and
the horizontal metrics have to match what went in.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fontTools.ttLib import TTFont

from offconv.converters import fonts as M
from offconv.converters.fonts import FontsConverter
from offconv.core import errors
from offconv.core.converter import Arity
from offconv.core.naming import OutputPlan

CONVERTER = FontsConverter()
TTF_SFNT = "\x00\x01\x00\x00"


@pytest.fixture
def font_ctx(app_settings, fake_backends, tmp_path):
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    def _make(final: Path, *, job_id: str = "FONTJOB1") -> ConvertContext:
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        plan = OutputPlan((final,), Arity.ONE_TO_ONE, extension=final.suffix)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=work, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan)

    return _make


def run(ctx, source, target, **opts) -> Path:
    values = CONVERTER.options.validate(opts, strict=True)
    result = CONVERTER.convert(ctx, [Path(source)], target, None, values)
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0
    return out


def metrics(path: Path) -> dict[str, tuple[int, int]]:
    font = TTFont(str(path))
    try:
        return {name: tuple(font["hmtx"][name]) for name in font.getGlyphOrder()}
    finally:
        font.close()


# --------------------------------------------------------------------------- #
# Container conversions
# --------------------------------------------------------------------------- #

def test_ttf_to_woff2_and_back_keeps_every_glyph(fixture, font_ctx, tmp_path):
    source = fixture("sample.ttf")
    original = TTFont(str(source))
    order = list(original.getGlyphOrder())
    original.close()
    assert order == [".notdef", "space", "A", "B", "O"]

    woff2 = run(font_ctx(tmp_path / "out.woff2"), source, "woff2")
    assert woff2.read_bytes()[:4] == b"wOF2"
    font = TTFont(str(woff2))
    assert font.flavor == "woff2"
    assert list(font.getGlyphOrder()) == order
    font.close()

    back = run(font_ctx(tmp_path / "back.ttf"), woff2, "ttf")
    font = TTFont(str(back))
    try:
        assert font.flavor is None and font.sfntVersion == TTF_SFNT
        assert list(font.getGlyphOrder()) == order
        assert "glyf" in font
    finally:
        font.close()
    assert metrics(back) == metrics(source)


def test_ttf_to_woff_and_back(fixture, font_ctx, tmp_path):
    source = fixture("sample.ttf")
    woff = run(font_ctx(tmp_path / "out.woff"), source, "woff")
    assert woff.read_bytes()[:4] == b"wOFF"
    back = run(font_ctx(tmp_path / "back.ttf"), woff, "ttf")
    assert metrics(back) == metrics(source)


def test_woff2_fixture_converts_to_ttf_and_woff(fixture, font_ctx, tmp_path):
    source = fixture("sample.woff2")
    ttf = run(font_ctx(tmp_path / "from_woff2.ttf"), source, "ttf")
    assert ttf.read_bytes()[:4] == b"\x00\x01\x00\x00"
    woff = run(font_ctx(tmp_path / "from_woff2.woff"), source, "woff")
    assert woff.read_bytes()[:4] == b"wOFF"
    assert len(metrics(ttf)) == 5


# --------------------------------------------------------------------------- #
# Outline conversions
# --------------------------------------------------------------------------- #

def test_ttf_to_otf_builds_cff_outlines(fixture, font_ctx, tmp_path):
    source = fixture("sample.ttf")
    otf = run(font_ctx(tmp_path / "out.otf"), source, "otf")
    assert otf.read_bytes()[:4] == b"OTTO"
    font = TTFont(str(otf))
    try:
        assert "CFF " in font and "glyf" not in font
        assert list(font.getGlyphOrder()) == [".notdef", "space", "A", "B", "O"]
    finally:
        font.close()
    assert metrics(otf) == metrics(source)


def test_otf_back_to_ttf_restores_glyf(fixture, font_ctx, tmp_path):
    source = fixture("sample.ttf")
    otf = run(font_ctx(tmp_path / "step.otf"), source, "otf")
    ttf = run(font_ctx(tmp_path / "step.ttf"), otf, "ttf")
    font = TTFont(str(ttf))
    try:
        assert "glyf" in font and "CFF " not in font
        assert font.sfntVersion == TTF_SFNT
        assert len(font.getGlyphOrder()) == 5
    finally:
        font.close()
    assert metrics(ttf) == metrics(source)


def test_otf_to_woff2_keeps_the_cff_outlines(fixture, font_ctx, tmp_path):
    otf = run(font_ctx(tmp_path / "step.otf"), fixture("sample.ttf"), "otf")
    woff2 = run(font_ctx(tmp_path / "cff.woff2"), otf, "woff2")
    font = TTFont(str(woff2))
    try:
        assert font.flavor == "woff2" and font.sfntVersion == "OTTO" and "CFF " in font
    finally:
        font.close()


# --------------------------------------------------------------------------- #
# Subsetting
# --------------------------------------------------------------------------- #

def test_subset_by_text(fixture, font_ctx, tmp_path):
    out = run(font_ctx(tmp_path / "subset.ttf"), fixture("sample.ttf"), "ttf", subset_text="AB")
    font = TTFont(str(out))
    try:
        assert set(font.getGlyphOrder()) == {".notdef", "A", "B"}
        assert set(font.getBestCmap()) == {0x41, 0x42}
    finally:
        font.close()


def test_subset_by_unicode_range(fixture, font_ctx, tmp_path):
    out = run(font_ctx(tmp_path / "range.woff2"), fixture("sample.ttf"), "woff2",
              unicode_ranges="U+004F, U+0041-0042")
    font = TTFont(str(out))
    try:
        assert set(font.getBestCmap()) == {0x41, 0x42, 0x4F}
    finally:
        font.close()


def test_drop_hinting_keeps_the_font_usable(fixture, font_ctx, tmp_path):
    out = run(font_ctx(tmp_path / "nohint.ttf"), fixture("sample.ttf"), "ttf", drop_hinting=True)
    font = TTFont(str(out))
    try:
        assert not any(tag in font for tag in M.HINTING_TABLES)
        assert len(font.getGlyphOrder()) == 5
    finally:
        font.close()


# --------------------------------------------------------------------------- #
# Units and guards
# --------------------------------------------------------------------------- #

def test_parse_unicode_ranges():
    assert M.parse_unicode_ranges("") == set()
    assert M.parse_unicode_ranges("U+0041") == {0x41}
    assert M.parse_unicode_ranges("u+0041-0043, 00C7") == {0x41, 0x42, 0x43, 0xC7}
    for bad in ("xyz", "U+0043-0041", "U+11FFFFF"):
        with pytest.raises(errors.ConversionError):
            M.parse_unicode_ranges(bad)


def test_a_non_font_input_is_rejected(fixture, font_ctx, tmp_path):
    with pytest.raises(errors.ConversionError) as info:
        run(font_ctx(tmp_path / "out.woff2"), fixture("sample.csv"), "woff2")
    assert info.value.kind == "input"


def test_capabilities_cover_every_direction():
    pairs = {(src, cap.target) for cap in FontsConverter.capabilities for src in cap.sources}
    formats = ("ttf", "otf", "woff", "woff2")
    assert pairs == {(a, b) for a in formats for b in formats if a != b}
    assert all(cap.requires == () for cap in FontsConverter.capabilities)
    CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)
