"""Audio conversion (DESIGN 5.4): every audio container plus the audio track of any video.

One ffmpeg invocation per job: ``-map 0:a:0`` selects the first audio stream, the filter chain
carries volume / loudness / speed / fades and the encoder is chosen from the target format.
Loudness normalisation is the single-pass ``loudnorm`` filter; the two-pass measure-then-encode
variant is v2.1.  Metadata (and the cover art of an audio file) survives when ``keep_metadata``
is on and the target container can carry it.

The shared ffmpeg helpers live in :mod:`offconv.converters.media_video` - the group's base module.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv.backends import ffmpeg
from offconv.converters.media_video import (
    VIDEO_SOURCES,
    probe,
    run_stage,
    trim_span,
)
from offconv.converters.media_video import discard_outputs as _discard_outputs
from offconv.core import errors
from offconv.core.converter import Capability, Converter, ConvertResult
from offconv.core.options import OptionsSchema, make_spec
from offconv.i18n import t

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.backends.ffmpeg import MediaInfo
    from offconv.core.converter import ConvertContext

# --------------------------------------------------------------------------- #
# i18n keys (see the note in media_video.py on why these are constants)
# --------------------------------------------------------------------------- #
NAME_AUDIO = "media.conv.audio"
LABEL_AUDIO = "media.label.audio"

MSG_ENCODING_AUDIO = "media.msg.encoding_audio"

ERR_NO_AUDIO = "media.err.no_audio_stream"
ERR_NO_AUDIO_HINT = "media.err.no_audio_stream_hint"

WARN_VBR_UNSUPPORTED = "media.warn.vbr_unsupported"
WARN_COVER_DROPPED = "media.warn.cover_dropped"

# --------------------------------------------------------------------------- #
# Formats
# --------------------------------------------------------------------------- #
#: Audio containers ffmpeg reads (DESIGN 5.4 "Sources").
AUDIO_SOURCES: frozenset[str] = frozenset({
    "mp3", "wav", "flac", "aac", "m4a", "alac", "ogg", "opus", "wma", "aiff", "amr", "wv", "ape",
    "mka", "ac3", "dts", "caf",
})
#: Everything this converter accepts: audio files and the audio track of any video (a GIF has none).
SOURCES: frozenset[str] = AUDIO_SOURCES | (VIDEO_SOURCES - {"gif"})

#: target format -> (encoder, extra output arguments)
TARGET_ENCODERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "mp3": ("libmp3lame", ()),
    "m4a": ("aac", ()),
    "aac": ("aac", ("-f", "adts")),
    "flac": ("flac", ()),
    "wav": ("pcm_s16le", ()),
    "ogg": ("libvorbis", ()),
    "opus": ("libopus", ()),
    "wma": ("wmav2", ()),
    "aiff": ("pcm_s16be", ()),
    "alac": ("alac", ()),
    "ac3": ("ac3", ()),
}
#: Targets that carry no bitrate (lossless / PCM).
LOSSLESS_TARGETS: frozenset[str] = frozenset({"wav", "flac", "aiff", "alac"})
#: Encoders with a real quality-based VBR mode.
VBR_ENCODERS: frozenset[str] = frozenset({"libmp3lame", "libvorbis"})
#: Targets whose container can carry the cover art of the source.
COVER_TARGETS: frozenset[str] = frozenset({"mp3", "m4a", "flac", "alac"})

#: ``loudnorm`` defaults (EBU R128, streaming-friendly).
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
MIN_ATEMPO = 0.5
MAX_ATEMPO = 2.0

# --------------------------------------------------------------------------- #
# Options
# --------------------------------------------------------------------------- #
SAMPLE_RATE_CHOICES: tuple[tuple[Any, str], ...] = (
    (0, "media.opt.sample_rate.keep"), (22050, "media.opt.sample_rate.22050"),
    (44100, "media.opt.sample_rate.44100"), (48000, "media.opt.sample_rate.48000"),
    (96000, "media.opt.sample_rate.96000"),
)
CHANNEL_CHOICES: tuple[tuple[Any, str], ...] = (
    ("keep", "opt.channels.keep"), ("mono", "opt.channels.mono"), ("stereo", "opt.channels.stereo"),
)
BIT_DEPTH_CHOICES: tuple[tuple[Any, str], ...] = (
    (16, "media.opt.bit_depth.16"), (24, "media.opt.bit_depth.24"),
)

AUDIO_OPTIONS = OptionsSchema([
    make_spec("mode", "choice", "bitrate",
              choices=(("bitrate", "opt.mode.bitrate"), ("vbr", "media.opt.mode.vbr"))),
    make_spec("bitrate_kbps", "int", 192, min=32, max=640, unit="kbps", visible_if={"mode": "bitrate"}),
    make_spec("quality", "int", 75, min=1, max=100, visible_if={"mode": "vbr"}),
    make_spec("sample_rate", "choice", 0, choices=SAMPLE_RATE_CHOICES, unit="Hz"),
    make_spec("channels", "choice", "keep", choices=CHANNEL_CHOICES),
    make_spec("normalize", "bool", False),
    # ---- advanced ----------------------------------------------------------
    make_spec("bit_depth", "choice", 16, choices=BIT_DEPTH_CHOICES, group="advanced",
              label="media.opt.bit_depth", help="media.opt.bit_depth.help"),
    make_spec("trim_start", "float", 0.0, min=0.0, max=360000.0, unit="s", group="advanced"),
    make_spec("trim_end", "float", 0.0, min=0.0, max=360000.0, unit="s", group="advanced"),
    make_spec("fade_in", "float", 0.0, min=0.0, max=60.0, unit="s", group="advanced",
              label="media.opt.fade_in", help="media.opt.fade_in.help"),
    make_spec("fade_out", "float", 0.0, min=0.0, max=60.0, unit="s", group="advanced",
              label="media.opt.fade_out", help="media.opt.fade_out.help"),
    make_spec("volume", "float", 0.0, min=-30.0, max=30.0, unit="dB", group="advanced",
              label="media.opt.volume", help="media.opt.volume.help"),
    make_spec("speed", "float", 1.0, min=0.25, max=4.0, group="advanced",
              label="media.opt.speed", help="media.opt.speed.help"),
    make_spec("keep_metadata", "bool", True, group="advanced"),
])


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def atempo_filters(speed: float) -> list[str]:
    """``atempo`` only accepts 0.5-2.0, so a bigger change is split over several stages."""
    filters: list[str] = []
    remaining = float(speed)
    guard = 0
    while abs(remaining - 1.0) > 1e-6 and guard < 8:
        guard += 1
        if remaining > MAX_ATEMPO:
            filters.append(f"atempo={MAX_ATEMPO:g}")
            remaining /= MAX_ATEMPO
        elif remaining < MIN_ATEMPO:
            filters.append(f"atempo={MIN_ATEMPO:g}")
            remaining /= MIN_ATEMPO
        else:
            filters.append(f"atempo={remaining:.6g}")
            remaining = 1.0
    return filters


def audio_filters(opts: dict[str, Any], duration: float) -> list[str]:
    """volume -> loudnorm -> speed -> fades, computed against the *output* duration."""
    chain: list[str] = []
    volume = float(opts.get("volume") or 0.0)
    if abs(volume) > 1e-6:
        chain.append(f"volume={volume:.6g}dB")
    if opts.get("normalize"):
        chain.append(LOUDNORM)
    speed = float(opts.get("speed") or 1.0)
    chain += atempo_filters(speed)
    out_duration = duration / speed if speed > 0 else duration
    fade_in = float(opts.get("fade_in") or 0.0)
    if fade_in > 0:
        chain.append(f"afade=t=in:st=0:d={fade_in:.6g}")
    fade_out = float(opts.get("fade_out") or 0.0)
    if fade_out > 0 and out_duration > 0:
        start = max(0.0, out_duration - fade_out)
        chain.append(f"afade=t=out:st={start:.6g}:d={fade_out:.6g}")
    return chain


def channel_count(value: Any) -> int | None:
    """``"mono"`` -> 1, ``"stereo"`` -> 2, anything else -> ``None`` (keep the source layout)."""
    text = str(value or "keep").lower()
    if text in ("mono", "1"):
        return 1
    if text in ("stereo", "2"):
        return 2
    return None


def encoder_for(target: str, opts: dict[str, Any]) -> tuple[str, list[str]]:
    """``(encoder, extra arguments)`` for *target*, honouring the WAV/AIFF bit depth."""
    encoder, extra = TARGET_ENCODERS[target]
    depth = int(opts.get("bit_depth") or 16)
    if target == "wav" and depth == 24:
        encoder = "pcm_s24le"
    elif target == "aiff" and depth == 24:
        encoder = "pcm_s24be"
    return encoder, list(extra)


# --------------------------------------------------------------------------- #
# Converter
# --------------------------------------------------------------------------- #

class MediaAudioConverter(Converter):
    """Audio transcoding for every source ffmpeg can decode (DESIGN 5.4)."""

    id = "media_audio"
    name = NAME_AUDIO
    options = AUDIO_OPTIONS

    capabilities = (
        # ``wav`` is a hub format (Section 4.5), so this edge may open a chain.
        Capability(SOURCES, "wav", requires=("ffmpeg",), lane="media", timeout_s=None, hub=True,
                   label=LABEL_AUDIO),
        *(Capability(SOURCES, target, requires=("ffmpeg",), lane="media", timeout_s=None,
                     label=LABEL_AUDIO)
          for target in TARGET_ENCODERS if target != "wav"),
    )

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        opts = self.options.validate(opts)
        ffmpeg.require(ctx.settings)
        src = Path(inputs[0])
        try:
            return self._transcode(ctx, src, target, opts)
        except Exception:
            _discard_outputs(ctx)
            raise

    # ---------------------------------------------------------------- helpers
    def _transcode(self, ctx: ConvertContext, src: Path, target: str,
                   opts: dict[str, Any]) -> ConvertResult:
        info: MediaInfo = probe(ctx, src)
        if not info.has_audio:
            raise errors.ConversionError(t(ERR_NO_AUDIO), hint=t(ERR_NO_AUDIO_HINT), kind="input",
                                         code="ffmpeg_invalid_media", detail=str(src))
        out = ctx.temp_output(ctx.planned_outputs[0])
        ss, to, duration = trim_span(opts, info.duration)
        encoder, extra = encoder_for(target, opts)
        warnings: list[str] = []
        speed = float(opts["speed"])

        bitrate: int | None = None
        quality: float | None = None
        if target not in LOSSLESS_TARGETS:
            if str(opts["mode"]) == "vbr" and encoder in VBR_ENCODERS:
                quality = self._vbr_quality(encoder, int(opts["quality"]))
            else:
                if str(opts["mode"]) == "vbr":
                    warnings.append(WARN_VBR_UNSUPPORTED)
                bitrate = int(opts["bitrate_kbps"])

        keep_cover = (bool(opts["keep_metadata"]) and info.has_cover_art and not info.has_video
                      and target in COVER_TARGETS)
        if info.has_cover_art and not info.has_video and target not in COVER_TARGETS:
            warnings.append(WARN_COVER_DROPPED)

        cmd = ffmpeg.Cmd().input(src, ss=ss, to=to).map("0:a:0")
        if keep_cover:
            cmd.map("0:v:0?")
            cmd.video("copy", extra=["-disposition:v:0", "attached_pic"])
        else:
            cmd.no_video()
        cmd.audio(encoder, bitrate_kbps=bitrate, quality=quality,
                  ar=int(opts["sample_rate"]) or None, ac=channel_count(opts["channels"]),
                  filters=audio_filters(opts, duration), extra=extra)
        cmd.opts("-map_metadata", "0" if opts["keep_metadata"] else "-1")
        if target == "mp3" and opts["keep_metadata"]:
            cmd.opts("-id3v2_version", "3", "-write_id3v1", "1")
        cmd.out(out)

        run_stage(ctx, cmd, (duration / speed) if speed > 0 else duration, message=t(MSG_ENCODING_AUDIO))
        return ConvertResult([out], warnings=warnings,
                             info={"duration": duration, "codec": encoder, "target": target})

    @staticmethod
    def _vbr_quality(encoder: str, quality: int) -> float:
        """Map the shared 1-100 ``quality`` onto the encoder's own ``-q:a`` scale."""
        if encoder == "libmp3lame":                     # 0 = best, 9 = worst
            return round((100 - quality) * 9 / 100, 1)
        return round(quality * 10 / 100, 1)             # libvorbis: -1 .. 10, 10 = best


CONVERTERS: list[type[Converter]] = [MediaAudioConverter]
