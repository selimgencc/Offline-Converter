"""Subtitle conversion and extraction (DESIGN 5.6).

Two very different jobs share one converter:

* **convert** - ``pysubs2`` reads srt / vtt / ass / ssa / MicroDVD ``.sub`` / SAMI ``.smi`` / ttml and
  writes srt / vtt / ass / ssa / ttml.  The input encoding is detected (Turkish subtitles are very
  often ``cp1254``), the timing can be shifted, MicroDVD needs an fps and ASS override tags can be
  stripped.  Pure Python, no external tool, so this edge is always available.
* **extract** - ffmpeg copies each embedded *text* subtitle stream of an mkv/mp4/mov out into its own
  file (ONE_TO_MANY).  Bitmap subtitles (PGS, VobSub, DVB) are skipped: they would need OCR, which
  DESIGN 5.11 rules out.

The shared ffmpeg helpers live in :mod:`offconv.converters.media_video` - the group's base module.
"""
from __future__ import annotations

import codecs
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pysubs2

from offconv import paths
from offconv.backends import ffmpeg
from offconv.converters.media_video import discard_outputs as _discard_outputs
from offconv.converters.media_video import probe, run_stage, source_format
from offconv.core import errors
from offconv.core.converter import Arity, Capability, Converter, ConvertResult, Fidelity
from offconv.core.options import OptionsSchema, make_spec
from offconv.i18n import t

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.backends.ffmpeg import Stream
    from offconv.core.converter import ConvertContext

# --------------------------------------------------------------------------- #
# i18n keys (see the note in media_video.py on why these are constants)
# --------------------------------------------------------------------------- #
NAME_SUBTITLES = "media.conv.subtitles"
LABEL_CONVERT = "media.label.subtitle_convert"
LABEL_EXTRACT_SUBS = "media.label.subtitle_extract"

MSG_EXTRACTING_SUBS = "media.msg.extracting_subs"

ERR_NO_SUBTITLES = "media.err.no_subtitles"
ERR_NO_SUBTITLES_HINT = "media.err.no_subtitles_hint"
ERR_UNREADABLE = "media.err.subtitle_unreadable"
ERR_UNREADABLE_HINT = "media.err.subtitle_unreadable_hint"
ERR_EMPTY = "media.err.subtitle_empty"

WARN_ENCODING_LOSS = "media.warn.encoding_loss"
WARN_BITMAP_SUBTITLES = "media.warn.bitmap_subtitles"

# --------------------------------------------------------------------------- #
# Formats
# --------------------------------------------------------------------------- #
#: Subtitle files pysubs2 reads.
SUBTITLE_SOURCES: frozenset[str] = frozenset({"srt", "vtt", "ass", "ssa", "sub", "smi", "ttml"})
#: Subtitle files pysubs2 writes.
SUBTITLE_TARGETS: tuple[str, ...] = ("srt", "vtt", "ass", "ssa", "ttml")
#: Containers whose embedded text subtitles can be extracted.
CONTAINER_SOURCES: frozenset[str] = frozenset({"mkv", "mp4", "m4v", "mov", "webm", "ts"})
#: Targets of an extraction (what ffmpeg's text subtitle encoders can write).
EXTRACT_TARGETS: tuple[str, ...] = ("srt", "vtt", "ass")

#: offconv format id -> pysubs2 format identifier.
PYSUBS2_FORMATS: dict[str, str] = {
    "srt": "srt", "vtt": "vtt", "ass": "ass", "ssa": "ssa", "ttml": "ttml",
    "sub": "microdvd", "smi": "sami",
}
#: offconv format id -> ffmpeg subtitle encoder.
FFMPEG_SUBTITLE_ENCODERS: dict[str, str] = {"srt": "srt", "vtt": "webvtt", "ass": "ass"}
#: Embedded codecs that carry text (bitmap subtitles would need OCR and are skipped).
TEXT_SUBTITLE_CODECS: frozenset[str] = frozenset({
    "subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text", "microdvd", "sami", "ttml", "stl",
    "eia_608", "subviewer",
})

#: Sources whose readers emit filler lines (SAMI "&nbsp;" blocks, a MicroDVD frame-rate header).
LOSSY_SOURCES: frozenset[str] = frozenset({"smi", "sub"})

#: Fallback when charset detection fails - Turkish subtitles are overwhelmingly cp1254.
FALLBACK_ENCODING = "cp1254"
#: Single-byte Latin code pages that charset detection cannot tell apart on a short subtitle file.
#: This app is Turkish-first, so any of them is read as cp1254: it is identical to cp1252 except for
#: the six code points that carry the Turkish letters, which is exactly what a wrong guess destroys.
LATIN_CODE_PAGES: frozenset[str] = frozenset(codecs.lookup(name).name for name in (
    "cp1250", "cp1252", "cp1254", "iso8859_1", "iso8859_2", "iso8859_3", "iso8859_9",
    "iso8859_15", "latin_1", "mac_latin2", "mac_roman", "mac_turkish", "cp437", "cp850", "cp857",
))
DEFAULT_MICRODVD_FPS = 25.0
_MICRODVD_FPS_RE = re.compile(r"^\{\d+\}\{\d+\}(\d+(?:\.\d+)?)\s*$")

# --------------------------------------------------------------------------- #
# Options
# --------------------------------------------------------------------------- #
SUBTITLE_OPTIONS = OptionsSchema([
    make_spec("encoding", "encoding", "auto"),
    make_spec("encoding_out", "encoding", "utf-8",
              label="media.opt.encoding_out", help="media.opt.encoding_out.help"),
    make_spec("shift_ms", "int", 0, min=-3600000, max=3600000, unit="ms",
              label="media.opt.shift_ms", help="media.opt.shift_ms.help"),
    make_spec("fps", "float", 0.0, min=0.0, max=240.0, unit="fps"),
    make_spec("strip_styling", "bool", False,
              label="media.opt.strip_styling", help="media.opt.strip_styling.help"),
    # ---- advanced ----------------------------------------------------------
    make_spec("newline", "choice", "crlf", group="advanced",
              choices=(("crlf", "opt.newline.crlf"), ("lf", "opt.newline.lf"))),
    make_spec("stream", "int", -1, min=-1, max=63, group="advanced",
              label="media.opt.stream", help="media.opt.stream.help"),
])


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def detect_encoding(path: Path) -> str:
    """Guess the text encoding of a subtitle file (BOM, UTF-8, then charset-normalizer)."""
    data = Path(paths.fs_path(path)).read_bytes()
    if data.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        return "utf-8"
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
    except Exception:                                   # detection is best effort, never fatal
        best = None
    guess = best.encoding if best is not None else None
    try:
        guess = codecs.lookup(guess).name if guess else None
    except LookupError:
        guess = None
    if guess is None or guess in LATIN_CODE_PAGES:
        return FALLBACK_ENCODING
    return guess


def write_text(path: Path, text: str, encoding: str, newline: str) -> bool:
    """Write *text* with the requested encoding and line ending; ``True`` when characters were lost."""
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    if newline == "crlf":
        body = body.replace("\n", "\r\n")
    target = Path(paths.fs_path(path))
    try:
        target.write_text(body, encoding=encoding, newline="")
    except UnicodeEncodeError:
        target.write_bytes(body.encode(encoding, errors="replace"))
        return True
    return False


def microdvd_fps(path: Path, encoding: str) -> float | None:
    """The frame rate a MicroDVD file may declare in its first line (``{1}{1}25.0``)."""
    try:
        with Path(paths.fs_path(path)).open("r", encoding=encoding, errors="replace") as handle:
            first = handle.readline()
    except (OSError, LookupError, UnicodeError):
        return None
    match = _MICRODVD_FPS_RE.match(first.strip())
    return float(match.group(1)) if match else None


def text_streams(streams: list[Stream]) -> list[tuple[int, Stream]]:
    """``(index within the subtitle streams, stream)`` for every text-based subtitle track."""
    return [(i, s) for i, s in enumerate(streams) if s.codec in TEXT_SUBTITLE_CODECS]


# --------------------------------------------------------------------------- #
# Converter
# --------------------------------------------------------------------------- #

class MediaSubtitlesConverter(Converter):
    """Subtitle conversion (pysubs2) and extraction of embedded text streams (ffmpeg)."""

    id = "media_subtitles"
    name = NAME_SUBTITLES
    options = SUBTITLE_OPTIONS

    capabilities = (
        *(Capability(SUBTITLE_SOURCES, target, lane="cpu", timeout_s=120, label=LABEL_CONVERT)
          for target in SUBTITLE_TARGETS),
        *(Capability(CONTAINER_SOURCES, target, requires=("ffmpeg",), lane="media", timeout_s=None,
                     arity=Arity.ONE_TO_MANY, fidelity=Fidelity.GOOD, label=LABEL_EXTRACT_SUBS)
          for target in EXTRACT_TARGETS),
    )

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        opts = self.options.validate(opts)
        src = Path(inputs[0])
        try:
            if source_format(src) in CONTAINER_SOURCES:
                return self._extract(ctx, src, target, opts)
            return self._convert_file(ctx, src, target, opts)
        except Exception:
            _discard_outputs(ctx)
            raise

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        """Warn when a container carries only bitmap subtitles (they cannot be extracted as text)."""
        if not inputs or source_format(Path(inputs[0])) not in CONTAINER_SOURCES:
            return []
        try:
            info = ffmpeg.probe_media(Path(inputs[0]))
        except errors.ConversionError:
            return []
        if info.subtitles and not text_streams(info.subtitles):
            return [WARN_BITMAP_SUBTITLES]
        return []

    # ------------------------------------------------------------- pysubs2
    def _convert_file(self, ctx: ConvertContext, src: Path, target: str,
                      opts: dict[str, Any]) -> ConvertResult:
        encoding = str(opts["encoding"])
        if encoding == "auto":
            encoding = detect_encoding(src)
        fps = float(opts["fps"]) or None
        source = source_format(src)
        ctx.progress(0.1)
        try:
            subs = self._load(src, encoding, PYSUBS2_FORMATS.get(source), fps)
        except (UnicodeDecodeError, LookupError, ValueError, OSError, pysubs2.Pysubs2Error) as exc:
            raise errors.ConversionError(t(ERR_UNREADABLE), hint=t(ERR_UNREADABLE_HINT), kind="input",
                                         code="generic", detail=f"{type(exc).__name__}: {exc}") from exc
        ctx.check_cancel()
        if source in LOSSY_SOURCES:
            # SAMI closes a caption with an empty "&nbsp;" block and a MicroDVD frame-rate header
            # survives as a zero-length line: neither of them is a subtitle.
            subs.events = [event for event in subs.events
                           if event.plaintext.strip() and event.end > event.start]
        if not subs.events:
            raise errors.ConversionError(t(ERR_EMPTY), kind="input", code="generic", detail=str(src))

        shift_ms = int(opts["shift_ms"])
        if shift_ms:
            subs.shift(ms=shift_ms)
        if opts["strip_styling"]:
            for event in subs.events:
                plain = event.plaintext
                event.plaintext = plain
        ctx.progress(0.6)

        out = ctx.temp_output(ctx.planned_outputs[0])
        try:
            body = subs.to_string(PYSUBS2_FORMATS[target], fps=fps or DEFAULT_MICRODVD_FPS)
        except pysubs2.Pysubs2Error as exc:
            raise errors.ConversionError(t(ERR_UNREADABLE), hint=t(ERR_UNREADABLE_HINT), kind="input",
                                         code="generic", detail=str(exc)) from exc
        lossy = write_text(out, body, str(opts["encoding_out"]), str(opts["newline"]))
        ctx.progress(1.0)
        return ConvertResult([out], warnings=[WARN_ENCODING_LOSS] if lossy else [],
                             info={"events": len(subs.events), "encoding_in": encoding})

    @staticmethod
    def _load(src: Path, encoding: str, fmt: str | None, fps: float | None) -> pysubs2.SSAFile:
        """Load with pysubs2; MicroDVD carries its own fps, so only fall back when it does not."""
        try:
            return pysubs2.load(paths.fs_path(src), encoding=encoding, format_=fmt, fps=fps)
        except pysubs2.UnknownFPSError:
            fallback = microdvd_fps(src, encoding) or DEFAULT_MICRODVD_FPS
            return pysubs2.load(paths.fs_path(src), encoding=encoding, format_=fmt, fps=fallback)

    # ------------------------------------------------------------ extraction
    def _extract(self, ctx: ConvertContext, src: Path, target: str,
                 opts: dict[str, Any]) -> ConvertResult:
        info = probe(ctx, src)
        selected = text_streams(list(info.subtitles))
        wanted = int(opts["stream"])
        if wanted >= 0:
            selected = [(i, s) for i, s in selected if i == wanted]
        if not selected:
            raise errors.ConversionError(t(ERR_NO_SUBTITLES), hint=t(ERR_NO_SUBTITLES_HINT), kind="input",
                                         code="generic", detail=str(src))
        encoder = FFMPEG_SUBTITLE_ENCODERS[target]
        outputs: list[Path] = []
        warnings: list[str] = []
        if len(info.subtitles) > len(text_streams(list(info.subtitles))):
            warnings.append(WARN_BITMAP_SUBTITLES)
        total = len(selected)
        for position, (index, stream) in enumerate(selected):
            ctx.check_cancel()
            out = ctx.multi_output(position + 1, page=position + 1)
            cmd = ffmpeg.Cmd().input(src).map(f"0:s:{index}").no_video().no_audio()
            cmd.opts("-c:s", encoder).out(out)
            run_stage(ctx, cmd, info.duration or None, lo=position / total, hi=(position + 1) / total,
                      message=t(MSG_EXTRACTING_SUBS))
            self._reencode(out, str(opts["encoding_out"]), str(opts["newline"]), warnings)
            outputs.append(out)
            ctx.log.debug("extracted subtitle stream %d (%s, %s)", index, stream.codec, stream.language)
        return ConvertResult(outputs, warnings=warnings, info={"streams": len(outputs)})

    @staticmethod
    def _reencode(path: Path, encoding: str, newline: str, warnings: list[str]) -> None:
        """ffmpeg writes UTF-8 with LF; rewrite when another encoding or line ending was asked for."""
        if encoding in ("utf-8", "auto") and newline == "lf":
            return
        file = Path(paths.fs_path(path))
        body = file.read_text(encoding="utf-8", errors="replace")
        if write_text(path, body, "utf-8" if encoding == "auto" else encoding, newline):
            warnings.append(WARN_ENCODING_LOSS)


CONVERTERS: list[type[Converter]] = [MediaSubtitlesConverter]
