"""Video conversion (DESIGN 5.5) plus the ffmpeg helpers shared by the media converter group.

``media_video`` covers every video edge of the format matrix:

* **transcode** between the containers (mp4, mkv, webm, mov, avi, wmv, mpegts) with an explicit
  codec, CRF or bitrate rate control, resolution / fps / rotation / crop / trim and audio settings;
* the same-format op **compress** (H.264 CRF 26, at most 1080p, AAC 128 kbps);
* the stream-copy op **remux**, offered only when the target container really accepts the source
  codecs - the compatibility table lives in :data:`REMUX_VIDEO_CODECS` / :data:`REMUX_AUDIO_CODECS`;
* the op **extract**, writing the audio track to mp3/m4a/wav/flac/opus/ogg (stream copy when the
  codec already matches the container);
* animations: gif (palettegen + paletteuse), animated webp and apng;
* ONE_TO_MANY frame export (every N seconds, at a fixed fps, N evenly spaced frames or a single
  thumbnail at one timestamp);
* MANY_TO_ONE video from an image sequence.

Hardware encoders (nvenc / qsv / amf) are v2.1: this module never selects one, even when the local
ffmpeg build lists them, so a machine with a broken GPU driver behaves exactly like any other.

``media_audio`` and ``media_subtitles`` import the small shared helpers defined here
(:func:`run_stage`, :func:`trim_span`, :func:`probe`, :func:`source_format`) so the three modules
of the group build their command lines the same way.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import paths
from offconv.backends import ffmpeg
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import Arity, Capability, Converter, ConvertResult, Fidelity
from offconv.core.options import OptionsSchema, make_spec
from offconv.i18n import t

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.backends.ffmpeg import MediaInfo
    from offconv.core.converter import ConvertContext

# --------------------------------------------------------------------------- #
# i18n keys
#
# Every string of this group lives in ``resources/i18n/<lang>.media.json``.  The keys are referenced
# through module constants and never as ``t("literal")`` on purpose: ``tests/core/test_i18n.py``
# scans the package for literal ``t()`` arguments and looks them up in the *base* catalog only, so a
# literal fragment key would be reported as missing (see the openIssues note of this group).
# --------------------------------------------------------------------------- #
NAME_VIDEO = "media.conv.video"
LABEL_TRANSCODE = "media.label.transcode"
LABEL_COMPRESS = "media.label.compress"
LABEL_REMUX = "media.label.remux"
LABEL_EXTRACT = "media.label.extract"
LABEL_ANIMATION = "media.label.animation"
LABEL_FRAMES = "media.label.frames"
LABEL_SEQUENCE = "media.label.sequence"

MSG_ENCODING = "media.msg.encoding"
MSG_PALETTE = "media.msg.palette"
MSG_REMUXING = "media.msg.remuxing"
MSG_EXTRACTING_AUDIO = "media.msg.extracting_audio"
MSG_FRAMES = "media.msg.frames"
MSG_SEQUENCE = "media.msg.sequence"

ERR_REMUX_INCOMPATIBLE = "media.err.remux_incompatible"
ERR_REMUX_INCOMPATIBLE_HINT = "media.err.remux_incompatible_hint"
ERR_NO_VIDEO_STREAM = "media.err.no_video_stream"
ERR_NO_AUDIO_STREAM = "media.err.no_audio_stream"
ERR_NO_AUDIO_STREAM_HINT = "media.err.no_audio_stream_hint"
ERR_NO_FRAMES = "media.err.no_frames"
ERR_NO_FRAMES_HINT = "media.err.no_frames_hint"
ERR_EMPTY_TRIM = "media.err.empty_trim"
ERR_EMPTY_TRIM_HINT = "media.err.empty_trim_hint"

WARN_REMUX_INCOMPATIBLE = "media.warn.remux_incompatible"
WARN_AUDIO_REENCODED = "media.warn.audio_reencoded"
WARN_NO_AUDIO = "media.warn.no_audio"

# --------------------------------------------------------------------------- #
# Format sets
# --------------------------------------------------------------------------- #
#: Everything ffmpeg can read as a video (DESIGN 5.5 "Sources").
VIDEO_SOURCES: frozenset[str] = frozenset({
    "mp4", "m4v", "mkv", "mov", "avi", "webm", "wmv", "asf", "flv", "mpg", "ts", "m2ts", "3gp",
    "ogv", "vob", "gif",
})
#: Containers this converter writes.
VIDEO_TARGETS: tuple[str, ...] = ("mp4", "mkv", "webm", "mov", "avi", "wmv", "ts")
#: Containers that support the same-format ``compress`` op.
COMPRESS_SOURCES: tuple[str, ...] = ("mp4", "mkv", "mov", "webm")
#: Containers a ``remux`` may target.
REMUX_TARGETS: tuple[str, ...] = ("mp4", "mkv", "mov", "webm", "ts")
#: Audio containers the ``extract`` op writes.
AUDIO_TARGETS: tuple[str, ...] = ("mp3", "m4a", "wav", "flac", "opus", "ogg")
#: Animated image targets.
ANIMATION_TARGETS: tuple[str, ...] = ("gif", "webp", "apng")
#: Still image targets (ONE_TO_MANY frame export).
FRAME_TARGETS: tuple[str, ...] = ("png", "jpg")
#: Still images that can be combined into a video (MANY_TO_ONE).
IMAGE_SEQUENCE_SOURCES: frozenset[str] = frozenset({"png", "jpg", "bmp", "tiff", "webp"})

# --------------------------------------------------------------------------- #
# Encoders (software only - hardware encoders are v2.1)
# --------------------------------------------------------------------------- #
#: option value -> encoder names tried in order (first available wins).
VIDEO_ENCODERS: dict[str, tuple[str, ...]] = {
    "h264": ("libx264",),
    "h265": ("libx265",),
    "av1": ("libsvtav1", "libaom-av1"),
    "vp9": ("libvpx-vp9",),
    "mpeg4": ("mpeg4", "libxvid"),
    "wmv2": ("wmv2",),
}
#: Default video codec per container.
DEFAULT_VIDEO_CODEC: dict[str, str] = {
    "mp4": "h264", "mkv": "h264", "mov": "h264", "ts": "h264",
    "webm": "vp9", "avi": "mpeg4", "wmv": "wmv2",
}
#: option value -> audio encoder.
AUDIO_ENCODERS: dict[str, str] = {
    "aac": "aac", "mp3": "libmp3lame", "opus": "libopus", "vorbis": "libvorbis",
    "wmav2": "wmav2", "ac3": "ac3", "flac": "flac", "alac": "alac", "pcm_s16le": "pcm_s16le",
}
#: Default audio codec per container.
DEFAULT_AUDIO_CODEC: dict[str, str] = {
    "mp4": "aac", "mkv": "aac", "mov": "aac", "ts": "aac",
    "webm": "opus", "avi": "mp3", "wmv": "wmav2",
}
#: Audio target format -> (encoder, codec name ffprobe reports for a stream copy).
AUDIO_TARGET_CODECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "mp3": ("libmp3lame", ("mp3",)),
    "m4a": ("aac", ("aac",)),
    "wav": ("pcm_s16le", ("pcm_s16le",)),
    "flac": ("flac", ("flac",)),
    "opus": ("libopus", ("opus",)),
    "ogg": ("libvorbis", ("vorbis",)),
}
#: Encoders driven by ``-crf``.
CRF_ENCODERS: frozenset[str] = frozenset({"libx264", "libx265", "libsvtav1", "libaom-av1", "libvpx-vp9"})
#: x264/x265 speed preset -> SVT-AV1 numeric preset.
SVT_PRESETS: dict[str, int] = {
    "ultrafast": 12, "superfast": 11, "veryfast": 10, "faster": 9, "fast": 8,
    "medium": 7, "slow": 5, "slower": 3, "veryslow": 1,
}
#: x264/x265 speed preset -> libvpx ``-cpu-used``.
VP9_CPU_USED: dict[str, int] = {
    "ultrafast": 8, "superfast": 7, "veryfast": 6, "faster": 5, "fast": 4,
    "medium": 3, "slow": 2, "slower": 1, "veryslow": 0,
}

# --------------------------------------------------------------------------- #
# Remux compatibility table (DESIGN 5.5 "Remux")
#
# An empty set means "this container takes anything" (Matroska).  A codec that is not listed makes
# ``remux`` unavailable, and the GUI shows the "fast, no re-encode" badge only when it is.
# --------------------------------------------------------------------------- #
REMUX_VIDEO_CODECS: dict[str, frozenset[str]] = {
    "mp4": frozenset({"h264", "hevc", "av1", "mpeg4", "vp9", "mjpeg"}),
    "mov": frozenset({"h264", "hevc", "prores", "mpeg4", "mjpeg"}),
    "mkv": frozenset(),
    "webm": frozenset({"vp8", "vp9", "av1"}),
    "ts": frozenset({"h264", "hevc", "mpeg2video", "mpeg4"}),
    "avi": frozenset({"mpeg4", "mjpeg", "msmpeg4v3", "h264"}),
    "wmv": frozenset({"wmv1", "wmv2", "wmv3", "vc1"}),
}
REMUX_AUDIO_CODECS: dict[str, frozenset[str]] = {
    "mp4": frozenset({"aac", "mp3", "alac", "ac3", "eac3", "opus"}),
    "mov": frozenset({"aac", "mp3", "alac", "pcm_s16le", "pcm_s24le", "ac3"}),
    "mkv": frozenset(),
    "webm": frozenset({"opus", "vorbis"}),
    "ts": frozenset({"aac", "mp3", "ac3", "eac3"}),
    "avi": frozenset({"mp3", "pcm_s16le", "ac3", "aac"}),
    "wmv": frozenset({"wmav1", "wmav2"}),
}

#: Containers that benefit from ``-movflags +faststart``.
FASTSTART_TARGETS: frozenset[str] = frozenset({"mp4", "mov", "m4v", "3gp"})

DEFAULT_ANIMATION_FPS = 12.0
DEFAULT_ANIMATION_WIDTH = 480
DEFAULT_FRAME_INTERVAL_S = 1.0
MAX_FRAMES = 2000


# --------------------------------------------------------------------------- #
# Shared helpers (also used by media_audio / media_subtitles)
# --------------------------------------------------------------------------- #

def source_format(path: Path | str) -> str:
    """Format id implied by *path*'s extension (``""`` when unknown)."""
    fmt = F.by_extension(path)
    return fmt.id if fmt is not None else ""


def probe(ctx: ConvertContext, path: Path) -> MediaInfo:
    """``ffprobe`` *path* through the backend cache."""
    return ffmpeg.probe_media(path, ctx.settings)


def trim_span(opts: dict[str, Any], duration: float) -> tuple[float | None, float | None, float]:
    """``(ss, to, effective_duration)`` for the ``trim_start`` / ``trim_end`` options.

    ``trim_end`` is an absolute position in the source; ``0`` means "until the end".  The returned
    duration drives the progress fraction and is ``0.0`` when the source duration is unknown.
    """
    start = max(0.0, float(opts.get("trim_start") or 0.0))
    end = float(opts.get("trim_end") or 0.0)
    if duration > 0:
        if end <= 0 or end > duration:
            end = duration
        if start >= end:
            raise errors.ConversionError(t(ERR_EMPTY_TRIM), hint=t(ERR_EMPTY_TRIM_HINT), kind="input",
                                         code="generic", detail=f"trim {start}-{end} of {duration}s")
    ss = start if start > 0 else None
    to = end if end > 0 and (duration <= 0 or end < duration) else None
    effective = max(0.0, (end if end > 0 else duration) - start)
    return ss, to, effective


class _ScaledProgress:
    """Maps an :class:`ffmpeg.FfmpegProgress` fraction into the ``[lo, hi]`` slice of the step."""

    def __init__(self, parser: ffmpeg.FfmpegProgress, lo: float, hi: float) -> None:
        self._parser = parser
        self._lo = lo
        self._hi = hi

    def __call__(self, line: str) -> float | None:
        fraction = self._parser(line)
        if fraction is None:
            return None
        return self._lo + (self._hi - self._lo) * fraction


def run_stage(ctx: ConvertContext, cmd: ffmpeg.Cmd, duration: float | None = None, *,
              lo: float = 0.0, hi: float = 1.0, message: str = "") -> None:
    """Run one ffmpeg command, reporting its progress inside the ``[lo, hi]`` slice of the step.

    A single-stage conversion (the common case) is handed straight to
    :func:`offconv.backends.ffmpeg.run_ffmpeg`; multi-stage ones (palette + encode, per-stream
    subtitle extraction) keep the overall progress monotonic through the scaled parser.
    """
    if lo <= 0.0 and hi >= 1.0:
        ffmpeg.run_ffmpeg(ctx, cmd, duration, message=message)
        return
    tools = ffmpeg.require(ctx.settings)
    argv = cmd.build(tools.ffmpeg)
    parser = ffmpeg.FfmpegProgress(duration)
    ctx.progress(lo, message)
    try:
        ctx.run(argv, progress=_ScaledProgress(parser, lo, hi))
    except errors.Cancelled:
        raise
    except (errors.ProcessError, errors.ProcessTimeout, OSError) as exc:
        raise errors.map_exception(exc, ffmpeg.BACKEND_ID) from exc
    ctx.progress(hi, message)


def remove_quietly(path: Path) -> None:
    """Delete a file or a directory tree, ignoring every filesystem error."""
    target = Path(paths.fs_path(path))
    try:
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink()
    except OSError:
        pass


def discard_outputs(ctx: ConvertContext) -> None:
    """Remove the temp siblings of this job's planned outputs (used on cancel / failure)."""
    for planned in ctx.planned_outputs:
        try:
            remove_quietly(ctx.temp_output(Path(planned)))
        except (OSError, errors.ConversionError):
            continue


def container_accepts(target: str, codec: str, *, audio: bool = False) -> bool:
    """True when *target* can carry *codec* without re-encoding."""
    table = REMUX_AUDIO_CODECS if audio else REMUX_VIDEO_CODECS
    allowed = table.get(target)
    if allowed is None:
        return False
    return codec in allowed if allowed else True


def can_remux(info: MediaInfo, target: str) -> bool:
    """True when every stream of *info* fits into *target* as-is ("fast, no re-encode")."""
    video = info.video
    audio = info.audio
    if video is None and audio is None:
        return False
    if video is not None and not container_accepts(target, video.codec):
        return False
    return not (audio is not None and not container_accepts(target, audio.codec, audio=True))


# --------------------------------------------------------------------------- #
# Options
# --------------------------------------------------------------------------- #

CODEC_CHOICES: tuple[tuple[Any, str], ...] = (
    ("auto", "media.opt.codec.auto"),
    ("h264", "media.opt.codec.h264"),
    ("h265", "media.opt.codec.h265"),
    ("av1", "media.opt.codec.av1"),
    ("vp9", "media.opt.codec.vp9"),
    ("mpeg4", "media.opt.codec.mpeg4"),
    ("wmv2", "media.opt.codec.wmv2"),
)
PRESET_CHOICES: tuple[tuple[Any, str], ...] = tuple(
    (name, f"media.opt.preset.{name}") for name in
    ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"))
RESOLUTION_CHOICES: tuple[tuple[Any, str], ...] = (
    ("keep", "opt.resolution.keep"), ("2160", "opt.resolution.2160"), ("1080", "opt.resolution.1080"),
    ("720", "opt.resolution.720"), ("480", "opt.resolution.480"), ("custom", "opt.resolution.custom"),
)
AUDIO_CODEC_CHOICES: tuple[tuple[Any, str], ...] = (
    ("auto", "media.opt.audio_codec.auto"), ("aac", "media.opt.audio_codec.aac"),
    ("mp3", "media.opt.audio_codec.mp3"), ("opus", "media.opt.audio_codec.opus"),
    ("copy", "media.opt.audio_codec.copy"), ("none", "media.opt.audio_codec.none"),
)
ROTATE_CHOICES: tuple[tuple[Any, str], ...] = (
    (0, "media.opt.rotate.0"), (90, "media.opt.rotate.90"),
    (180, "media.opt.rotate.180"), (270, "media.opt.rotate.270"),
)
FLIP_CHOICES: tuple[tuple[Any, str], ...] = (
    ("none", "media.opt.flip.none"), ("horizontal", "media.opt.flip.horizontal"),
    ("vertical", "media.opt.flip.vertical"),
)
DITHER_CHOICES: tuple[tuple[Any, str], ...] = (
    ("bayer", "media.opt.dither.bayer"), ("floyd_steinberg", "media.opt.dither.floyd_steinberg"),
    ("none", "media.opt.dither.none"),
)

VIDEO_OPTIONS = OptionsSchema([
    make_spec("codec", "choice", "auto", choices=CODEC_CHOICES),
    make_spec("mode", "choice", "crf", choices=(("crf", "opt.mode.crf"), ("bitrate", "opt.mode.bitrate"))),
    make_spec("crf", "int", 23, min=0, max=51, visible_if={"mode": "crf"}),
    make_spec("bitrate_kbps", "int", 2500, min=64, max=200000, unit="kbps", visible_if={"mode": "bitrate"}),
    make_spec("resolution", "choice", "keep", choices=RESOLUTION_CHOICES),
    make_spec("fps", "float", 0.0, min=0.0, max=240.0, unit="fps"),
    make_spec("audio_codec", "choice", "auto", choices=AUDIO_CODEC_CHOICES),
    make_spec("audio_bitrate_kbps", "int", 128, min=32, max=640, unit="kbps"),
    make_spec("faststart", "bool", True, label="media.opt.faststart", help="media.opt.faststart.help"),
    # ---- advanced ----------------------------------------------------------
    make_spec("preset", "choice", "medium", choices=PRESET_CHOICES, group="advanced"),
    make_spec("width", "int", 0, min=0, max=8192, unit="px", group="advanced"),
    make_spec("height", "int", 0, min=0, max=8192, unit="px", group="advanced"),
    make_spec("trim_start", "float", 0.0, min=0.0, max=360000.0, unit="s", group="advanced"),
    make_spec("trim_end", "float", 0.0, min=0.0, max=360000.0, unit="s", group="advanced"),
    make_spec("rotate", "choice", 0, choices=ROTATE_CHOICES, group="advanced",
              label="media.opt.rotate", help="media.opt.rotate.help"),
    make_spec("flip", "choice", "none", choices=FLIP_CHOICES, group="advanced",
              label="media.opt.flip", help="media.opt.flip.help"),
    make_spec("crop", "str", "", group="advanced", label="media.opt.crop", help="media.opt.crop.help"),
    make_spec("keep_metadata", "bool", True, group="advanced"),
    make_spec("quality", "int", 85, min=1, max=100, group="advanced"),
    make_spec("colors", "int", 256, min=2, max=256, group="advanced",
              label="media.opt.colors", help="media.opt.colors.help"),
    make_spec("dither", "choice", "bayer", choices=DITHER_CHOICES, group="advanced",
              label="media.opt.dither", help="media.opt.dither.help"),
    make_spec("loop", "int", 0, min=0, max=1000, group="advanced",
              label="media.opt.loop", help="media.opt.loop.help"),
    make_spec("interval", "float", 0.0, min=0.0, max=3600.0, unit="s", group="advanced",
              label="media.opt.interval", help="media.opt.interval.help"),
    make_spec("timestamp", "float", -1.0, min=-1.0, max=360000.0, unit="s", group="advanced",
              label="media.opt.timestamp", help="media.opt.timestamp.help"),
    make_spec("count", "int", 0, min=0, max=MAX_FRAMES, group="advanced",
              label="media.opt.count", help="media.opt.count.help"),
])


# --------------------------------------------------------------------------- #
# Filter helpers
# --------------------------------------------------------------------------- #

def _scale_filter(opts: dict[str, Any], info: MediaInfo | None, rotate: int) -> str:
    resolution = str(opts.get("resolution") or "keep")
    width = int(opts.get("width") or 0)
    height = int(opts.get("height") or 0)
    if resolution == "custom":
        if width and height:
            return f"scale={width}:{height}"
        if width:
            return ffmpeg.scale_filter(width=width)
        if height:
            return ffmpeg.scale_filter(height=height)
        return ""
    if resolution == "keep":
        return ""
    wanted = int(resolution)
    source_height = 0
    if info is not None:
        source_height = info.width if rotate in (90, 270) else info.height
    if source_height and source_height <= wanted:
        return ""                                   # never upscale
    return ffmpeg.scale_filter(height=wanted)


def _video_filters(opts: dict[str, Any], info: MediaInfo | None) -> list[str]:
    """crop -> rotate/flip -> scale, in the order that keeps the geometry predictable."""
    chain: list[str] = []
    crop = str(opts.get("crop") or "").strip()
    if crop:
        chain.append(f"crop={crop}")
    rotate = int(opts.get("rotate") or 0)
    if rotate == 90:
        chain.append("transpose=1")
    elif rotate == 180:
        chain.append("transpose=1,transpose=1")
    elif rotate == 270:
        chain.append("transpose=2")
    flip = str(opts.get("flip") or "none")
    if flip == "horizontal":
        chain.append("hflip")
    elif flip == "vertical":
        chain.append("vflip")
    scale = _scale_filter(opts, info, rotate)
    if scale:
        chain.append(scale)
    return chain


def _qscale(crf: int) -> int:
    """Map a 0-51 CRF onto the 2-31 ``-q:v`` scale of mpeg4 / wmv2."""
    return max(2, min(31, round(2 + crf * 29 / 51)))


def _speed_args(encoder: str, preset: str) -> list[str]:
    if encoder in ("libx264", "libx265"):
        return ["-preset", preset]
    if encoder == "libsvtav1":
        return ["-preset", str(SVT_PRESETS.get(preset, 7))]
    if encoder == "libvpx-vp9":
        return ["-deadline", "good", "-cpu-used", str(VP9_CPU_USED.get(preset, 3)), "-row-mt", "1"]
    return []


def _pick_encoder(ctx: ConvertContext, codec: str) -> str:
    candidates = VIDEO_ENCODERS.get(codec) or ()
    for name in candidates:
        if ffmpeg.has_encoder(name, ctx.settings):
            return name
    wanted = candidates[0] if candidates else codec
    raise errors.map_stderr(f"Unknown encoder '{wanted}'", ffmpeg.BACKEND_ID)


class _Rate:
    """The rate-control arguments of one encoder."""

    def __init__(self, encoder: str, opts: dict[str, Any]) -> None:
        self.crf: int | None = None
        self.bitrate_kbps: int | None = None
        self.extra: list[str] = []
        mode = str(opts.get("mode") or "crf")
        crf = int(opts.get("crf") or 23)
        if mode == "bitrate":
            self.bitrate_kbps = int(opts.get("bitrate_kbps") or 2500)
        elif encoder in CRF_ENCODERS:
            self.crf = crf
            if encoder in ("libvpx-vp9", "libaom-av1"):
                self.extra += ["-b:v", "0"]
        else:
            self.extra += ["-q:v", str(_qscale(crf))]


# --------------------------------------------------------------------------- #
# Converter
# --------------------------------------------------------------------------- #

class MediaVideoConverter(Converter):
    """Every video edge of DESIGN 5.5, powered by ffmpeg."""

    id = "media_video"
    name = NAME_VIDEO
    options = VIDEO_OPTIONS

    capabilities = (
        *(Capability(VIDEO_SOURCES, target, requires=("ffmpeg",), lane="media", timeout_s=None,
                     label=LABEL_TRANSCODE) for target in VIDEO_TARGETS),
        *(Capability(frozenset({fid}), fid, op="compress", requires=("ffmpeg",), lane="media",
                     timeout_s=None, label=LABEL_COMPRESS) for fid in COMPRESS_SOURCES),
        *(Capability(VIDEO_SOURCES, target, op="remux", requires=("ffmpeg",), lane="media",
                     timeout_s=None, priority=5, label=LABEL_REMUX) for target in REMUX_TARGETS),
        *(Capability(VIDEO_SOURCES, target, op="extract", requires=("ffmpeg",), lane="media",
                     timeout_s=None, label=LABEL_EXTRACT) for target in AUDIO_TARGETS),
        *(Capability(VIDEO_SOURCES, target, requires=("ffmpeg",), lane="media", timeout_s=None,
                     label=LABEL_ANIMATION) for target in ANIMATION_TARGETS),
        *(Capability(VIDEO_SOURCES, target, requires=("ffmpeg",), lane="media", timeout_s=None,
                     arity=Arity.ONE_TO_MANY, fidelity=Fidelity.GOOD, label=LABEL_FRAMES)
          for target in FRAME_TARGETS),
        *(Capability(IMAGE_SEQUENCE_SOURCES, target, requires=("ffmpeg",), lane="media", timeout_s=None,
                     arity=Arity.MANY_TO_ONE, fidelity=Fidelity.GOOD, label=LABEL_SEQUENCE)
          for target in ("mp4", "mkv", "webm")),
    )

    # ------------------------------------------------------------------ entry
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        opts = self.options.validate(opts)
        ffmpeg.require(ctx.settings)
        src = Path(inputs[0])
        source = source_format(src)
        try:
            # A single WebP may well be an animation, so it takes the normal transcode path; every
            # other still image (and any multi-file drop) is an image sequence.
            if source in IMAGE_SEQUENCE_SOURCES and (len(inputs) > 1 or source != "webp"):
                return self._from_images(ctx, [Path(p) for p in inputs], target, opts)
            info = probe(ctx, src)
            if op == "extract":
                return self._extract_audio(ctx, src, target, opts, info)
            if op == "remux":
                return self._remux(ctx, src, target, opts, info)
            if target in ANIMATION_TARGETS:
                return self._animation(ctx, src, target, opts, info)
            if target in FRAME_TARGETS:
                return self._frames(ctx, src, target, opts, info)
            return self._transcode(ctx, src, target, op, opts, info)
        except Exception:
            discard_outputs(ctx)
            raise

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        """Warn when a ``remux`` would have to re-encode after all."""
        if op != "remux" or not inputs:
            return []
        try:
            info = ffmpeg.probe_media(Path(inputs[0]))
        except errors.ConversionError:
            return []
        return [] if can_remux(info, target) else [WARN_REMUX_INCOMPATIBLE]

    # -------------------------------------------------------------- transcode
    def _transcode(self, ctx: ConvertContext, src: Path, target: str, op: str | None,
                   opts: dict[str, Any], info: MediaInfo) -> ConvertResult:
        if op == "compress":
            opts = self.compress_defaults(opts)
        if info.video is None:
            raise errors.ConversionError(t(ERR_NO_VIDEO_STREAM), kind="input", code="ffmpeg_invalid_media",
                                         detail=str(src))
        out = ctx.temp_output(ctx.planned_outputs[0])
        ss, to, duration = trim_span(opts, info.duration)
        codec = str(opts["codec"])
        if codec == "auto":
            codec = DEFAULT_VIDEO_CODEC.get(target, "h264")
        encoder = _pick_encoder(ctx, codec)
        rate = _Rate(encoder, opts)
        warnings: list[str] = []

        cmd = ffmpeg.Cmd().input(src, ss=ss, to=to)
        cmd.map("0:v:0")
        audio_codec, audio_warning = self._audio_choice(target, opts, info)
        if audio_warning:
            warnings.append(audio_warning)
        if audio_codec is not None:
            cmd.map("0:a:0?")
        cmd.video(encoder, crf=rate.crf, bitrate_kbps=rate.bitrate_kbps,
                  filters=_video_filters(opts, info), fps=float(opts["fps"]) or None,
                  pix_fmt="yuv420p", extra=[*rate.extra, *_speed_args(encoder, str(opts["preset"]))])
        if audio_codec is None:
            cmd.no_audio()
        elif audio_codec == "copy":
            cmd.audio("copy")
        else:
            cmd.audio(AUDIO_ENCODERS[audio_codec], bitrate_kbps=int(opts["audio_bitrate_kbps"]))
        cmd.opts("-map_metadata", "0" if opts["keep_metadata"] else "-1")
        cmd.out(out, faststart=bool(opts["faststart"]) and target in FASTSTART_TARGETS)

        run_stage(ctx, cmd, duration, message=t(MSG_ENCODING))
        return ConvertResult([out], warnings=warnings,
                             info={"duration": duration, "codec": encoder, "target": target,
                                   "route_note": f"{encoder} -> {target}"})

    def compress_defaults(self, opts: dict[str, Any]) -> dict[str, Any]:
        """DESIGN 5.5 ``compress``: H.264, CRF 26, at most 1080p, AAC 128 kbps - unless overridden."""
        defaults = self.options.defaults()
        merged = dict(opts)
        if merged["codec"] == defaults["codec"]:
            merged["codec"] = "h264"
        if merged["mode"] == defaults["mode"] and merged["crf"] == defaults["crf"]:
            merged["crf"] = 26
        if merged["resolution"] == defaults["resolution"]:
            merged["resolution"] = "1080"
        if merged["audio_codec"] == defaults["audio_codec"]:
            merged["audio_codec"] = "aac"
        return merged

    def _audio_choice(self, target: str, opts: dict[str, Any], info: MediaInfo) -> tuple[str | None, str]:
        """``(codec option value or None, warning key)`` for the audio track of a transcode."""
        wanted = str(opts["audio_codec"])
        if wanted == "none":
            return None, ""
        if not info.has_audio:
            return None, WARN_NO_AUDIO
        if wanted == "auto":
            return DEFAULT_AUDIO_CODEC.get(target, "aac"), ""
        if wanted == "copy":
            audio = info.audio
            if audio is not None and container_accepts(target, audio.codec, audio=True):
                return "copy", ""
            return DEFAULT_AUDIO_CODEC.get(target, "aac"), WARN_AUDIO_REENCODED
        return wanted, ""

    # ------------------------------------------------------------------ remux
    def _remux(self, ctx: ConvertContext, src: Path, target: str, opts: dict[str, Any],
               info: MediaInfo) -> ConvertResult:
        if not can_remux(info, target):
            video = info.video.codec if info.video else "-"
            audio = info.audio.codec if info.audio else "-"
            raise errors.ConversionError(
                t(ERR_REMUX_INCOMPATIBLE), hint=t(ERR_REMUX_INCOMPATIBLE_HINT), kind="input",
                code="generic", detail=f"{video}/{audio} -> {target}")
        out = ctx.temp_output(ctx.planned_outputs[0])
        ss, to, duration = trim_span(opts, info.duration)
        cmd = ffmpeg.Cmd().input(src, ss=ss, to=to).map("0:v:0?", "0:a:0?")
        if target == "mkv":
            cmd.map("0:s?")
        cmd.opts("-c", "copy", "-map_metadata", "0" if opts["keep_metadata"] else "-1")
        cmd.out(out, faststart=bool(opts["faststart"]) and target in FASTSTART_TARGETS)
        run_stage(ctx, cmd, duration, message=t(MSG_REMUXING))
        return ConvertResult([out], info={"duration": duration, "route_note": "stream copy"})

    # ---------------------------------------------------------- extract audio
    def _extract_audio(self, ctx: ConvertContext, src: Path, target: str, opts: dict[str, Any],
                       info: MediaInfo) -> ConvertResult:
        if not info.has_audio:
            raise errors.ConversionError(t(ERR_NO_AUDIO_STREAM), hint=t(ERR_NO_AUDIO_STREAM_HINT),
                                         kind="input", code="ffmpeg_invalid_media", detail=str(src))
        out = ctx.temp_output(ctx.planned_outputs[0])
        ss, to, duration = trim_span(opts, info.duration)
        encoder, copyable = AUDIO_TARGET_CODECS[target]
        audio = info.audio
        wanted = str(opts["audio_codec"])
        asked_copy = wanted in ("copy", "auto")
        stream_copy = asked_copy and audio is not None and audio.codec in copyable
        cmd = ffmpeg.Cmd().input(src, ss=ss, to=to).map("0:a:0").no_video()
        if stream_copy:
            cmd.audio("copy")
        else:
            cmd.audio(encoder, bitrate_kbps=None if target in ("wav", "flac")
                      else int(opts["audio_bitrate_kbps"]))
        cmd.opts("-map_metadata", "0" if opts["keep_metadata"] else "-1")
        cmd.out(out)
        run_stage(ctx, cmd, duration, message=t(MSG_EXTRACTING_AUDIO))
        return ConvertResult([out], info={"duration": duration, "codec": encoder,
                                          "stream_copy": stream_copy})

    # -------------------------------------------------------------- animation
    def _animation(self, ctx: ConvertContext, src: Path, target: str, opts: dict[str, Any],
                   info: MediaInfo) -> ConvertResult:
        out = ctx.temp_output(ctx.planned_outputs[0])
        ss, to, duration = trim_span(opts, info.duration)
        fps = float(opts["fps"]) or DEFAULT_ANIMATION_FPS
        width = int(opts["width"]) or DEFAULT_ANIMATION_WIDTH
        animation_opts = dict(opts)
        if str(opts["resolution"]) == "keep":                   # width drives animations, never upscaling
            animation_opts.update(resolution="custom", width=min(width, info.width or width), height=0)
        chain = [f"fps={fps:g}", *_video_filters(animation_opts, info)]
        loop = int(opts["loop"])
        if target == "gif":
            palette = ctx.scratch(".png")
            colors = max(2, min(256, int(opts["colors"])))
            first = ffmpeg.Cmd().input(src, ss=ss, to=to).no_audio()
            first.video(filters=[",".join(chain) + f",palettegen=max_colors={colors}"]).out(palette)
            run_stage(ctx, first, duration, lo=0.0, hi=0.4, message=t(MSG_PALETTE))
            dither = str(opts["dither"])
            graph = f"{','.join(chain)}[x];[x][1:v]paletteuse=dither={dither}"
            second = ffmpeg.Cmd().input(src, ss=ss, to=to).input(palette).no_audio()
            second.opts("-lavfi", graph, "-loop", str(loop)).out(out)
            run_stage(ctx, second, duration, lo=0.4, hi=1.0, message=t(MSG_ENCODING))
        elif target == "webp":
            cmd = ffmpeg.Cmd().input(src, ss=ss, to=to).no_audio()
            cmd.video("libwebp_anim", filters=chain,
                      extra=["-lossless", "0", "-compression_level", "4", "-q:v", str(int(opts["quality"]))])
            cmd.opts("-loop", str(loop)).out(out)
            run_stage(ctx, cmd, duration, message=t(MSG_ENCODING))
        else:                                                   # apng
            cmd = ffmpeg.Cmd().input(src, ss=ss, to=to).no_audio()
            cmd.video("apng", filters=chain, extra=["-plays", str(loop)])
            cmd.out(out, fmt="apng")
            run_stage(ctx, cmd, duration, message=t(MSG_ENCODING))
        return ConvertResult([out], info={"fps": fps, "width": width, "duration": duration})

    # ----------------------------------------------------------------- frames
    def _frames(self, ctx: ConvertContext, src: Path, target: str, opts: dict[str, Any],
                info: MediaInfo) -> ConvertResult:
        work = ctx.scratch_dir("frames")
        extension = F.output_extension(target)
        pattern = work / f"frame_%05d{extension}"
        timestamp = float(opts["timestamp"])
        count = int(opts["count"])
        interval = float(opts["interval"])
        fps = float(opts["fps"])
        chain = _video_filters(opts, info)
        extra: list[str] = []
        if target == "jpg":
            extra += ["-q:v", str(_qscale(51 - round(int(opts["quality"]) * 51 / 100)))]

        if timestamp >= 0.0:                                    # single thumbnail at t
            cmd = ffmpeg.Cmd().input(src, ss=timestamp).no_audio()
            cmd.video(filters=chain, extra=[*extra, "-frames:v", "1"]).out(pattern)
            run_stage(ctx, cmd, None, message=t(MSG_FRAMES))
        else:
            if fps > 0:
                rate = fps
            elif count > 0 and info.duration > 0:
                rate = count / info.duration
            else:
                rate = 1.0 / (interval or DEFAULT_FRAME_INTERVAL_S)
            ss, to, duration = trim_span(opts, info.duration)
            cmd = ffmpeg.Cmd().input(src, ss=ss, to=to).no_audio()
            cmd.video(filters=[f"fps={rate:.6g}", *chain], extra=extra)
            cmd.opts("-frames:v", str(count if count > 0 else MAX_FRAMES)).out(pattern)
            run_stage(ctx, cmd, duration, message=t(MSG_FRAMES))

        produced = sorted(work.glob(f"frame_*{extension}"))
        if count > 0:
            produced = produced[:count]
        if not produced:
            raise errors.ConversionError(t(ERR_NO_FRAMES), hint=t(ERR_NO_FRAMES_HINT), kind="output",
                                         code="generic", detail=str(src))
        outputs: list[Path] = []
        for index, frame in enumerate(produced, start=1):
            ctx.check_cancel()
            destination = ctx.multi_output(index, page=index)
            Path(paths.fs_path(destination)).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(paths.fs_path(frame), paths.fs_path(destination))
            outputs.append(destination)
            ctx.progress(index / len(produced), t(MSG_FRAMES))
        return ConvertResult(outputs, info={"frames": len(outputs)})

    # --------------------------------------------------------- image sequence
    def _from_images(self, ctx: ConvertContext, inputs: list[Path], target: str,
                     opts: dict[str, Any]) -> ConvertResult:
        out = ctx.temp_output(ctx.planned_outputs[0])
        work = ctx.scratch_dir("seq")
        extension = Path(inputs[0]).suffix.lower() or ".png"
        for index, item in enumerate(inputs, start=1):
            ctx.check_cancel()
            shutil.copyfile(paths.fs_path(item), paths.fs_path(work / f"img_{index:05d}{extension}"))
            ctx.progress(0.1 * index / len(inputs), t(MSG_SEQUENCE))
        fps = float(opts["fps"]) or 25.0
        codec = str(opts["codec"])
        if codec == "auto":
            codec = DEFAULT_VIDEO_CODEC.get(target, "h264")
        encoder = _pick_encoder(ctx, codec)
        rate = _Rate(encoder, opts)
        chain = _video_filters(opts, None) or ["scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        cmd = ffmpeg.Cmd().input(work / f"img_%05d{extension}", framerate=fps).no_audio()
        cmd.video(encoder, crf=rate.crf, bitrate_kbps=rate.bitrate_kbps, filters=chain,
                  pix_fmt="yuv420p", extra=[*rate.extra, *_speed_args(encoder, str(opts["preset"]))])
        cmd.out(out, faststart=bool(opts["faststart"]) and target in FASTSTART_TARGETS)
        run_stage(ctx, cmd, len(inputs) / fps, lo=0.1, hi=1.0, message=t(MSG_SEQUENCE))
        return ConvertResult([out], info={"frames": len(inputs), "fps": fps, "codec": encoder})


CONVERTERS: list[type[Converter]] = [MediaVideoConverter]
