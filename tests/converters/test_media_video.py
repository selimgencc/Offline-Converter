"""Tests for the ``media_video`` converter (DESIGN 5.5, test plan 9.3 / 9.4).

Everything that touches ffmpeg is marked ``@pytest.mark.ffmpeg`` and verified with ``ffprobe``:
codecs, durations, even dimensions, frame counts.  The unmarked tests cover the capability graph,
the remux compatibility table and the option schema and stay in the millisecond range.
"""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest

from offconv.backends import ffmpeg
from offconv.converters import media_video
from offconv.converters.media_video import MediaVideoConverter
from offconv.core.converter import Arity
from offconv.core.errors import Cancelled, ConversionError

CONVERTER = MediaVideoConverter()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def probe(path: Path) -> ffmpeg.MediaInfo:
    """``ffprobe`` a produced file, bypassing the backend cache."""
    return ffmpeg.probe_media(Path(path), refresh=True)


def info_of(video: str | None = "h264", audio: str | None = "aac", *, duration: float = 3.0,
            width: int = 320, height: int = 240) -> ffmpeg.MediaInfo:
    """A hand-built :class:`MediaInfo` for the table tests (no file needed)."""
    streams: list[ffmpeg.Stream] = []
    if video:
        streams.append(ffmpeg.Stream(0, "video", video, width, height, 25.0))
    if audio:
        streams.append(ffmpeg.Stream(len(streams), "audio", audio, channels=2, sample_rate=44100))
    return ffmpeg.MediaInfo(Path("sample.mkv"), duration, streams=tuple(streams))


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(final) -> ConvertContext``; ``make_ctx.progress`` records every progress report."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken
    from offconv.core.naming import OutputPlan

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, arity: Arity = Arity.ONE_TO_ONE, extension: str = "",
              cancel: CancelToken | None = None, job_id: str = "MEDIAVID") -> ConvertContext:
        final = Path(final)
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        plan = None
        if arity is Arity.ONE_TO_MANY:
            plan = OutputPlan((final,), Arity.ONE_TO_MANY, directory=final,
                              file_template="{stem}_{index:03d}", extension=extension,
                              fields={"stem": final.name})
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress            # type: ignore[attr-defined]
    return _make


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    """``clips(name, size=..., duration=...)`` synthesises a test clip once per module."""
    root = tmp_path_factory.mktemp("clips")
    made: dict[str, Path] = {}

    def _make(name: str, *, size: str = "640x480", duration: float = 3.0, rate: int = 25) -> Path:
        if name in made:
            return made[name]
        target = root / f"{name}.mp4"
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}:duration={duration}",
                "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(target)]
        subprocess.run(args, check=True, capture_output=True, timeout=120)
        made[name] = target
        return target

    return _make


# --------------------------------------------------------------------------- #
# Capabilities and tables (no external tool)
# --------------------------------------------------------------------------- #

def test_capabilities_cover_the_design_matrix() -> None:
    caps = CONVERTER.capabilities
    edges = {(cap.target, cap.op) for cap in caps}
    for target in ("mp4", "mkv", "webm", "mov", "avi", "wmv", "ts"):
        assert (target, None) in edges, target
    for target in ("mp4", "mkv", "mov", "webm", "ts"):
        assert (target, "remux") in edges, target
    for target in ("mp3", "m4a", "wav", "flac", "opus", "ogg"):
        assert (target, "extract") in edges, target
    for target in ("gif", "webp", "apng", "png", "jpg"):
        assert (target, None) in edges, target
    for source in ("mp4", "mkv", "mov", "webm"):
        assert any(cap.op == "compress" and cap.target == source for cap in caps), source
    assert "avi" in {s for cap in caps for s in cap.sources}


def test_every_capability_uses_the_media_lane_without_a_watchdog() -> None:
    for cap in CONVERTER.capabilities:
        assert cap.lane == "media"
        assert cap.timeout_s is None                    # ffmpeg edges are not watchdogged (4.5)
        assert cap.requires == ("ffmpeg",)
        assert not cap.hub                              # nothing here targets a hub format 1:1
        assert cap.label


def test_frame_export_is_one_to_many_and_image_sequences_are_many_to_one() -> None:
    frames = [c for c in CONVERTER.capabilities if c.target in ("png", "jpg") and c.op is None]
    assert frames and all(c.arity is Arity.ONE_TO_MANY for c in frames)
    sequences = [c for c in CONVERTER.capabilities if c.arity is Arity.MANY_TO_ONE]
    assert {c.target for c in sequences} == {"mp4", "mkv", "webm"}
    assert "png" in sequences[0].sources


def test_remux_table_follows_the_containers() -> None:
    assert media_video.container_accepts("mp4", "h264")
    assert media_video.container_accepts("mp4", "hevc")
    assert not media_video.container_accepts("webm", "h264")
    assert media_video.container_accepts("webm", "vp9")
    assert media_video.container_accepts("mkv", "prores")            # matroska takes everything
    assert media_video.container_accepts("mp4", "aac", audio=True)
    assert not media_video.container_accepts("webm", "aac", audio=True)
    assert media_video.container_accepts("webm", "opus", audio=True)


def test_can_remux_checks_both_streams() -> None:
    assert media_video.can_remux(info_of("h264", "aac"), "mp4")
    assert media_video.can_remux(info_of("h264", "aac"), "mkv")
    assert not media_video.can_remux(info_of("h264", "aac"), "webm")   # neither stream fits
    assert not media_video.can_remux(info_of("vp9", "aac"), "webm")    # audio does not fit
    assert media_video.can_remux(info_of("vp9", "opus"), "webm")
    assert not media_video.can_remux(info_of(None, None), "mp4")


def test_options_reuse_the_shared_vocabulary() -> None:
    schema = MediaVideoConverter.options
    for key in ("codec", "mode", "crf", "bitrate_kbps", "preset", "resolution", "fps", "width",
                "height", "trim_start", "trim_end", "audio_codec", "audio_bitrate_kbps",
                "keep_metadata", "quality"):
        assert key in schema, key
    assert "target_size_mb" not in schema             # two-pass sizing is v2.1, not implemented
    defaults = schema.defaults()
    assert defaults["crf"] == 23
    assert defaults["mode"] == "crf"
    assert defaults["codec"] == "auto"
    assert defaults["preset"] == "medium"
    schema.validate(defaults, strict=True)
    assert [value for value, _label in schema.get("mode").choices] == ["crf", "bitrate"]


def test_builtin_video_presets_only_use_known_option_keys() -> None:
    from offconv.core.presets import load_builtin

    seen = 0
    for preset in load_builtin():
        values = preset.options.get("media_video")
        if not values:
            continue
        seen += 1
        _result, warnings = MediaVideoConverter.options.check(values, strict=False)
        assert not warnings, (preset.id, warnings)
    assert seen >= 5                                   # avi-mp4, whatsapp, telegram, web, archive...


def test_compress_defaults_follow_the_design() -> None:
    merged = CONVERTER.compress_defaults(MediaVideoConverter.options.defaults())
    assert merged["codec"] == "h264"
    assert merged["crf"] == 26
    assert merged["resolution"] == "1080"
    assert merged["audio_codec"] == "aac"
    assert merged["audio_bitrate_kbps"] == 128


def test_compress_defaults_never_override_the_user() -> None:
    chosen = dict(MediaVideoConverter.options.defaults(), codec="h265", crf=18, resolution="720")
    merged = CONVERTER.compress_defaults(chosen)
    assert (merged["codec"], merged["crf"], merged["resolution"]) == ("h265", 18, "720")


def test_scaling_never_upscales_and_asks_for_even_dimensions() -> None:
    defaults = MediaVideoConverter.options.defaults()
    small = info_of(width=320, height=240)
    assert media_video._scale_filter(dict(defaults, resolution="1080"), small, 0) == ""
    assert media_video._scale_filter(dict(defaults, resolution="keep"), small, 0) == ""
    big = info_of(width=1920, height=1440)
    assert media_video._scale_filter(dict(defaults, resolution="1080"), big, 0) == "scale=-2:1080"
    custom = dict(defaults, resolution="custom", width=480)
    assert media_video._scale_filter(custom, big, 0) == "scale=480:-2"
    both = dict(defaults, resolution="custom", width=480, height=270)
    assert media_video._scale_filter(both, big, 0) == "scale=480:270"


def test_filters_are_ordered_crop_rotate_scale() -> None:
    defaults = MediaVideoConverter.options.defaults()
    opts = dict(defaults, crop="100:100:0:0", rotate=90, flip="horizontal",
                resolution="custom", height=120)
    assert media_video._video_filters(opts, info_of()) == [
        "crop=100:100:0:0", "transpose=1", "hflip", "scale=-2:120"]


def test_speed_arguments_match_the_encoder() -> None:
    assert media_video._speed_args("libx264", "slow") == ["-preset", "slow"]
    assert media_video._speed_args("libsvtav1", "medium") == ["-preset", "7"]
    assert media_video._speed_args("libvpx-vp9", "fast")[:2] == ["-deadline", "good"]
    assert media_video._speed_args("wmv2", "medium") == []


def test_hardware_encoders_are_never_selected() -> None:
    """v2.0 is software only; a build that lists nvenc/qsv/amf must not change anything."""
    for candidates in media_video.VIDEO_ENCODERS.values():
        for name in candidates:
            assert not any(tag in name for tag in ("nvenc", "qsv", "amf", "_mf"))


# --------------------------------------------------------------------------- #
# Transcoding (ffmpeg)
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_avi_to_mp4_is_h264_plus_aac_with_the_same_duration(fixture, make_ctx, tmp_path) -> None:
    """The headline conversion of the release (DESIGN 5.5 / 6.7 ``avi-mp4``)."""
    src = fixture("sample.avi")
    ctx = make_ctx(tmp_path / "clip.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", None, {"codec": "h264", "audio_codec": "aac",
                                                         "audio_bitrate_kbps": 160})
    out = result.outputs[0]
    assert out.is_file() and out.stat().st_size > 0
    produced, source = probe(out), probe(src)
    assert produced.video is not None and produced.video.codec == "h264"
    assert produced.audio is not None and produced.audio.codec == "aac"
    assert (produced.width, produced.height) == (source.width, source.height) == (320, 240)
    assert abs(produced.duration - source.duration) <= 0.1
    assert result.info["codec"] == "libx264"


@pytest.mark.ffmpeg
def test_the_avi_mp4_preset_produces_the_same_result(fixture, make_ctx, tmp_path) -> None:
    from offconv.core.presets import load_builtin

    preset = next(p for p in load_builtin() if p.id == "avi-mp4")
    ctx = make_ctx(tmp_path / "preset.mp4")
    result = CONVERTER.convert(ctx, [fixture("sample.avi")], preset.target, preset.op,
                               dict(preset.options["media_video"]))
    produced = probe(result.outputs[0])
    assert produced.video.codec == "h264" and produced.audio.codec == "aac"


@pytest.mark.ffmpeg
@pytest.mark.parametrize(("target", "video_codec", "audio_codec"), [
    ("mkv", "h264", "aac"),
    ("mov", "h264", "aac"),
    ("avi", "mpeg4", "mp3"),
    ("wmv", "wmv2", "wmav2"),
    ("ts", "h264", "aac"),
    ("webm", "vp9", "opus"),
])
def test_every_container_target_gets_its_default_codecs(fixture, make_ctx, tmp_path, target,
                                                        video_codec, audio_codec) -> None:
    src = fixture("sample.mp4")
    ctx = make_ctx(tmp_path / f"clip.{target}")
    result = CONVERTER.convert(ctx, [src], target, None, {"preset": "ultrafast"})
    produced = probe(result.outputs[0])
    assert produced.video is not None and produced.video.codec == video_codec
    assert produced.audio is not None and produced.audio.codec == audio_codec
    assert abs(produced.duration - 3.0) <= 0.3


@pytest.mark.ffmpeg
def test_scaling_produces_even_dimensions(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mp4")                        # 320x240
    ctx = make_ctx(tmp_path / "small.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", None, {"resolution": "custom", "height": 100,
                                                         "preset": "ultrafast"})
    produced = probe(result.outputs[0])
    assert produced.height == 100
    assert produced.width % 2 == 0 and produced.width == 134


@pytest.mark.ffmpeg
def test_h265_and_av1_encoders_are_reachable(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mp4")
    ctx = make_ctx(tmp_path / "hevc.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", None, {"codec": "h265", "preset": "ultrafast",
                                                         "audio_codec": "copy"})
    assert probe(result.outputs[0]).video.codec == "hevc"
    if ffmpeg.has_encoder("libsvtav1"):
        ctx = make_ctx(tmp_path / "av1.mkv")
        result = CONVERTER.convert(ctx, [src], "mkv", None, {"codec": "av1", "preset": "ultrafast",
                                                             "audio_codec": "none"})
        assert probe(result.outputs[0]).video.codec == "av1"


@pytest.mark.ffmpeg
def test_bitrate_mode_and_fps_are_applied(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mp4")
    ctx = make_ctx(tmp_path / "rate.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", None,
                               {"mode": "bitrate", "bitrate_kbps": 400, "fps": 10,
                                "preset": "ultrafast"})
    produced = probe(result.outputs[0])
    assert 5.0 <= produced.fps <= 15.0
    assert produced.bit_rate > 0


@pytest.mark.ffmpeg
def test_rotation_and_cropping_change_the_geometry(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mp4")                        # 320x240
    ctx = make_ctx(tmp_path / "turned.mp4")
    turned = CONVERTER.convert(ctx, [src], "mp4", None, {"rotate": 90, "preset": "ultrafast"})
    produced = probe(turned.outputs[0])
    assert (produced.width, produced.height) == (240, 320)
    ctx = make_ctx(tmp_path / "cropped.mp4")
    cropped = CONVERTER.convert(ctx, [src], "mp4", None,
                                {"crop": "160:120:0:0", "preset": "ultrafast"})
    assert (probe(cropped.outputs[0]).width, probe(cropped.outputs[0]).height) == (160, 120)


@pytest.mark.ffmpeg
def test_metadata_can_be_dropped(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "bare.mkv")
    result = CONVERTER.convert(ctx, [fixture("sample.mp4")], "mkv", None,
                               {"keep_metadata": False, "preset": "ultrafast"})
    tags = probe(result.outputs[0]).raw.get("format", {}).get("tags", {})
    assert "title" not in {key.lower() for key in tags}


@pytest.mark.ffmpeg
def test_trim_shortens_the_output(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mp4")                        # 3 s
    ctx = make_ctx(tmp_path / "trimmed.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", None,
                               {"trim_start": 0.5, "trim_end": 2.0, "preset": "ultrafast"})
    assert 1.2 <= probe(result.outputs[0]).duration <= 1.8


def test_an_empty_trim_range_is_refused() -> None:
    with pytest.raises(ConversionError) as excinfo:
        media_video.trim_span({"trim_start": 3.0, "trim_end": 1.0}, 5.0)
    assert excinfo.value.kind == "input"


@pytest.mark.ffmpeg
def test_a_silent_source_produces_a_silent_output(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample_silent.mp4")
    ctx = make_ctx(tmp_path / "silent.mkv")
    result = CONVERTER.convert(ctx, [src], "mkv", None, {"preset": "ultrafast"})
    assert media_video.WARN_NO_AUDIO in result.warnings
    assert not probe(result.outputs[0]).has_audio


@pytest.mark.ffmpeg
def test_compress_downscales_to_1080p(clips, make_ctx, tmp_path) -> None:
    src = clips("big", size="1920x1440", duration=2.0)
    ctx = make_ctx(tmp_path / "compressed.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", "compress", {"preset": "ultrafast"})
    produced = probe(result.outputs[0])
    assert produced.height == 1080
    assert produced.width == 1440 and produced.width % 2 == 0
    assert produced.video.codec == "h264" and produced.audio.codec == "aac"
    assert produced.size < Path(src).stat().st_size


# --------------------------------------------------------------------------- #
# Remux
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_remux_mkv_to_mp4_keeps_the_codecs(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mkv")
    ctx = make_ctx(tmp_path / "remuxed.mp4")
    result = CONVERTER.convert(ctx, [src], "mp4", "remux", {})
    produced, source = probe(result.outputs[0]), probe(src)
    assert produced.video.codec == source.video.codec == "h264"
    assert produced.audio.codec == source.audio.codec == "aac"
    assert abs(produced.duration - source.duration) <= 0.2
    assert result.info["route_note"] == "stream copy"


@pytest.mark.ffmpeg
def test_remux_into_an_incompatible_container_fails_cleanly(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mkv")                        # h264 + aac cannot live in WebM
    final = tmp_path / "impossible.webm"
    ctx = make_ctx(final)
    temp = ctx.temp_output(final)
    with pytest.raises(ConversionError) as excinfo:
        CONVERTER.convert(ctx, [src], "webm", "remux", {})
    assert excinfo.value.kind == "input" and excinfo.value.code == "remux_incompatible"
    assert not temp.exists() and not final.exists()


@pytest.mark.ffmpeg
def test_preflight_warns_before_an_impossible_remux(fixture) -> None:
    src = fixture("sample.mkv")
    assert CONVERTER.preflight([src], "webm", "remux", {}) == [media_video.WARN_REMUX_INCOMPATIBLE]
    assert CONVERTER.preflight([src], "mp4", "remux", {}) == []


# --------------------------------------------------------------------------- #
# Audio extraction
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_extract_audio_re_encodes_aac_into_mp3(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mkv")                        # aac track
    ctx = make_ctx(tmp_path / "track.mp3")
    result = CONVERTER.convert(ctx, [src], "mp3", "extract", {"audio_bitrate_kbps": 192})
    produced = probe(result.outputs[0])
    assert produced.audio.codec == "mp3"
    assert not produced.has_video
    assert abs(produced.duration - 3.0) <= 0.3
    assert produced.bit_rate > 150_000                 # the 192 kbps really was applied
    assert result.info["stream_copy"] is False


@pytest.mark.ffmpeg
def test_extract_audio_copies_a_matching_codec(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.avi")                        # already carries an mp3 track
    ctx = make_ctx(tmp_path / "copied.mp3")
    result = CONVERTER.convert(ctx, [src], "mp3", "extract", {})
    assert result.info["stream_copy"] is True
    produced = probe(result.outputs[0])
    assert produced.audio.codec == "mp3"
    assert produced.audio.sample_rate == 44100


@pytest.mark.ffmpeg
@pytest.mark.parametrize(("target", "codec"), [("m4a", "aac"), ("wav", "pcm_s16le"),
                                               ("flac", "flac"), ("opus", "opus")])
def test_extract_audio_into_every_container(fixture, make_ctx, tmp_path, target, codec) -> None:
    ctx = make_ctx(tmp_path / f"track.{target}")
    result = CONVERTER.convert(ctx, [fixture("sample.mp4")], target, "extract", {})
    assert probe(result.outputs[0]).audio.codec == codec


@pytest.mark.ffmpeg
def test_extracting_audio_from_a_silent_file_is_refused(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "nothing.mp3")
    with pytest.raises(ConversionError) as excinfo:
        CONVERTER.convert(ctx, [fixture("sample_silent.mp4")], "mp3", "extract", {})
    assert excinfo.value.code == "no_such_stream"


# --------------------------------------------------------------------------- #
# Animations, frames, image sequences
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_video_to_gif_uses_a_palette_and_keeps_every_frame(fixture, make_ctx, tmp_path) -> None:
    from PIL import Image

    src = fixture("sample.mp4")                        # 3 s, 320x240
    ctx = make_ctx(tmp_path / "clip.gif")
    result = CONVERTER.convert(ctx, [src], "gif", None, {"fps": 10, "width": 160, "colors": 64})
    with Image.open(result.outputs[0]) as image:
        assert image.size == (160, 120)
        assert 28 <= image.n_frames <= 32              # 3 s at 10 fps
    assert result.info["fps"] == 10


@pytest.mark.ffmpeg
def test_video_to_animated_webp_and_apng(fixture, make_ctx, tmp_path) -> None:
    from PIL import Image

    src = fixture("sample.mp4")
    ctx = make_ctx(tmp_path / "clip.webp")
    webp = CONVERTER.convert(ctx, [src], "webp", None, {"fps": 5, "width": 120}).outputs[0]
    with Image.open(webp) as image:
        assert image.size == (120, 90)
        assert getattr(image, "n_frames", 1) > 1
    ctx = make_ctx(tmp_path / "clip.apng")
    apng = CONVERTER.convert(ctx, [src], "apng", None, {"fps": 5, "width": 120}).outputs[0]
    with Image.open(apng) as image:
        assert image.size == (120, 90)
        assert getattr(image, "n_frames", 1) > 1


@pytest.mark.ffmpeg
def test_frames_are_exported_one_file_per_frame(fixture, make_ctx, tmp_path) -> None:
    from PIL import Image

    src = fixture("sample.mp4")
    ctx = make_ctx(tmp_path / "frames", arity=Arity.ONE_TO_MANY, extension=".png")
    result = CONVERTER.convert(ctx, [src], "png", None, {"interval": 1.0})
    assert 2 <= len(result.outputs) <= 4               # a 3 s clip, one frame per second
    assert result.info["frames"] == len(result.outputs)
    for produced in result.outputs:
        assert produced.is_file() and produced.stat().st_size > 0
    with Image.open(result.outputs[0]) as image:
        assert image.size == (320, 240)
    names = [p.name for p in result.outputs]
    assert names == sorted(names) and names[0].endswith("_001.png")


@pytest.mark.ffmpeg
def test_a_thumbnail_at_one_timestamp_is_a_single_file(fixture, make_ctx, tmp_path) -> None:
    from PIL import Image

    ctx = make_ctx(tmp_path / "thumb", arity=Arity.ONE_TO_MANY, extension=".jpg")
    result = CONVERTER.convert(ctx, [fixture("sample.mp4")], "jpg", None,
                               {"timestamp": 1.5, "resolution": "custom", "width": 160})
    assert len(result.outputs) == 1
    with Image.open(result.outputs[0]) as image:
        assert image.format == "JPEG"
        assert image.size == (160, 120)


@pytest.mark.ffmpeg
def test_a_fixed_number_of_evenly_spaced_frames_is_exported(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "six", arity=Arity.ONE_TO_MANY, extension=".png")
    result = CONVERTER.convert(ctx, [fixture("sample.mp4")], "png", None, {"count": 6})
    assert len(result.outputs) == 6
    assert all(p.is_file() for p in result.outputs)


@pytest.mark.ffmpeg
def test_an_image_sequence_becomes_a_video(fixture, make_ctx, tmp_path) -> None:
    frames = [fixture("sample.png")] * 10
    ctx = make_ctx(tmp_path / "sequence.mp4")
    result = CONVERTER.convert(ctx, frames, "mp4", None, {"fps": 10, "preset": "ultrafast"})
    produced = probe(result.outputs[0])
    assert produced.video is not None and produced.video.codec == "h264"
    assert produced.width % 2 == 0 and produced.height % 2 == 0
    assert 0.8 <= produced.duration <= 1.3             # 10 images at 10 fps
    assert result.info["frames"] == 10


@pytest.mark.ffmpeg
def test_an_animated_gif_source_can_be_transcoded(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "fromgif.mp4")
    result = CONVERTER.convert(ctx, [fixture("sample_video.gif")], "mp4", None, {"preset": "ultrafast"})
    produced = probe(result.outputs[0])
    assert produced.video.codec == "h264"
    assert produced.duration > 0


# --------------------------------------------------------------------------- #
# Progress and cancellation
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_progress_climbs_to_the_end_of_the_step(clips, make_ctx, tmp_path) -> None:
    # H.265 at preset "slow" runs long enough for ffmpeg to emit several -progress blocks.
    src = clips("progress", size="640x480", duration=20.0)
    ctx = make_ctx(tmp_path / "progress.mp4")
    CONVERTER.convert(ctx, [src], "mp4", None, {"codec": "h265", "preset": "slow", "crf": 28,
                                                "resolution": "custom", "height": 720})
    fractions = [f for f, _ in make_ctx.progress if f is not None]
    assert fractions, "no progress was reported"
    assert max(fractions) >= 0.9
    streamed = [f for f in fractions if 0.0 < f < 1.0]
    assert len(streamed) >= 2, fractions          # really streamed, not just a 0 -> 1 jump
    assert fractions == sorted(fractions)


@pytest.mark.ffmpeg
def test_cancelling_kills_ffmpeg_and_leaves_no_output(clips, make_ctx, tmp_path) -> None:
    from offconv.core.jobs import CancelToken

    src = clips("cancel", size="640x480", duration=40.0)
    final = tmp_path / "cancelled.mp4"
    token = CancelToken()
    ctx = make_ctx(final, cancel=token)
    temp = ctx.temp_output(final)
    raised: list[BaseException] = []

    def run() -> None:
        try:
            CONVERTER.convert(ctx, [src], "mp4", None,
                              {"codec": "h265", "preset": "slow", "crf": 18,
                               "resolution": "custom", "width": 1280})
        except BaseException as exc:
            raised.append(exc)

    worker = threading.Thread(target=run, name="cancel-test")
    worker.start()
    time.sleep(1.0)
    assert worker.is_alive(), "the encode finished before it could be cancelled"
    started = time.monotonic()
    token.trip("test")
    worker.join(5.0)
    elapsed = time.monotonic() - started
    assert not worker.is_alive()
    assert elapsed < 2.0, f"ffmpeg took {elapsed:.1f}s to die"
    assert raised and isinstance(raised[0], Cancelled)
    assert not temp.exists()
    assert not final.exists()
