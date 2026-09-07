"""Tests for the ``media_audio`` converter (DESIGN 5.4, test plan 9.3 / 9.4).

Every produced file is re-opened with ``ffprobe``: codec, duration, channel count, sample rate and
bitrate are asserted, never just "the file exists".
"""
from __future__ import annotations

from pathlib import Path

import pytest

from offconv.backends import ffmpeg
from offconv.converters import media_audio
from offconv.converters.media_audio import MediaAudioConverter
from offconv.core.converter import Arity
from offconv.core.errors import ConversionError

CONVERTER = MediaAudioConverter()


def probe(path: Path) -> ffmpeg.MediaInfo:
    return ffmpeg.probe_media(Path(path), refresh=True)


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(final) -> ConvertContext``; ``make_ctx.progress`` records every progress report."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, job_id: str = "MEDIASND") -> ConvertContext:
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[Path(final)],
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress            # type: ignore[attr-defined]
    return _make


# --------------------------------------------------------------------------- #
# Capabilities and options (no external tool)
# --------------------------------------------------------------------------- #

def test_capabilities_cover_every_designed_target() -> None:
    targets = {cap.target for cap in CONVERTER.capabilities}
    assert targets == {"mp3", "m4a", "aac", "flac", "wav", "ogg", "opus", "wma", "aiff", "alac", "ac3"}
    sources = {source for cap in CONVERTER.capabilities for source in cap.sources}
    for audio in ("mp3", "wav", "flac", "aac", "m4a", "ogg", "opus", "wma", "aiff", "amr", "wv",
                  "ape", "mka", "ac3", "dts", "caf", "alac"):
        assert audio in sources, audio
    for video in ("mp4", "mkv", "mov", "avi", "webm", "wmv", "flv", "ts"):
        assert video in sources, video                    # "the audio track of any video"
    assert "gif" not in sources                           # a GIF never carries sound


def test_capabilities_run_on_the_media_lane_and_only_wav_is_a_hub() -> None:
    hubs = [cap for cap in CONVERTER.capabilities if cap.hub]
    assert [cap.target for cap in hubs] == ["wav"]        # "wav" is a hub format (4.5)
    for cap in CONVERTER.capabilities:
        assert cap.lane == "media"
        assert cap.timeout_s is None
        assert cap.requires == ("ffmpeg",)
        assert cap.arity is Arity.ONE_TO_ONE


def test_options_reuse_the_shared_vocabulary() -> None:
    schema = MediaAudioConverter.options
    for key in ("mode", "bitrate_kbps", "quality", "sample_rate", "channels", "normalize",
                "trim_start", "trim_end", "keep_metadata"):
        assert key in schema, key
    defaults = schema.defaults()
    assert defaults["mode"] == "bitrate"
    assert defaults["bitrate_kbps"] == 192
    assert defaults["channels"] == "keep"
    assert defaults["normalize"] is False
    assert defaults["speed"] == 1.0
    schema.validate(defaults, strict=True)
    assert schema.validate({"channels": "mono"})["channels"] == "mono"


def test_builtin_audio_presets_only_use_known_option_keys() -> None:
    from offconv.core.presets import load_builtin

    voice = next(p for p in load_builtin() if p.id == "voice-memo")
    values = voice.options["media_audio"]
    result, warnings = MediaAudioConverter.options.check(values, strict=False)
    assert not warnings
    assert result["bitrate_kbps"] == 64 and result["channels"] == "mono"


def test_atempo_is_split_into_legal_stages() -> None:
    assert media_audio.atempo_filters(1.0) == []
    assert media_audio.atempo_filters(1.5) == ["atempo=1.5"]
    assert media_audio.atempo_filters(4.0) == ["atempo=2", "atempo=2"]
    assert media_audio.atempo_filters(0.25) == ["atempo=0.5", "atempo=0.5"]
    slow = media_audio.atempo_filters(0.3)
    assert len(slow) == 2 and slow[0] == "atempo=0.5"


def test_the_filter_chain_is_built_in_a_predictable_order() -> None:
    opts = {"volume": -3.0, "normalize": True, "speed": 2.0, "fade_in": 0.5, "fade_out": 1.0}
    chain = media_audio.audio_filters(opts, duration=10.0)
    assert chain[0] == "volume=-3dB"
    assert chain[1] == media_audio.LOUDNORM
    assert chain[2] == "atempo=2"
    assert chain[3] == "afade=t=in:st=0:d=0.5"
    assert chain[4] == "afade=t=out:st=4:d=1"             # 10 s at double speed ends after 5 s
    assert media_audio.audio_filters({}, 10.0) == []


def test_channel_and_bit_depth_helpers() -> None:
    assert media_audio.channel_count("mono") == 1
    assert media_audio.channel_count("stereo") == 2
    assert media_audio.channel_count("keep") is None
    assert media_audio.encoder_for("wav", {"bit_depth": 16})[0] == "pcm_s16le"
    assert media_audio.encoder_for("wav", {"bit_depth": 24})[0] == "pcm_s24le"
    assert media_audio.encoder_for("aiff", {"bit_depth": 24})[0] == "pcm_s24be"
    assert media_audio.encoder_for("aac", {})[1] == ["-f", "adts"]


# --------------------------------------------------------------------------- #
# Transcoding (ffmpeg)
# --------------------------------------------------------------------------- #

@pytest.mark.ffmpeg
def test_wav_to_mp3_keeps_the_duration_and_applies_the_bitrate(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.wav")                           # 2 s, 44.1 kHz mono
    ctx = make_ctx(tmp_path / "voice.mp3")
    result = CONVERTER.convert(ctx, [src], "mp3", None, {"bitrate_kbps": 128})
    produced = probe(result.outputs[0])
    assert produced.audio is not None and produced.audio.codec == "mp3"
    assert abs(produced.duration - 2.0) <= 0.2
    assert 100_000 <= produced.bit_rate <= 160_000
    assert not produced.has_video


@pytest.mark.ffmpeg
@pytest.mark.parametrize(("target", "codec"), [
    ("m4a", "aac"),
    ("aac", "aac"),
    ("flac", "flac"),
    ("ogg", "vorbis"),
    ("opus", "opus"),
    ("wma", "wmav2"),
    ("aiff", "pcm_s16be"),
    ("alac", "alac"),
    ("ac3", "ac3"),
    ("wav", "pcm_s16le"),
])
def test_every_audio_target_gets_its_encoder(fixture, make_ctx, tmp_path, target, codec) -> None:
    src = fixture("sample.wav")
    from offconv.core import formats as F

    ctx = make_ctx(tmp_path / f"track{F.output_extension(target)}")
    result = CONVERTER.convert(ctx, [src], target, None, {})
    produced = probe(result.outputs[0])
    assert produced.audio is not None and produced.audio.codec == codec
    assert abs(produced.duration - 2.0) <= 0.3


@pytest.mark.ffmpeg
def test_mp3_to_m4a_is_the_default_route_for_mp3(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "song.m4a")
    result = CONVERTER.convert(ctx, [fixture("sample.mp3")], "m4a", None, {"bitrate_kbps": 96})
    produced = probe(result.outputs[0])
    assert produced.audio.codec == "aac"
    assert abs(produced.duration - 2.0) <= 0.3


@pytest.mark.ffmpeg
def test_stereo_is_downmixed_and_resampled(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample_stereo.wav")
    assert probe(src).audio.channels == 2
    ctx = make_ctx(tmp_path / "mono.flac")
    result = CONVERTER.convert(ctx, [src], "flac", None, {"channels": "mono", "sample_rate": 22050})
    produced = probe(result.outputs[0])
    assert produced.audio.channels == 1
    assert produced.audio.sample_rate == 22050


@pytest.mark.ffmpeg
def test_a_24_bit_wav_is_written_when_asked(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "hires.wav")
    result = CONVERTER.convert(ctx, [fixture("sample.flac")], "wav", None, {"bit_depth": 24})
    assert probe(result.outputs[0]).audio.codec == "pcm_s24le"


@pytest.mark.ffmpeg
def test_the_audio_track_of_a_video_is_transcoded(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.mkv")                           # h264 + aac
    ctx = make_ctx(tmp_path / "track.mp3")
    result = CONVERTER.convert(ctx, [src], "mp3", None, {"bitrate_kbps": 160})
    produced = probe(result.outputs[0])
    assert produced.audio.codec == "mp3"
    assert not produced.has_video                         # the picture is dropped, not copied
    assert abs(produced.duration - 3.0) <= 0.3


@pytest.mark.ffmpeg
def test_a_silent_video_cannot_be_turned_into_audio(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "silence.mp3")
    with pytest.raises(ConversionError) as excinfo:
        CONVERTER.convert(ctx, [fixture("sample_silent.mp4")], "mp3", None, {})
    assert excinfo.value.code == "ffmpeg_invalid_media"
    assert not (tmp_path / "silence.mp3").exists()


@pytest.mark.ffmpeg
def test_trimming_and_speed_change_the_duration(fixture, make_ctx, tmp_path) -> None:
    src = fixture("sample.wav")                           # 2 s
    ctx = make_ctx(tmp_path / "part.wav")
    trimmed = CONVERTER.convert(ctx, [src], "wav", None, {"trim_start": 0.5, "trim_end": 1.5})
    assert 0.8 <= probe(trimmed.outputs[0]).duration <= 1.2
    ctx = make_ctx(tmp_path / "fast.wav")
    faster = CONVERTER.convert(ctx, [src], "wav", None, {"speed": 2.0})
    assert 0.8 <= probe(faster.outputs[0]).duration <= 1.2


@pytest.mark.ffmpeg
def test_normalize_volume_and_fades_produce_a_playable_file(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "loud.wav")
    result = CONVERTER.convert(ctx, [fixture("sample_stereo.wav")], "wav", None,
                               {"normalize": True, "volume": -6.0, "fade_in": 0.2, "fade_out": 0.2})
    produced = probe(result.outputs[0])
    assert produced.audio.codec == "pcm_s16le"
    assert abs(produced.duration - 2.0) <= 0.3
    assert result.outputs[0].stat().st_size > 1000


@pytest.mark.ffmpeg
def test_vbr_is_used_where_it_exists_and_warned_about_where_it_does_not(fixture, make_ctx,
                                                                       tmp_path) -> None:
    src = fixture("sample.wav")
    ctx = make_ctx(tmp_path / "vbr.mp3")
    lame = CONVERTER.convert(ctx, [src], "mp3", None, {"mode": "vbr", "quality": 90})
    assert media_audio.WARN_VBR_UNSUPPORTED not in lame.warnings
    assert probe(lame.outputs[0]).audio.codec == "mp3"
    ctx = make_ctx(tmp_path / "vbr.opus")
    opus = CONVERTER.convert(ctx, [src], "opus", None, {"mode": "vbr", "quality": 90})
    assert media_audio.WARN_VBR_UNSUPPORTED in opus.warnings
    assert probe(opus.outputs[0]).audio.codec == "opus"


@pytest.mark.ffmpeg
def test_progress_reaches_the_end_of_the_step(fixture, make_ctx, tmp_path) -> None:
    ctx = make_ctx(tmp_path / "progress.flac")
    CONVERTER.convert(ctx, [fixture("sample.wav")], "flac", None, {})
    fractions = [f for f, _ in make_ctx.progress if f is not None]
    assert fractions and max(fractions) >= 0.9
