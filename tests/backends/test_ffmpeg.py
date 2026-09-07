"""ffmpeg backend tests (DESIGN 4.11 and 9.4).

The parser / builder tests always run; everything that starts a process is marked ``ffmpeg``
and skipped when the binaries are not discoverable.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from offconv.backends import ffmpeg as ff
from offconv.core import errors

VERSION_TEXT = """ffmpeg version 9.0-full_build-www.gyan.dev Copyright (c) 2000-2025 the FFmpeg developers
built with gcc 15.2.0 (Rev8, Built by MSYS2 project)
configuration: --enable-gpl --enable-libx264
"""

ENCODERS_TEXT = """Encoders:
 V..... = Video
 ------
 V....D libx264              libx264 H.264 / AVC
 V....D libx265              libx265 H.265 / HEVC
 A....D aac                  AAC (Advanced Audio Coding)
 A....D libmp3lame           libmp3lame MP3
 S....D srt                  SubRip subtitle
"""


# --------------------------------------------------------------------------- #
# Discovery and probing
# --------------------------------------------------------------------------- #

def test_parse_version_and_encoders() -> None:
    assert ff.parse_version(VERSION_TEXT) == "9.0-full_build-www.gyan.dev"
    assert ff.parse_version("nothing here") == ""
    names = ff.parse_encoders(ENCODERS_TEXT)
    assert names == ("libx264", "libx265", "aac", "libmp3lame", "srt")


def test_settings_path_wins_over_path(app_settings, tmp_path, monkeypatch) -> None:
    fake = tmp_path / ff.EXE_NAME
    fake.write_bytes(b"not really ffmpeg")
    app_settings.ffmpeg_path = str(fake)
    assert ff.find_ffmpeg(app_settings) == fake
    app_settings.ffmpeg_path = str(tmp_path)          # a folder is accepted too
    assert ff.find_ffmpeg(app_settings) == fake


def test_require_reports_a_missing_backend(app_settings, monkeypatch) -> None:
    monkeypatch.setattr(ff, "find_ffmpeg", lambda settings=None: None)
    ff.clear_cache()
    assert ff.probe(app_settings).available is False
    with pytest.raises(errors.ConversionError) as excinfo:
        ff.require(app_settings)
    assert excinfo.value.code == "backend_missing"
    ff.clear_cache()


@pytest.mark.ffmpeg
def test_probe_finds_version_encoders_and_ffprobe(app_settings) -> None:
    ff.clear_cache()
    result = ff.probe(app_settings)
    assert result.available and result.version
    assert Path(result.path).is_file()
    assert "libx264" in result.extra["encoders"]
    assert Path(result.extra["ffprobe"]).is_file()
    assert ff.has_encoder("aac", app_settings)
    assert not ff.has_encoder("no_such_encoder", app_settings)


# --------------------------------------------------------------------------- #
# Command builder
# --------------------------------------------------------------------------- #

def test_global_arguments_come_first(tmp_path) -> None:
    argv = ff.Cmd().input(tmp_path / "in.avi").out(tmp_path / "out.mp4").build("ffmpeg")
    assert argv[0] == "ffmpeg"
    assert argv[1:1 + len(ff.GLOBAL_ARGS)] == list(ff.GLOBAL_ARGS)
    assert "-progress" in argv and "pipe:1" in argv and "-nostdin" in argv and "-y" in argv


def test_builder_orders_input_video_audio_output(tmp_path) -> None:
    cmd = (ff.Cmd()
           .input(tmp_path / "in.avi", ss=1.5, to=3)
           .video("libx264", crf=23, preset="medium", filters=[ff.scale_filter(720)], fps=30)
           .audio("aac", bitrate_kbps=128, ar=48000, ac=2)
           .map("0:v:0", "0:a?")
           .out(tmp_path / "out.mp4", faststart=True))
    argv = cmd.build("ffmpeg")
    assert argv[-1] == str(tmp_path / "out.mp4")
    assert argv[argv.index("-ss") + 1] == "1.5"
    assert argv[argv.index("-to") + 1] == "3"
    assert argv.index("-i") < argv.index("-c:v") < argv.index("-c:a")
    assert argv[argv.index("-vf") + 1] == "scale=-2:720"
    assert argv[argv.index("-b:a") + 1] == "128k"
    assert argv[argv.index("-movflags") + 1] == "+faststart"
    assert argv.count("-map") == 2
    assert cmd.output_path == tmp_path / "out.mp4"


def test_scale_filter_is_always_even() -> None:
    assert ff.scale_filter(721) == "scale=-2:721"        # -2 keeps the other side even
    assert ff.scale_filter(width=640) == "scale=640:-2"
    with pytest.raises(ValueError):
        ff.scale_filter()


def test_build_without_output_is_refused() -> None:
    with pytest.raises(ValueError):
        ff.Cmd().build()


def test_no_video_and_no_audio(tmp_path) -> None:
    argv = ff.Cmd().input(tmp_path / "a.mp4").no_video().audio("libmp3lame").out(tmp_path / "a.mp3").build()
    assert "-vn" in argv and "-c:a" in argv


# --------------------------------------------------------------------------- #
# Progress parser
# --------------------------------------------------------------------------- #

def test_progress_uses_out_time_us_and_is_monotonic() -> None:
    parser = ff.FfmpegProgress(10.0)
    assert parser("frame=12") is None
    assert parser("out_time_us=2500000") == pytest.approx(0.25)
    assert parser("out_time_us=1000000") is None          # never goes backwards
    assert parser("out_time_us=9000000") == pytest.approx(0.9)
    assert parser("progress=end") == 1.0
    assert parser.done and parser.fraction == 1.0


def test_progress_falls_back_to_out_time_ms() -> None:
    parser = ff.FfmpegProgress(4.0)
    assert parser("out_time_ms=2000000") == pytest.approx(0.5)   # ffmpeg reports microseconds here too


def test_progress_is_indeterminate_without_a_duration() -> None:
    parser = ff.FfmpegProgress(None)
    assert parser("out_time_us=1000000") is None
    assert parser("progress=end") == 1.0


def test_progress_ignores_junk() -> None:
    parser = ff.FfmpegProgress(1.0)
    assert parser("") is None
    assert parser("no equals sign") is None
    assert parser("speed=2.5x") is None and parser.speed == "2.5x"


# --------------------------------------------------------------------------- #
# ffprobe
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_probe_media_reads_streams_and_caches(fixture, app_settings) -> None:
    ff.clear_cache()
    avi = fixture("sample.avi")
    info = ff.probe_media(avi, app_settings)
    assert info.duration > 1.0
    assert info.has_video and not info.has_cover_art
    assert (info.width, info.height) == (320, 240)
    assert info.fps == pytest.approx(25.0, abs=0.1)
    assert info.video is not None and info.video.codec
    assert ff.probe_media(avi, app_settings) is info          # cached per path + mtime + size
    assert ff.media_duration(avi, app_settings) == pytest.approx(info.duration)


@pytest.mark.ffmpeg
def test_probe_media_refuses_a_file_that_is_not_media(tmp_path, app_settings) -> None:
    junk = tmp_path / "not-really.mp4"
    junk.write_bytes(bytes(range(256)) * 40)
    with pytest.raises(errors.ConversionError) as excinfo:
        ff.probe_media(junk, app_settings)
    assert excinfo.value.code in ("ffmpeg_invalid_media", "process_failed")


@pytest.mark.ffmpeg
def test_probe_media_reports_a_missing_input(app_settings, tmp_path) -> None:
    with pytest.raises(errors.ConversionError) as excinfo:
        ff.probe_media(tmp_path / "nope.mp4", app_settings)
    assert excinfo.value.code == "input_missing"


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_avi_to_mp4_reports_monotonic_progress(fixture, make_ctx, tmp_path, app_settings) -> None:
    """9.4: a real transcode whose progress is monotonic and reaches >= 0.9 before it ends."""
    source = fixture("sample.avi")
    out = tmp_path / "out.mp4"
    ctx = make_ctx([out])
    duration = ff.probe_media(source, app_settings).duration
    cmd = (ff.Cmd()
           .input(source)
           .video("libx264", crf=28, preset="ultrafast", pix_fmt="yuv420p")
           .audio("aac", bitrate_kbps=96)
           .out(out, faststart=True))
    ff.run_ffmpeg(ctx, cmd, duration)

    assert out.is_file() and out.stat().st_size > 0
    fractions = [f for f, _ in make_ctx.progress if f is not None]
    assert fractions == sorted(fractions), fractions
    assert max(fractions) >= 0.9
    assert fractions[-1] == 1.0
    result = ff.probe_media(out, app_settings)
    assert result.video is not None and result.video.codec == "h264"
    assert result.duration == pytest.approx(duration, abs=0.3)


@pytest.mark.ffmpeg
def test_cancel_kills_ffmpeg_within_two_seconds(make_ctx, tmp_path) -> None:
    """9.4: cancel mid-encode kills ffmpeg within 2 s and leaves no final file."""
    from offconv.core.jobs import CancelToken

    final = tmp_path / "cancelled.mp4"
    ctx = make_ctx([final], cancel=CancelToken())
    temp = ctx.temp_output(final)
    cmd = (ff.Cmd()
           .lavfi("testsrc=size=640x480:rate=30", duration=120)
           .video("libx264", crf=18, preset="veryslow")
           .out(temp))
    outcome: list[object] = []

    def worker() -> None:
        try:
            ff.run_ffmpeg(ctx, cmd, 120.0)
            outcome.append("finished")
        except BaseException as exc:      # the test wants whatever came out
            outcome.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not any(f for f, _ in make_ctx.progress if f) and time.monotonic() < deadline:
        time.sleep(0.05)

    started = time.monotonic()
    ctx.cancel.trip("cancel")
    thread.join(timeout=5)
    elapsed = time.monotonic() - started

    assert not thread.is_alive()
    assert elapsed < 2.0, f"ffmpeg took {elapsed:.1f}s to die"
    assert outcome and isinstance(outcome[0], errors.Cancelled)
    assert not final.exists()


@pytest.mark.ffmpeg
def test_a_broken_input_is_mapped_to_a_user_error(make_ctx, tmp_path) -> None:
    junk = tmp_path / "broken-source.mp4"
    junk.write_bytes(bytes(range(256)) * 40)
    out = tmp_path / "broken.mp4"
    ctx = make_ctx([out])
    cmd = ff.Cmd().input(junk).video("libx264").out(out)
    with pytest.raises(errors.ConversionError) as excinfo:
        ff.run_ffmpeg(ctx, cmd, None)
    assert excinfo.value.code in ("ffmpeg_invalid_media", "process_failed")
    assert excinfo.value.detail


@pytest.mark.ffmpeg
def test_an_unknown_encoder_is_named_in_the_error(fixture, make_ctx, tmp_path) -> None:
    out = tmp_path / "unknown.mp4"
    ctx = make_ctx([out])
    cmd = ff.Cmd().input(fixture("sample.avi")).video("libnosuchcodec").out(out)
    with pytest.raises(errors.ConversionError) as excinfo:
        ff.run_ffmpeg(ctx, cmd, 3.0)
    assert excinfo.value.code == "ffmpeg_missing_encoder"
    assert excinfo.value.extra.get("encoder") == "libnosuchcodec"


@pytest.mark.ffmpeg
def test_remux_keeps_the_codec(fixture, make_ctx, tmp_path, app_settings) -> None:
    source = fixture("sample.mp4")
    out = tmp_path / "remuxed.mkv"
    ctx = make_ctx([out])
    before = ff.probe_media(source, app_settings)
    ff.run_ffmpeg(ctx, ff.Cmd().input(source).opts("-c", "copy").out(out), before.duration)
    after = ff.probe_media(out, app_settings)
    assert after.video is not None and before.video is not None
    assert after.video.codec == before.video.codec
    assert after.duration == pytest.approx(before.duration, abs=0.3)


@pytest.mark.ffmpeg
def test_trim_and_scale(fixture, make_ctx, tmp_path, app_settings) -> None:
    source = fixture("sample.mp4")
    out = tmp_path / "trimmed.mp4"
    ctx = make_ctx([out])
    cmd = (ff.Cmd()
           .input(source, ss=0.5, to=1.5)
           .video("libx264", crf=30, preset="ultrafast", filters=[ff.scale_filter(120)])
           .no_audio()
           .out(out))
    ff.run_ffmpeg(ctx, cmd, 1.0)
    info = ff.probe_media(out, app_settings)
    assert info.duration == pytest.approx(1.0, abs=0.2)
    assert info.height == 120
    assert info.width % 2 == 0          # scale=-2:H keeps the free side even


@pytest.mark.ffmpeg
def test_extract_audio_to_mp3(fixture, make_ctx, tmp_path, app_settings) -> None:
    source = fixture("sample.mp4")
    out = tmp_path / "audio.mp3"
    ctx = make_ctx([out])
    duration = ff.probe_media(source, app_settings).duration
    cmd = ff.Cmd().input(source).no_video().audio("libmp3lame", bitrate_kbps=128, ar=44100).out(out)
    ff.run_ffmpeg(ctx, cmd, duration)
    info = ff.probe_media(out, app_settings)
    assert info.audio is not None and info.audio.codec == "mp3"
    assert info.audio.sample_rate == 44100
    assert not info.has_video


@pytest.mark.ffmpeg
def test_run_ffprobe_returns_json(fixture, app_settings) -> None:
    completed = ff.run_ffprobe(["-v", "error", "-print_format", "json", "-show_format",
                               str(fixture("sample.wav"))], app_settings)
    assert '"format"' in completed.stdout
