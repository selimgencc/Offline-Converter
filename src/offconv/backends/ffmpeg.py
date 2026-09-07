"""ffmpeg / ffprobe backend: discovery, probes, command builder, progress (Section 4.11).

The module never imports anything Qt- or converter-specific: it locates the two
executables, answers "which encoders does this build have", reads media
metadata through ``ffprobe`` and builds/runs ffmpeg command lines with
cancel-aware progress.

Discovery order (first hit wins, cached per resolved path):

1. ``settings.ffmpeg_path`` (file or the folder holding ``ffmpeg.exe``)
2. ``<exe dir>/tools/ffmpeg/ffmpeg.exe`` (frozen) or ``<repo>/tools/ffmpeg/ffmpeg.exe`` (source)
3. ``shutil.which("ffmpeg")``
4. ``%LOCALAPPDATA%/Microsoft/WinGet/Packages/Gyan.FFmpeg*/**/bin/ffmpeg.exe``
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import paths
from offconv.core import errors, procs
from offconv.core.backends import ProbeResult

if TYPE_CHECKING:  # pragma: no cover - typing only
    import subprocess

    from offconv.core.converter import ConvertContext
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends.ffmpeg")

BACKEND_ID = "ffmpeg"
EXE_NAME = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
PROBE_EXE_NAME = "ffprobe.exe" if os.name == "nt" else "ffprobe"
WINGET_GLOB = "Gyan.FFmpeg*/**/bin/" + EXE_NAME

#: Always-on arguments of every ffmpeg invocation (Section 4.11).
GLOBAL_ARGS: tuple[str, ...] = ("-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                               "-progress", "pipe:1", "-nostats")
VERSION_TIMEOUT_S = 5.0
PROBE_TIMEOUT_S = 30.0

_ENCODER_LINE = re.compile(r"^\s*(?P<flags>[VAS.][F.][S.][X.][B.][D.])\s+(?P<name>[\w.\-]+)\s+(?P<desc>.*)$")
_VERSION_LINE = re.compile(r"^ffmpeg version (?P<version>\S+)")

_lock = threading.RLock()
_tools_cache: dict[str, FfmpegTools] = {}
_media_cache: dict[tuple[str, int, int], MediaInfo] = {}


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #

def _from_setting(value: str) -> Path | None:
    if not value:
        return None
    candidate = Path(value)
    if candidate.is_dir():
        candidate = candidate / EXE_NAME
    return candidate if candidate.is_file() else None


def _bundled() -> Path | None:
    for root in (paths.exe_dir(), paths.repo_root()):
        if root is None:
            continue
        candidate = Path(root) / "tools" / "ffmpeg" / EXE_NAME
        if candidate.is_file():
            return candidate
    return None


def _winget() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
    if not packages.is_dir():
        return None
    found = sorted(packages.glob(WINGET_GLOB))
    return found[-1] if found else None


def find_ffmpeg(settings: AppSettings | None = None) -> Path | None:
    """Locate ``ffmpeg`` following the discovery order of Section 4.11."""
    configured = getattr(settings, "ffmpeg_path", "") if settings is not None else ""
    for candidate in (_from_setting(str(configured or "")), _bundled()):
        if candidate is not None:
            return candidate
    which = shutil.which("ffmpeg")
    if which:
        return Path(which)
    return _winget()


def find_ffprobe(ffmpeg_path: Path | None = None) -> Path | None:
    """``ffprobe`` next to *ffmpeg_path*, else on ``PATH``."""
    if ffmpeg_path is not None:
        sibling = Path(ffmpeg_path).with_name(PROBE_EXE_NAME)
        if sibling.is_file():
            return sibling
    which = shutil.which("ffprobe")
    return Path(which) if which else None


# --------------------------------------------------------------------------- #
# Tools (version + encoder list), cached
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class FfmpegTools:
    """A discovered ffmpeg installation."""

    ffmpeg: Path
    ffprobe: Path | None
    version: str = ""
    encoders: tuple[str, ...] = ()

    @property
    def has_ffprobe(self) -> bool:
        return self.ffprobe is not None

    def has_encoder(self, name: str) -> bool:
        return name in self.encoders


def _run_tool(exe: Path, args: Sequence[str], timeout: float) -> str:
    completed = procs.run([exe, *args], timeout=timeout, check=False, stderr_tail=40)
    return f"{completed.stdout}\n{completed.stderr}"


def parse_version(text: str) -> str:
    """``"9.0-full_build-www.gyan.dev"`` from the first line of ``ffmpeg -version``."""
    for line in text.splitlines():
        match = _VERSION_LINE.match(line.strip())
        if match:
            return match.group("version")
    return ""


def parse_encoders(text: str) -> tuple[str, ...]:
    """Encoder names from ``ffmpeg -hide_banner -encoders``."""
    names: list[str] = []
    body = text.split("------", 1)[-1]
    for line in body.splitlines():
        match = _ENCODER_LINE.match(line)
        if match:
            names.append(match.group("name"))
    return tuple(dict.fromkeys(names))


def tools(settings: AppSettings | None = None, *, refresh: bool = False) -> FfmpegTools | None:
    """The discovered installation (version and encoder list probed once per path)."""
    exe = find_ffmpeg(settings)
    if exe is None:
        return None
    key = str(exe).lower()
    with _lock:
        if not refresh and key in _tools_cache:
            return _tools_cache[key]
    try:
        version = parse_version(_run_tool(exe, ["-version"], VERSION_TIMEOUT_S))
        encoders_text = _run_tool(exe, ["-hide_banner", "-encoders"], VERSION_TIMEOUT_S * 3)
    except (OSError, errors.ProcessError, errors.ProcessTimeout) as exc:
        log.warning("ffmpeg at %s cannot be executed: %s", exe, exc)
        return None
    result = FfmpegTools(exe, find_ffprobe(exe), version, parse_encoders(encoders_text))
    with _lock:
        _tools_cache[key] = result
    return result


def probe(settings: AppSettings | None = None) -> ProbeResult:
    """Backend probe used by :data:`offconv.core.backends.BUILTIN_BACKENDS`."""
    found = tools(settings)
    if found is None:
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}")
    return ProbeResult(
        True,
        version=found.version,
        path=str(found.ffmpeg),
        extra={"encoders": list(found.encoders), "ffprobe": str(found.ffprobe or ""),
               "has_ffprobe": found.has_ffprobe},
    )


def require(settings: AppSettings | None = None) -> FfmpegTools:
    """The installation, or a :class:`~offconv.core.errors.ConversionError` when ffmpeg is absent."""
    found = tools(settings)
    if found is None:
        raise errors.backend_missing(BACKEND_ID)
    return found


def encoders(settings: AppSettings | None = None) -> tuple[str, ...]:
    found = tools(settings)
    return found.encoders if found else ()


def has_encoder(name: str, settings: AppSettings | None = None) -> bool:
    """True when this build can encode *name* (used to fall back to a software encoder)."""
    return name in encoders(settings)


def clear_cache() -> None:
    """Forget the discovered tools and every cached ``ffprobe`` result."""
    with _lock:
        _tools_cache.clear()
        _media_cache.clear()


# --------------------------------------------------------------------------- #
# ffprobe
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Stream:
    """One stream of a media file."""

    index: int
    kind: str                     # "video" | "audio" | "subtitle" | "attachment" | "data"
    codec: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    channels: int = 0
    sample_rate: int = 0
    duration: float = 0.0
    language: str = ""
    title: str = ""
    is_cover_art: bool = False

    @property
    def is_video(self) -> bool:
        return self.kind == "video" and not self.is_cover_art


@dataclass(frozen=True)
class MediaInfo:
    """What ``ffprobe -show_format -show_streams`` says about one file."""

    path: Path
    duration: float = 0.0
    size: int = 0
    bit_rate: int = 0
    format_name: str = ""
    streams: tuple[Stream, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def of_kind(self, kind: str) -> list[Stream]:
        return [s for s in self.streams if s.kind == kind]

    @property
    def video(self) -> Stream | None:
        return next((s for s in self.streams if s.is_video), None)

    @property
    def audio(self) -> Stream | None:
        return next((s for s in self.streams if s.kind == "audio"), None)

    @property
    def subtitles(self) -> list[Stream]:
        return self.of_kind("subtitle")

    @property
    def has_video(self) -> bool:
        return self.video is not None

    @property
    def has_audio(self) -> bool:
        return self.audio is not None

    @property
    def has_cover_art(self) -> bool:
        return any(s.is_cover_art for s in self.streams)

    @property
    def width(self) -> int:
        stream = self.video
        return stream.width if stream else 0

    @property
    def height(self) -> int:
        stream = self.video
        return stream.height if stream else 0

    @property
    def fps(self) -> float:
        stream = self.video
        return stream.fps if stream else 0.0


def _fraction(value: Any) -> float:
    text = str(value or "").strip()
    if not text or text in ("0/0", "N/A"):
        return 0.0
    try:
        if "/" in text:
            num, _, den = text.partition("/")
            denominator = float(den)
            return float(num) / denominator if denominator else 0.0
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _stream_from_json(data: dict[str, Any]) -> Stream:
    tags = {str(k).lower(): str(v) for k, v in (data.get("tags") or {}).items()}
    disposition = data.get("disposition") or {}
    return Stream(
        index=_int(data.get("index")),
        kind=str(data.get("codec_type") or "data"),
        codec=str(data.get("codec_name") or ""),
        width=_int(data.get("width")),
        height=_int(data.get("height")),
        fps=_fraction(data.get("avg_frame_rate") or data.get("r_frame_rate")),
        channels=_int(data.get("channels")),
        sample_rate=_int(data.get("sample_rate")),
        duration=_fraction(data.get("duration")),
        language=tags.get("language", ""),
        title=tags.get("title", ""),
        is_cover_art=bool(disposition.get("attached_pic")),
    )


def parse_probe_json(path: Path, payload: dict[str, Any]) -> MediaInfo:
    """Turn the ``ffprobe`` JSON document into a :class:`MediaInfo`."""
    fmt = payload.get("format") or {}
    streams = tuple(_stream_from_json(s) for s in payload.get("streams") or [])
    duration = _fraction(fmt.get("duration"))
    if duration <= 0 and streams:
        duration = max((s.duration for s in streams), default=0.0)
    return MediaInfo(
        path=Path(path),
        duration=duration,
        size=_int(fmt.get("size")),
        bit_rate=_int(fmt.get("bit_rate")),
        format_name=str(fmt.get("format_name") or ""),
        streams=streams,
        raw=payload,
    )


def probe_media(path: Path | str, settings: AppSettings | None = None, *, refresh: bool = False) -> MediaInfo:
    """``ffprobe`` a media file (cached per path + mtime + size)."""
    file = Path(path)
    found = require(settings)
    if found.ffprobe is None:
        raise errors.backend_missing(BACKEND_ID)
    try:
        stat = Path(paths.fs_path(file)).stat()
    except OSError as exc:
        raise errors.input_missing(file) from exc
    key = (str(file), stat.st_mtime_ns, stat.st_size)
    with _lock:
        if not refresh and key in _media_cache:
            return _media_cache[key]
    args = [found.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
            paths.fs_path(file)]
    try:
        completed = procs.run(args, timeout=PROBE_TIMEOUT_S, check=True, stderr_tail=40)
    except (errors.ProcessError, errors.ProcessTimeout, OSError) as exc:
        raise errors.map_exception(exc, BACKEND_ID) from exc
    try:
        payload = json.loads(completed.stdout or "{}")
    except ValueError as exc:
        raise errors.map_stderr(f"Invalid data found when processing input: {exc}", BACKEND_ID) from exc
    info = parse_probe_json(file, payload)
    with _lock:
        _media_cache[key] = info
    return info


def media_duration(path: Path | str, settings: AppSettings | None = None) -> float | None:
    """Duration in seconds, or ``None`` when ffprobe is unavailable or the file has none."""
    try:
        info = probe_media(path, settings)
    except errors.ConversionError:
        return None
    return info.duration or None


# --------------------------------------------------------------------------- #
# Command builder
# --------------------------------------------------------------------------- #

def scale_filter(height: int | None = None, width: int | None = None) -> str:
    """``scale=-2:H`` (or ``scale=W:-2``) - always even dimensions (Section 4.11)."""
    if height and height > 0:
        return f"scale=-2:{int(height)}"
    if width and width > 0:
        return f"scale={int(width)}:-2"
    raise ValueError("scale_filter needs a width or a height")


def _seconds(value: Any) -> str:
    return f"{float(value):.3f}".rstrip("0").rstrip(".") or "0"


class Cmd:
    """ffmpeg command builder: ``Cmd().input(p, ss=1).video("libx264", crf=23).audio("aac").out(q)``.

    Every method returns ``self``; :meth:`build` renders the argument list with the
    mandatory global arguments of Section 4.11 in front.
    """

    def __init__(self, *, global_args: Sequence[str] = GLOBAL_ARGS) -> None:
        self._global: list[str] = list(global_args)
        self._inputs: list[str] = []
        self._maps: list[str] = []
        self._video: list[str] = []
        self._audio: list[str] = []
        self._extra: list[str] = []
        self._output: list[str] = []
        self._output_path: Path | None = None
        self._input_paths: list[Path] = []

    # ------------------------------------------------------------- inputs
    def input(self, path: Path | str, *, ss: float | None = None, to: float | None = None,
              duration: float | None = None, fmt: str | None = None, framerate: float | None = None,
              loop: int | None = None, options: Sequence[str] = ()) -> Cmd:
        """Add an input; ``ss``/``to``/``duration`` trim it (input-side seek, stream-copy safe)."""
        args: list[str] = []
        if fmt:
            args += ["-f", str(fmt)]
        if loop is not None:
            args += ["-loop", str(int(loop))]
        if framerate:
            args += ["-framerate", _seconds(framerate)]
        if ss is not None:
            args += ["-ss", _seconds(ss)]
        if to is not None:
            args += ["-to", _seconds(to)]
        if duration is not None:
            args += ["-t", _seconds(duration)]
        args += list(options)
        args += ["-i", paths.fs_path(path)]
        self._inputs += args
        self._input_paths.append(Path(path))
        return self

    def lavfi(self, description: str, *, duration: float | None = None) -> Cmd:
        """Add a ``-f lavfi`` synthetic input (test signals, silence, colours)."""
        args = ["-f", "lavfi"]
        if duration is not None:
            args += ["-t", _seconds(duration)]
        self._inputs += [*args, "-i", description]
        return self

    # -------------------------------------------------------------- video
    def video(self, codec: str | None = None, *, crf: int | None = None, bitrate_kbps: int | None = None,
              preset: str | None = None, filters: Iterable[str] = (), fps: float | None = None,
              pix_fmt: str | None = None, extra: Sequence[str] = ()) -> Cmd:
        """Video encoder settings; *filters* are joined into one ``-vf`` chain."""
        if codec:
            self._video += ["-c:v", str(codec)]
        if crf is not None:
            self._video += ["-crf", str(int(crf))]
        if bitrate_kbps:
            self._video += ["-b:v", f"{int(bitrate_kbps)}k"]
        if preset:
            self._video += ["-preset", str(preset)]
        chain = [f for f in filters if f]
        if chain:
            self._video += ["-vf", ",".join(chain)]
        if fps:
            self._video += ["-r", _seconds(fps)]
        if pix_fmt:
            self._video += ["-pix_fmt", str(pix_fmt)]
        self._video += list(extra)
        return self

    def no_video(self) -> Cmd:
        self._video += ["-vn"]
        return self

    # -------------------------------------------------------------- audio
    def audio(self, codec: str | None = None, *, bitrate_kbps: int | None = None, ar: int | None = None,
              ac: int | None = None, filters: Iterable[str] = (), quality: float | None = None,
              extra: Sequence[str] = ()) -> Cmd:
        """Audio encoder settings; *filters* are joined into one ``-af`` chain."""
        if codec:
            self._audio += ["-c:a", str(codec)]
        if bitrate_kbps:
            self._audio += ["-b:a", f"{int(bitrate_kbps)}k"]
        if quality is not None:
            self._audio += ["-q:a", _seconds(quality)]
        if ar:
            self._audio += ["-ar", str(int(ar))]
        if ac:
            self._audio += ["-ac", str(int(ac))]
        chain = [f for f in filters if f]
        if chain:
            self._audio += ["-af", ",".join(chain)]
        self._audio += list(extra)
        return self

    def no_audio(self) -> Cmd:
        self._audio += ["-an"]
        return self

    # ------------------------------------------------------------- output
    def map(self, *specs: str) -> Cmd:
        """``-map`` selectors (``"0:v:0"``, ``"0:a?"``, ``"0:s:1"``)."""
        for spec in specs:
            if spec:
                self._maps += ["-map", str(spec)]
        return self

    def opts(self, *args: str) -> Cmd:
        """Escape hatch for output options this builder does not model."""
        self._extra += [str(a) for a in args]
        return self

    def out(self, path: Path | str, *, movflags: str | None = None, faststart: bool = False,
            fmt: str | None = None, extra: Sequence[str] = ()) -> Cmd:
        """Set the output file (``faststart`` adds ``-movflags +faststart`` for MP4/MOV)."""
        args: list[str] = []
        if faststart and not movflags:
            movflags = "+faststart"
        if movflags:
            args += ["-movflags", str(movflags)]
        if fmt:
            args += ["-f", str(fmt)]
        args += list(extra)
        self._output = args
        self._output_path = Path(path)
        return self

    # -------------------------------------------------------------- render
    @property
    def output_path(self) -> Path | None:
        return self._output_path

    @property
    def input_paths(self) -> list[Path]:
        return list(self._input_paths)

    def build(self, exe: Path | str = "ffmpeg") -> list[str]:
        """The full argument list, ready for :func:`offconv.core.procs.run`."""
        if self._output_path is None:
            raise ValueError("Cmd.out() must be called before build()")
        return [str(exe), *self._global, *self._inputs, *self._maps, *self._video, *self._audio,
                *self._extra, *self._output, paths.fs_path(self._output_path)]

    def __iter__(self):
        return iter(self.build())

    def __repr__(self) -> str:
        try:
            return "<Cmd " + " ".join(self.build()[1:]) + ">"
        except ValueError:
            return "<Cmd (no output)>"


# --------------------------------------------------------------------------- #
# Progress
# --------------------------------------------------------------------------- #

class FfmpegProgress:
    """Parses ``-progress pipe:1`` key/value lines into a monotonic fraction.

    ``out_time_us`` is authoritative; ``out_time_ms`` is the fallback and is *also*
    microseconds in every ffmpeg build (a long-standing quirk of the progress
    protocol), so both are divided by 1e6.  ``progress=end`` yields ``1.0``.
    Without a known duration the parser stays indeterminate and returns ``None``.
    """

    def __init__(self, duration: float | None = None) -> None:
        self.duration = float(duration) if duration and duration > 0 else None
        self.fraction: float | None = None
        self.out_time_us: int = 0
        self.frame: int = 0
        self.speed: str = ""
        self.total_size: int = 0
        self.done: bool = False
        self.fields: dict[str, str] = {}

    def __call__(self, line: str) -> float | None:
        key, sep, value = line.strip().partition("=")
        if not sep:
            return None
        key = key.strip()
        value = value.strip()
        self.fields[key] = value
        if key == "progress":
            if value == "end":
                self.done = True
                self.fraction = 1.0
                return 1.0
            return None
        if key == "frame":
            self.frame = _int(value)
            return None
        if key == "speed":
            self.speed = value
            return None
        if key == "total_size":
            self.total_size = _int(value)
            return None
        if key in ("out_time_us", "out_time_ms"):
            micros = _int(value)
            if micros <= 0:
                return None
            self.out_time_us = max(self.out_time_us, micros)
            if self.duration is None:
                return None
            fraction = min(1.0, self.out_time_us / 1e6 / self.duration)
            if self.fraction is not None and fraction <= self.fraction:
                return None
            self.fraction = fraction
            return fraction
        return None


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #

def run_ffmpeg(ctx: ConvertContext, cmd: Cmd | Sequence[str], duration: float | None = None, *,
               timeout: float | None = None, message: str = "") -> subprocess.CompletedProcess:
    """Run *cmd*, stream its progress into ``ctx.progress`` and map failures through ``errors``.

    *duration* (seconds) turns the progress into a fraction; without it the step stays
    indeterminate.  :class:`~offconv.core.errors.Cancelled` propagates untouched so the
    engine can mark the job cancelled.
    """
    found = require(ctx.settings)
    argv = cmd.build(found.ffmpeg) if isinstance(cmd, Cmd) else [str(a) for a in cmd]
    parser = FfmpegProgress(duration)
    if message:
        ctx.progress(0.0 if duration else None, message)
    elif not duration:
        ctx.progress(None, message)
    try:
        completed = ctx.run(argv, progress=parser, timeout=timeout)
    except errors.Cancelled:
        raise
    except (errors.ProcessError, errors.ProcessTimeout, OSError) as exc:
        raise errors.map_exception(exc, BACKEND_ID) from exc
    ctx.progress(1.0, message)
    return completed


def run_ffprobe(args: Sequence[str], settings: AppSettings | None = None, *,
                timeout: float = PROBE_TIMEOUT_S) -> subprocess.CompletedProcess:
    """Run ``ffprobe`` with *args* (no progress, mapped errors)."""
    found = require(settings)
    if found.ffprobe is None:
        raise errors.backend_missing(BACKEND_ID)
    try:
        return procs.run([found.ffprobe, *args], timeout=timeout, check=True, stderr_tail=40)
    except (errors.ProcessError, errors.ProcessTimeout, OSError) as exc:
        raise errors.map_exception(exc, BACKEND_ID) from exc
