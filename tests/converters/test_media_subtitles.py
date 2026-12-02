"""Tests for the ``media_subtitles`` converter (DESIGN 5.6, test plan 9.3 / 9.4).

The pysubs2 half needs no external tool and asserts on the produced text - including the Turkish
characters that make encoding bugs visible.  The extraction half muxes an MKV in-test from
``sample.mp4`` + ``sample.srt`` and pulls the subtitle stream back out with ffmpeg.
"""
from __future__ import annotations

import codecs
import subprocess
from pathlib import Path

import pytest

from offconv.converters import media_subtitles
from offconv.converters.media_subtitles import MediaSubtitlesConverter
from offconv.core.converter import Arity
from offconv.core.errors import ConversionError

CONVERTER = MediaSubtitlesConverter()

TURKISH_LINE = "Türkçe karakterler"
ASS_WITH_TAGS = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold,\
 Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow,\
 Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.50,0:00:02.00,Default,,0,0,0,,{\\i1}Merhaba dünya!{\\i0}
Dialogue: 0,0:00:02.50,0:00:04.00,Default,,0,0,0,,{\\pos(10,10)}Türkçe karakterler: şğüçöı
"""
SAMI_DOCUMENT = """<SAMI><BODY>
<SYNC Start=500><P Class=TRTR>Merhaba dünya!
<SYNC Start=2000><P Class=TRTR>&nbsp;
<SYNC Start=2500><P Class=TRTR>Türkçe karakterler: şğüçöı
<SYNC Start=4000><P Class=TRTR>&nbsp;
</BODY></SAMI>
"""


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(final) -> ConvertContext``; pass ``arity`` for the ONE_TO_MANY extraction."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken
    from offconv.core.naming import OutputPlan

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, arity: Arity = Arity.ONE_TO_ONE, extension: str = "",
              job_id: str = "MEDIASUB") -> ConvertContext:
        final = Path(final)
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        plan = None
        if arity is Arity.ONE_TO_MANY:
            plan = OutputPlan((final,), Arity.ONE_TO_MANY, directory=final,
                              file_template="{stem}_{index:03d}", extension=extension,
                              fields={"stem": final.name})
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress            # type: ignore[attr-defined]
    return _make


def convert(ctx, src: Path, target: str, **opts) -> Path:
    """Run one conversion and return the single produced file."""
    result = CONVERTER.convert(ctx, [Path(src)], target, None, opts)
    assert len(result.outputs) == 1
    return result.outputs[0]


def mux_mkv(video: Path, subtitle: Path, destination: Path) -> Path:
    """Build an MKV that carries *subtitle* as an embedded SubRip stream."""
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-i",
            str(subtitle), "-map", "0", "-map", "1", "-c", "copy", "-c:s", "srt", str(destination)]
    subprocess.run(args, check=True, capture_output=True, timeout=120)
    return destination


# --------------------------------------------------------------------------- #
# Capabilities and options (no external tool)
# --------------------------------------------------------------------------- #

def test_capabilities_cover_conversion_and_extraction() -> None:
    caps = CONVERTER.capabilities
    convert_caps = [c for c in caps if not c.requires]
    extract_caps = [c for c in caps if c.requires]
    assert {c.target for c in convert_caps} == {"srt", "vtt", "ass", "ssa", "ttml"}
    assert {c.target for c in extract_caps} == {"srt", "vtt", "ass"}
    assert convert_caps[0].sources == frozenset({"srt", "vtt", "ass", "ssa", "sub", "smi", "ttml"})
    for cap in convert_caps:
        assert cap.lane == "cpu" and cap.requires == () and cap.arity is Arity.ONE_TO_ONE
    for cap in extract_caps:
        assert cap.lane == "media" and cap.requires == ("ffmpeg",)
        assert cap.arity is Arity.ONE_TO_MANY and cap.timeout_s is None
        assert "mkv" in cap.sources and "mp4" in cap.sources and "mov" in cap.sources


def test_options_reuse_the_shared_vocabulary() -> None:
    schema = MediaSubtitlesConverter.options
    for key in ("encoding", "encoding_out", "shift_ms", "fps", "strip_styling", "newline", "stream"):
        assert key in schema, key
    defaults = schema.defaults()
    assert defaults["encoding"] == "auto"
    assert defaults["encoding_out"] == "utf-8"
    assert defaults["newline"] == "crlf"
    assert defaults["stream"] == -1
    schema.validate(defaults, strict=True)
    assert schema.validate({"encoding": "cp1254"})["encoding"] == "cp1254"


def test_the_srt_vtt_builtin_preset_matches_this_converter() -> None:
    from offconv.core.presets import load_builtin

    preset = next(p for p in load_builtin() if p.id == "srt-vtt")
    assert preset.target == "vtt" and preset.op is None
    _result, warnings = MediaSubtitlesConverter.options.check(preset.options["media_subtitles"])
    assert not warnings


# --------------------------------------------------------------------------- #
# Conversion (pysubs2)
# --------------------------------------------------------------------------- #

def test_srt_to_vtt_keeps_the_turkish_text(fixture, make_ctx, tmp_path) -> None:
    out = convert(make_ctx(tmp_path / "sub.vtt"), fixture("sample.srt"), "vtt")
    text = out.read_text(encoding="utf-8")
    assert text.startswith("WEBVTT")
    assert TURKISH_LINE in text
    assert "şğüçöı ŞĞÜÇÖİ" in text
    assert "00:00:00.500 --> 00:00:02.000" in text


def test_vtt_to_srt_round_trips(fixture, make_ctx, tmp_path) -> None:
    out = convert(make_ctx(tmp_path / "sub.srt"), fixture("sample.vtt"), "srt")
    text = out.read_text(encoding="utf-8")
    assert text.lstrip().startswith("1")
    assert "00:00:00,500 --> 00:00:02,000" in text
    assert TURKISH_LINE in text


def test_srt_to_ass_and_back(fixture, make_ctx, tmp_path) -> None:
    ass = convert(make_ctx(tmp_path / "sub.ass"), fixture("sample.srt"), "ass")
    body = ass.read_text(encoding="utf-8")
    assert "[Script Info]" in body and "[Events]" in body
    assert body.count("Dialogue:") == 3
    back = convert(make_ctx(tmp_path / "back.srt"), ass, "srt")
    assert TURKISH_LINE in back.read_text(encoding="utf-8")


def test_ass_to_ssa_and_ttml(fixture, make_ctx, tmp_path) -> None:
    ssa = convert(make_ctx(tmp_path / "sub.ssa"), fixture("sample.ass"), "ssa")
    assert "[Events]" in ssa.read_text(encoding="utf-8")
    ttml = convert(make_ctx(tmp_path / "sub.ttml"), fixture("sample.ass"), "ttml")
    body = ttml.read_text(encoding="utf-8")
    assert body.lstrip().startswith("<tt")
    assert "</tt>" in body


def test_a_cp1254_subtitle_is_detected_and_read(fixture, make_ctx, tmp_path) -> None:
    source = tmp_path / "turkish.srt"
    body = fixture("sample.srt").read_text(encoding="utf-8")
    source.write_bytes(body.encode("cp1254"))
    assert media_subtitles.detect_encoding(source) == "cp1254"
    auto = convert(make_ctx(tmp_path / "auto.vtt"), source, "vtt")          # encoding defaults to auto
    assert TURKISH_LINE in auto.read_text(encoding="utf-8")
    assert "şğüçöı ŞĞÜÇÖİ" in auto.read_text(encoding="utf-8")
    explicit = convert(make_ctx(tmp_path / "utf8.vtt"), source, "vtt", encoding="cp1254")
    assert explicit.read_text(encoding="utf-8") == auto.read_text(encoding="utf-8")


def test_a_utf8_subtitle_is_not_mistaken_for_a_code_page(fixture, tmp_path) -> None:
    assert media_subtitles.detect_encoding(fixture("sample.srt")) == "utf-8"
    with_bom = tmp_path / "bom.srt"
    with_bom.write_bytes(codecs.BOM_UTF8 + fixture("sample.srt").read_bytes())
    assert media_subtitles.detect_encoding(with_bom) == "utf-8-sig"


def test_the_output_encoding_is_honoured(fixture, make_ctx, tmp_path) -> None:
    out = convert(make_ctx(tmp_path / "cp.srt"), fixture("sample.srt"), "srt", encoding_out="cp1254")
    raw = out.read_bytes()
    with pytest.raises(UnicodeDecodeError):
        raw.decode("ascii")
    assert TURKISH_LINE in raw.decode("cp1254")


def test_line_endings_follow_the_newline_option(fixture, make_ctx, tmp_path) -> None:
    crlf = convert(make_ctx(tmp_path / "crlf.srt"), fixture("sample.srt"), "srt", newline="crlf")
    assert b"\r\n" in crlf.read_bytes()
    lf = convert(make_ctx(tmp_path / "lf.srt"), fixture("sample.srt"), "srt", newline="lf")
    assert b"\r\n" not in lf.read_bytes()
    assert b"\n" in lf.read_bytes()


def test_shifting_moves_every_line(fixture, make_ctx, tmp_path) -> None:
    out = convert(make_ctx(tmp_path / "shift.srt"), fixture("sample.srt"), "srt", shift_ms=1500)
    text = out.read_text(encoding="utf-8")
    assert "00:00:02,000 --> 00:00:03,500" in text          # 0.5 s + 1.5 s
    back = convert(make_ctx(tmp_path / "back.srt"), out, "srt", shift_ms=-1500)
    assert "00:00:00,500 --> 00:00:02,000" in back.read_text(encoding="utf-8")


def test_strip_styling_removes_the_override_tags(make_ctx, tmp_path) -> None:
    source = tmp_path / "styled.ass"
    source.write_text(ASS_WITH_TAGS, encoding="utf-8")
    kept = convert(make_ctx(tmp_path / "kept.ass"), source, "ass")
    assert "\\pos(10,10)" in kept.read_text(encoding="utf-8")
    stripped = convert(make_ctx(tmp_path / "plain.ass"), source, "ass", strip_styling=True)
    body = stripped.read_text(encoding="utf-8")
    assert "\\pos(" not in body and "\\i1" not in body
    assert "Merhaba dünya!" in body and "şğüçöı" in body


def test_a_microdvd_file_uses_its_own_frame_rate(fixture, make_ctx, tmp_path) -> None:
    import pysubs2

    subs = pysubs2.load(str(fixture("sample.srt")), encoding="utf-8", format_="srt")
    source = tmp_path / "movie.sub"
    source.write_text(subs.to_string("microdvd", fps=25.0), encoding="utf-8")
    out = convert(make_ctx(tmp_path / "movie.srt"), source, "srt")
    text = out.read_text(encoding="utf-8")
    assert TURKISH_LINE in text
    assert "25.0" not in text                               # the fps header is not a subtitle line
    assert "00:00:00,480 --> 00:00:02,000" in text or "00:00:00,500 --> 00:00:02,000" in text


def test_a_sami_file_is_read_and_its_blank_blocks_dropped(make_ctx, tmp_path) -> None:
    source = tmp_path / "movie.smi"
    source.write_text(SAMI_DOCUMENT, encoding="utf-8")
    out = convert(make_ctx(tmp_path / "movie.srt"), source, "srt")
    text = out.read_text(encoding="utf-8")
    assert "Merhaba dünya!" in text and "şğüçöı" in text
    assert text.count("-->") == 2                           # the two &nbsp; blocks are gone


def test_an_empty_subtitle_file_is_refused(make_ctx, tmp_path) -> None:
    source = tmp_path / "empty.srt"
    source.write_text("", encoding="utf-8")
    with pytest.raises(ConversionError) as excinfo:
        convert(make_ctx(tmp_path / "empty.vtt"), source, "vtt")
    assert excinfo.value.kind == "input"
    assert not (tmp_path / "empty.vtt").exists()


def test_a_broken_file_reports_a_readable_error(make_ctx, tmp_path) -> None:
    source = tmp_path / "broken.ass"
    source.write_bytes(b"\x00\x01\x02 this is not a subtitle \xff\xfe")
    with pytest.raises(ConversionError) as excinfo:
        convert(make_ctx(tmp_path / "broken.srt"), source, "srt")
    assert excinfo.value.kind == "input"
    assert excinfo.value.message


def test_progress_reaches_the_end_of_the_step(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "sub.vtt")
    convert(ctx, fixture("sample.srt"), "vtt")
    fractions = [f for f, _ in make_ctx.progress if f is not None]
    assert fractions and max(fractions) >= 0.9


# --------------------------------------------------------------------------- #
# Extraction (ffmpeg)
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_embedded_subtitles_are_extracted_from_an_mkv(fixture, make_ctx, tmp_path) -> None:
    muxed = mux_mkv(fixture("sample.mp4"), fixture("sample.srt"), tmp_path / "movie.mkv")
    ctx = make_ctx(tmp_path / "subs", arity=Arity.ONE_TO_MANY, extension=".srt")
    result = CONVERTER.convert(ctx, [muxed], "srt", None, {})
    assert len(result.outputs) == 1
    assert result.info["streams"] == 1
    text = result.outputs[0].read_text(encoding="utf-8")
    assert TURKISH_LINE in text
    assert "şğüçöı ŞĞÜÇÖİ" in text
    assert text.count("-->") == 3
    assert result.outputs[0].name.endswith("_001.srt")


@pytest.mark.ffmpeg
def test_a_missing_subtitle_stream_is_no_such_stream(fixture, make_ctx, tmp_path) -> None:
    muxed = mux_mkv(fixture("sample.mp4"), fixture("sample.srt"), tmp_path / "movie.mkv")
    ctx = make_ctx(tmp_path / "subs", arity=Arity.ONE_TO_MANY, extension=".srt")
    options = CONVERTER.options.validate({"stream": 5}, strict=False)
    with pytest.raises(ConversionError) as excinfo:
        CONVERTER.convert(ctx, [muxed], "srt", None, options)
    err = excinfo.value
    assert err.code == "no_such_stream" and err.kind == "input" and err.extra["option"] == "stream"


@pytest.mark.ffmpeg
def test_embedded_subtitles_can_be_extracted_as_webvtt(fixture, make_ctx, tmp_path) -> None:
    muxed = mux_mkv(fixture("sample.mp4"), fixture("sample.srt"), tmp_path / "movie.mkv")
    ctx = make_ctx(tmp_path / "subs", arity=Arity.ONE_TO_MANY, extension=".vtt")
    result = CONVERTER.convert(ctx, [muxed], "vtt", None, {})
    text = result.outputs[0].read_text(encoding="utf-8")
    assert text.startswith("WEBVTT")
    assert TURKISH_LINE in text


@pytest.mark.ffmpeg
def test_extraction_honours_the_output_encoding(fixture, make_ctx, tmp_path) -> None:
    muxed = mux_mkv(fixture("sample.mp4"), fixture("sample.srt"), tmp_path / "movie.mkv")
    ctx = make_ctx(tmp_path / "subs", arity=Arity.ONE_TO_MANY, extension=".srt")
    result = CONVERTER.convert(ctx, [muxed], "srt", None, {"encoding_out": "cp1254"})
    raw = result.outputs[0].read_bytes()
    assert TURKISH_LINE in raw.decode("cp1254")
    with pytest.raises(UnicodeDecodeError):
        raw.decode("ascii")


@pytest.mark.ffmpeg
def test_a_file_without_subtitles_is_refused(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "subs", arity=Arity.ONE_TO_MANY, extension=".srt")
    with pytest.raises(ConversionError) as excinfo:
        CONVERTER.convert(ctx, [fixture("sample.mkv")], "srt", None, {})
    assert excinfo.value.kind == "input"
    assert excinfo.value.hint


@pytest.mark.ffmpeg
def test_preflight_is_quiet_for_a_normal_container(fixture) -> None:
    assert CONVERTER.preflight([fixture("sample.mkv")], "srt", None, {}) == []
    assert CONVERTER.preflight([fixture("sample.srt")], "vtt", None, {}) == []
