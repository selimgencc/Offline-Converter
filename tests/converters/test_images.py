"""Image converter tests (DESIGN 5.3).

Every assertion re-opens the produced file with Pillow (or PyMuPDF for the SVG edges) and checks
the real result: container format, pixel size, mode, frame count, ICO size list and colours.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageSequence

from offconv.backends import pillow as P
from offconv.converters import images as M
from offconv.converters.images import ImagesConverter
from offconv.core import errors, formats
from offconv.core.converter import Arity
from offconv.core.naming import OutputPlan

# Sources the offline fixture set provides, and every target the converter writes.
MATRIX_SOURCES = ["sample.png", "sample.jpg", "sample.gif", "sample.tiff", "sample.webp",
                  "sample.avif", "sample.heic", "sample.bmp", "sample.tga", "sample.ico"]
MATRIX_TARGETS = ["png", "jpg", "webp", "avif", "heic", "bmp", "tiff", "gif", "apng", "ico",
                  "jp2", "tga", "pcx", "ppm", "qoi"]

I18N_DIR = Path(__file__).resolve().parents[2] / "src" / "offconv" / "resources" / "i18n"


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #

@pytest.fixture
def images_ctx(app_settings, fake_backends, tmp_path):
    """``images_ctx(final=...)`` / ``images_ctx(directory=...)`` -> a real :class:`ConvertContext`."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path | None = None, *, directory: Path | None = None, extension: str = ".png",
              cancel=None, job_id: str = "IMGJOB1") -> ConvertContext:
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        plan = None
        planned: list[Path] = []
        if directory is not None:
            plan = OutputPlan((directory,), Arity.ONE_TO_MANY, directory=directory,
                              file_template="{stem}_{index:03d}", extension=extension,
                              fields={"stem": "frames"})
            planned = [directory]
        elif final is not None:
            plan = OutputPlan((final,), Arity.ONE_TO_ONE, extension=final.suffix)
            planned = [final]
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=work, settings=app_settings,
                              backends=fake_backends, planned_outputs=planned, output_plan=plan,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress            # type: ignore[attr-defined]
    return _make


@pytest.fixture
def converter() -> ImagesConverter:
    return ImagesConverter()


def convert_one(converter, images_ctx, source: Path, target: str, *, op: str | None = None,
                tmp_path: Path | None = None, **opts):
    """Run a 1:1 conversion and return ``(result, output path)``."""
    final = (tmp_path or source.parent) / f"out{formats.output_extension(target)}"
    ctx = images_ctx(final)
    result = converter.convert(ctx, [source], target, op, opts)
    assert len(result.outputs) == 1
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0
    return result, out


def frame_count(path: Path) -> int:
    with Image.open(path) as image:
        return int(getattr(image, "n_frames", 1))


# --------------------------------------------------------------------------- #
# Declaration
# --------------------------------------------------------------------------- #

def test_converter_declares_the_expected_shape(converter) -> None:
    assert converter.id == "images"
    assert converter.name == "images.conv"
    assert converter.capabilities
    for cap in converter.capabilities:
        assert cap.lane == "cpu"
        assert "pillow" in cap.requires
        assert formats.is_known(cap.target)
        assert all(formats.is_known(src) for src in cap.sources)
        assert not (cap.arity is Arity.ONE_TO_MANY and cap.hub)


def test_every_declared_target_is_writable_by_pillow() -> None:
    for target in M.TARGETS:
        if target == "jxl":                      # optional plugin, may be absent
            continue
        assert P.supports(target), target


def test_options_defaults_validate_strictly(converter) -> None:
    values = converter.options.validate(converter.options.defaults(), strict=True)
    assert values["quality"] == 85
    assert values["resize_mode"] == "none"
    assert values["keep_metadata"] is True
    assert set(converter.chain_options.keys()) <= set(converter.options.keys())


def test_i18n_fragments_have_identical_keys() -> None:
    en = json.loads((I18N_DIR / "en.images.json").read_text(encoding="utf-8"))
    tr = json.loads((I18N_DIR / "tr.images.json").read_text(encoding="utf-8"))
    assert set(en) == set(tr)
    assert en["images.conv"] and tr["images.conv"]
    for key in ("images.opt.rotate", "images.opt.tiff_compression", "images.warn.animation_lost"):
        assert key in en


def test_every_option_label_key_is_translated(converter) -> None:
    from offconv.i18n import catalog

    for lang in ("en", "tr"):
        table = catalog(lang)
        for spec in converter.options:
            assert spec.label in table, f"{lang}: {spec.label}"
            assert spec.help in table, f"{lang}: {spec.help}"
            for _value, label in spec.choices:
                assert label in table, f"{lang}: {label}"


# --------------------------------------------------------------------------- #
# The raster matrix
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("target", MATRIX_TARGETS)
@pytest.mark.parametrize("name", MATRIX_SOURCES)
def test_source_to_target_matrix(converter, images_ctx, fixture, tmp_path, name, target) -> None:
    source = fixture(name)
    with Image.open(source) as probe:
        expected_size = probe.size
    _result, out = convert_one(converter, images_ctx, source, target, tmp_path=tmp_path)
    with Image.open(out) as written:
        assert written.format == P.pil_format(target)
        if target == "ico":
            # ICO stores contained copies, so only the aspect ratio survives.
            assert max(written.size) <= max(expected_size)
        else:
            assert written.size == expected_size


def test_result_info_reports_the_written_size(converter, images_ctx, fixture, tmp_path) -> None:
    result, _out = convert_one(converter, images_ctx, fixture("sample.png"), "jpg", tmp_path=tmp_path)
    assert result.info["size"] == [320, 200]
    assert result.info["frames"] == 1


def test_ico_output_has_no_size_expectation(converter, images_ctx, fixture, tmp_path) -> None:
    result, _out = convert_one(converter, images_ctx, fixture("sample.png"), "ico", tmp_path=tmp_path)
    assert "size" not in result.info


# --------------------------------------------------------------------------- #
# EXIF orientation, metadata and colours
# --------------------------------------------------------------------------- #

def _orientation_six_jpeg(path: Path) -> Path:
    """A 320x200 JPEG tagged orientation 6 (rotate 90° CW when displayed)."""
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = "offconv"
    image = Image.new("RGB", (320, 200), (12, 90, 200))
    image.save(path, "JPEG", quality=92, exif=exif.tobytes())
    return path


def test_exif_orientation_is_applied(converter, images_ctx, tmp_path) -> None:
    source = _orientation_six_jpeg(tmp_path / "rotated.jpg")
    with Image.open(source) as raw:
        assert raw.size == (320, 200)          # stored unrotated
    _result, out = convert_one(converter, images_ctx, source, "png", tmp_path=tmp_path)
    with Image.open(out) as written:
        assert written.size == (200, 320)      # displayed upright


def test_keep_metadata_carries_the_exif_block(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "jpg", tmp_path=tmp_path,
                               keep_metadata=True)
    with Image.open(out) as written:
        assert written.getexif().get(0x010F) == "offconv"


def test_strip_operation_removes_the_metadata(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "jpg", op="strip",
                               tmp_path=tmp_path, keep_metadata=True)
    with Image.open(out) as written:
        assert not written.getexif()


def test_jpeg_exif_is_kept_in_a_tiff(converter, images_ctx, fixture, tmp_path) -> None:
    """A JPEG EXIF block reaches the TIFF (minus the sub-IFD pointers libtiff cannot write)."""
    result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "tiff", tmp_path=tmp_path,
                              keep_metadata=True)
    with Image.open(out) as written:
        assert written.format == "TIFF"
        assert written.size == (320, 200)
        assert written.getexif().get(0x010F) == "offconv"
    assert "images.warn.metadata_dropped" not in result.warnings


def test_jpeg_exif_is_stripped_from_a_tiff_when_asked(converter, images_ctx, fixture, tmp_path) -> None:
    result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "tiff", tmp_path=tmp_path,
                              keep_metadata=False)
    with Image.open(out) as written:
        assert written.format == "TIFF"
        assert 0x010F not in written.getexif()
    assert "images.warn.metadata_dropped" not in result.warnings


def test_alpha_is_flattened_onto_the_background_colour(converter, images_ctx, fixture, tmp_path) -> None:
    source = fixture("sample.png")             # bottom-right quarter is fully transparent
    with Image.open(source) as raw:
        assert raw.mode == "RGBA"
        assert raw.getpixel((310, 195))[3] == 0
    _result, out = convert_one(converter, images_ctx, source, "jpg", tmp_path=tmp_path,
                               background="#ff0000")
    with Image.open(out) as written:
        red, green, blue = written.convert("RGB").getpixel((310, 195))
        assert red > 230 and green < 30 and blue < 30


def test_alpha_survives_a_transparency_capable_target(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "webp", tmp_path=tmp_path)
    with Image.open(out) as written:
        assert written.mode == "RGBA"
        assert written.getpixel((310, 195))[3] == 0


def test_flatten_option_fills_alpha_on_a_png(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "png", tmp_path=tmp_path,
                               flatten=True, background="#00ff00")
    with Image.open(out) as written:
        assert written.mode == "RGB"
        assert written.getpixel((310, 195)) == (0, 255, 0)


def test_grayscale_writes_a_single_channel_image(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "png", tmp_path=tmp_path,
                               grayscale=True)
    with Image.open(out) as written:
        assert written.mode == "L"
        assert written.size == (320, 200)


def test_grayscale_falls_back_to_rgb_for_writers_without_gray(converter, images_ctx, fixture,
                                                              tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "qoi", tmp_path=tmp_path,
                               grayscale=True)
    with Image.open(out) as written:
        assert written.mode == "RGB"
        red, green, blue = written.getpixel((10, 10))
        assert red == green == blue


# --------------------------------------------------------------------------- #
# Resize, rotate, flip
# --------------------------------------------------------------------------- #

def test_target_size_helper_covers_every_mode() -> None:
    assert M.target_size((400, 200), {"resize_mode": "none"}) is None
    assert M.target_size((400, 200), {"resize_mode": "percent", "percent": 50}) == (200, 100)
    assert M.target_size((400, 200), {"resize_mode": "exact", "width": 50, "height": 50}) == (50, 50)
    assert M.target_size((400, 200), {"resize_mode": "fit", "width": 100, "height": 100}) == (100, 50)
    assert M.target_size((400, 200), {"resize_mode": "long_edge", "width": 100}) == (100, 50)
    assert M.target_size((100, 200), {"resize_mode": "long_edge", "width": 100}) == (50, 100)
    # no_upscale keeps the original size, and switching it off allows growing
    assert M.target_size((100, 50), {"resize_mode": "percent", "percent": 200}) is None
    assert M.target_size((100, 50), {"resize_mode": "percent", "percent": 200,
                                     "no_upscale": False}) == (200, 100)


@pytest.mark.parametrize(("opts", "expected"), [
    ({"resize_mode": "fit", "width": 800, "height": 800}, (800, 500)),
    ({"resize_mode": "long_edge", "width": 1000}, (1000, 625)),
    ({"resize_mode": "percent", "percent": 25}, (1000, 625)),
    ({"resize_mode": "exact", "width": 300, "height": 300}, (300, 300)),
    ({"resize_mode": "none"}, (4000, 2500)),
])
def test_large_jpeg_resize_modes(converter, images_ctx, fixture, tmp_path, opts, expected) -> None:
    source = fixture("sample_large.jpg")
    _result, out = convert_one(converter, images_ctx, source, "jpg", tmp_path=tmp_path, **opts)
    with Image.open(out) as written:
        assert written.size == expected


def test_no_upscale_keeps_a_small_image_small(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "png", tmp_path=tmp_path,
                               resize_mode="long_edge", width=2000, no_upscale=True)
    with Image.open(out) as written:
        assert written.size == (320, 200)


def test_rotate_and_flip(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.jpg"), "png", tmp_path=tmp_path,
                               rotate=90)
    with Image.open(out) as written:
        assert written.size == (200, 320)
    _result, flipped = convert_one(converter, images_ctx, fixture("sample.jpg"), "png",
                                   tmp_path=tmp_path / "flip", flip="horizontal")
    with Image.open(fixture("sample.jpg")) as raw, Image.open(flipped) as written:
        assert written.size == raw.size
        assert written.convert("RGB").getpixel((5, 5)) == raw.convert("RGB").getpixel((314, 5))


# --------------------------------------------------------------------------- #
# Same-format operations
# --------------------------------------------------------------------------- #

def test_resize_operation_keeps_the_format(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "png", op="resize",
                               tmp_path=tmp_path, resize_mode="percent", percent=50)
    with Image.open(out) as written:
        assert written.format == "PNG"
        assert written.size == (160, 100)


def test_reencode_operation_shrinks_a_jpeg(converter, images_ctx, fixture, tmp_path) -> None:
    source = fixture("sample_large.jpg")
    _result, out = convert_one(converter, images_ctx, source, "jpg", op="reencode", tmp_path=tmp_path,
                               quality=35)
    assert out.stat().st_size < source.stat().st_size
    with Image.open(out) as written:
        assert written.format == "JPEG"
        assert written.size == (4000, 2500)


def test_every_writable_format_has_the_three_same_format_ops(converter) -> None:
    ops = {(cap.target, cap.op) for cap in converter.capabilities if cap.op in M.SAME_FORMAT_OPS}
    for target in M.TARGETS:
        for op in M.SAME_FORMAT_OPS:
            assert (target, op) in ops


# --------------------------------------------------------------------------- #
# Animation
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("target", ["gif", "webp", "apng", "tiff"])
def test_animated_gif_keeps_every_frame(converter, images_ctx, fixture, tmp_path, target) -> None:
    source = fixture("sample.gif")
    assert frame_count(source) == 5
    result, out = convert_one(converter, images_ctx, source, target, tmp_path=tmp_path)
    assert frame_count(out) == 5
    assert result.info["frames"] == 5
    with Image.open(out) as written:
        assert written.format == P.pil_format(target)
        assert written.size == (320, 200)


def test_animation_fps_and_loop_reach_the_file(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.gif"), "gif", tmp_path=tmp_path,
                               fps=10, loop=3)
    with Image.open(out) as written:
        assert written.info["duration"] == 100
        assert written.info["loop"] == 3


def test_frame_range_selects_a_subset(converter, images_ctx, fixture, tmp_path) -> None:
    result, out = convert_one(converter, images_ctx, fixture("sample.gif"), "webp", tmp_path=tmp_path,
                              pages="2-3")
    assert frame_count(out) == 2
    assert result.info["frames"] == 2


def test_animation_resize_applies_to_every_frame(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.gif"), "webp", tmp_path=tmp_path,
                               resize_mode="percent", percent=50)
    with Image.open(out) as written:
        assert written.size == (160, 100)
        assert written.n_frames == 5


def test_a_still_target_keeps_the_first_frame_and_warns(converter, images_ctx, fixture, tmp_path) -> None:
    result, out = convert_one(converter, images_ctx, fixture("sample.gif"), "jpg", tmp_path=tmp_path)
    assert frame_count(out) == 1
    assert "images.warn.animation_lost" in result.warnings
    assert result.info["source_frames"] == 5


def test_bad_frame_range_is_a_user_error(converter, images_ctx, fixture, tmp_path) -> None:
    final = tmp_path / "out.webp"
    ctx = images_ctx(final)
    with pytest.raises(errors.ConversionError) as excinfo:
        converter.convert(ctx, [fixture("sample.gif")], "webp", None, {"pages": "40-50"})
    assert excinfo.value.kind == "input"
    assert excinfo.value.code == "bad_page_range" and excinfo.value.extra["option"] == "pages"


# --------------------------------------------------------------------------- #
# split (1:n): animation frames and multi-page TIFF
# --------------------------------------------------------------------------- #

def _multipage_tiff(path: Path, count: int = 3, size: tuple[int, int] = (120, 80)) -> Path:
    colours = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)][:count]
    pages = [Image.new("RGB", size, colour) for colour in colours]
    pages[0].save(path, "TIFF", save_all=True, append_images=pages[1:], compression="tiff_lzw")
    return path


def test_split_writes_one_png_per_animation_frame(converter, images_ctx, fixture, tmp_path) -> None:
    directory = tmp_path / "frames"
    ctx = images_ctx(directory=directory, extension=".png")
    result = converter.convert(ctx, [fixture("sample.gif")], "png", "split", {})
    assert len(result.outputs) == 5
    assert result.info["pages"] == 5
    names = sorted(Path(p).name for p in result.outputs)
    assert names[0].endswith("frames_001.png") and names[-1].endswith("frames_005.png")
    for path in result.outputs:
        with Image.open(path) as page:
            assert page.format == "PNG"
            assert page.size == (320, 200)


def test_split_writes_one_jpeg_per_tiff_page(converter, images_ctx, tmp_path) -> None:
    source = _multipage_tiff(tmp_path / "multi.tiff", count=3)
    directory = tmp_path / "pages"
    ctx = images_ctx(directory=directory, extension=".jpg")
    result = converter.convert(ctx, [source], "jpg", "split", {})
    assert len(result.outputs) == 3
    colours = []
    for path in result.outputs:
        with Image.open(path) as page:
            assert page.format == "JPEG"
            assert page.size == (120, 80)
            colours.append(page.convert("RGB").getpixel((60, 40)))
    assert colours[0][0] > 200 and colours[1][1] > 200 and colours[2][2] > 200


def test_split_honours_the_frame_range(converter, images_ctx, tmp_path) -> None:
    source = _multipage_tiff(tmp_path / "multi.tiff", count=4)
    ctx = images_ctx(directory=tmp_path / "pages", extension=".png")
    result = converter.convert(ctx, [source], "png", "split", {"pages": "2,4"})
    assert len(result.outputs) == 2


def test_split_of_a_single_frame_image_warns(converter, images_ctx, fixture, tmp_path) -> None:
    ctx = images_ctx(directory=tmp_path / "pages", extension=".png")
    result = converter.convert(ctx, [fixture("sample.tiff")], "png", "split", {})
    assert len(result.outputs) == 1
    assert "images.warn.single_frame" in result.warnings


def test_multipage_tiff_output_keeps_every_page(converter, images_ctx, tmp_path) -> None:
    source = _multipage_tiff(tmp_path / "multi.tiff", count=3)
    _result, out = convert_one(converter, images_ctx, source, "tiff", tmp_path=tmp_path)
    assert frame_count(out) == 3


def test_split_reports_progress_and_checks_cancel(converter, images_ctx, fixture, tmp_path) -> None:
    from offconv.core.errors import Cancelled
    from offconv.core.jobs import CancelToken

    token = CancelToken()
    token.trip("test")
    ctx = images_ctx(directory=tmp_path / "pages", extension=".png", cancel=token)
    with pytest.raises(Cancelled):
        converter.convert(ctx, [fixture("sample.gif")], "png", "split", {})


def test_progress_is_reported_for_a_plain_conversion(converter, images_ctx, fixture, tmp_path) -> None:
    convert_one(converter, images_ctx, fixture("sample.png"), "jpg", tmp_path=tmp_path)
    fractions = [f for f, _m in images_ctx.progress if f is not None]
    assert fractions and fractions[-1] == 1.0


# --------------------------------------------------------------------------- #
# ICO, TIFF and JPEG specifics
# --------------------------------------------------------------------------- #

def test_ico_stores_the_requested_size_list(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.ico"), "ico", tmp_path=tmp_path,
                               ico_sizes="16,32,48,256")
    with Image.open(out) as written:
        assert written.format == "ICO"
        assert written.info["sizes"] == {(16, 16), (32, 32), (48, 48), (256, 256)}


def test_ico_size_list_is_clamped_to_the_source(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "ico", tmp_path=tmp_path,
                               ico_sizes="16,32")
    with Image.open(out) as written:
        assert {size[0] for size in written.info["sizes"]} == {16, 32}


# Pillow writes "tiff_deflate" but reports the Adobe variant when reading it back.
TIFF_READBACK = {"none": "raw", "lzw": "tiff_lzw", "deflate": "tiff_adobe_deflate", "packbits": "packbits"}


@pytest.mark.parametrize("compression", sorted(TIFF_READBACK))
def test_tiff_compression_option(converter, images_ctx, fixture, tmp_path, compression) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "tiff",
                               tmp_path=tmp_path / compression, tiff_compression=compression)
    with Image.open(out) as written:
        assert written.format == "TIFF"
        assert written.info["compression"] == TIFF_READBACK[compression]


def test_jpeg_progressive_and_dpi(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "jpg", tmp_path=tmp_path,
                               progressive=True, dpi=150, subsampling="4:4:4")
    with Image.open(out) as written:
        assert written.info["progression"] == 1
        assert written.info["dpi"] == (150, 150)


def test_png_compress_level_changes_the_file_size(converter, images_ctx, fixture, tmp_path) -> None:
    _r1, fast = convert_one(converter, images_ctx, fixture("sample_large.jpg"), "png",
                            tmp_path=tmp_path / "fast", compress_level=0, optimize=False,
                            resize_mode="long_edge", width=600)
    _r2, small = convert_one(converter, images_ctx, fixture("sample_large.jpg"), "png",
                             tmp_path=tmp_path / "small", compress_level=9, optimize=True,
                             resize_mode="long_edge", width=600)
    assert small.stat().st_size < fast.stat().st_size


def test_lossless_webp_round_trip(converter, images_ctx, fixture, tmp_path) -> None:
    source = fixture("sample.png")
    _result, out = convert_one(converter, images_ctx, source, "webp", tmp_path=tmp_path, lossless=True)
    with Image.open(source) as raw, Image.open(out) as written:
        assert written.mode == "RGBA"
        before = list(raw.convert("RGBA").get_flattened_data())
        after = list(written.convert("RGBA").get_flattened_data())
    assert [px[3] for px in before] == [px[3] for px in after]
    # WebP may rewrite the colour of fully transparent pixels; every visible pixel must be identical.
    assert [px for px in before if px[3]] == [px for px in after if px[3]]


# --------------------------------------------------------------------------- #
# HEIC / AVIF round trips
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("fmt", ["heic", "avif"])
def test_modern_codec_round_trip(converter, images_ctx, fixture, tmp_path, fmt) -> None:
    if not P.supports(fmt):
        pytest.skip(f"Pillow cannot write {fmt} here")
    source = fixture(f"sample.{fmt}")
    _result, png = convert_one(converter, images_ctx, source, "png", tmp_path=tmp_path / "a")
    with Image.open(png) as written:
        assert written.format == "PNG"
        assert written.size == (320, 200)
    _result, back = convert_one(converter, images_ctx, png, fmt, tmp_path=tmp_path / "b", quality=90)
    with Image.open(back) as written:
        assert written.format == P.pil_format(fmt)
        assert written.size == (320, 200)


def test_heic_keeps_alpha_through_a_png_source(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.png"), "heic", tmp_path=tmp_path)
    with Image.open(out) as written:
        assert written.mode == "RGBA"
        assert written.getpixel((310, 195))[3] < 20


# --------------------------------------------------------------------------- #
# SVG -> raster (PyMuPDF)
# --------------------------------------------------------------------------- #

def test_svg_renders_at_the_default_dpi(converter, images_ctx, fixture, tmp_path) -> None:
    _result, out = convert_one(converter, images_ctx, fixture("sample.svg"), "png", tmp_path=tmp_path)
    with Image.open(out) as written:
        assert written.format == "PNG"
        # 320x200 user units at 96 dpi
        assert written.size == (427, 267)


def test_svg_width_and_scale_control_the_raster_size(converter, images_ctx, fixture, tmp_path) -> None:
    source = fixture("sample.svg")
    _result, wide = convert_one(converter, images_ctx, source, "png", tmp_path=tmp_path / "w", width=640)
    with Image.open(wide) as written:
        assert written.size == (640, 400)
    _result, scaled = convert_one(converter, images_ctx, source, "png", tmp_path=tmp_path / "s", scale=2)
    with Image.open(scaled) as written:
        assert written.size == (640, 400)
    _result, dpi = convert_one(converter, images_ctx, source, "png", tmp_path=tmp_path / "d", dpi=144)
    with Image.open(dpi) as written:
        assert written.size == (640, 400)


TRANSPARENT_SVG = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 200 100">
  <circle cx="100" cy="50" r="30" fill="#ff9900"/>
</svg>
"""


def test_svg_to_jpeg_uses_the_background_colour(converter, images_ctx, tmp_path) -> None:
    source = tmp_path / "vector.svg"
    source.write_text(TRANSPARENT_SVG, encoding="utf-8")
    _result, out = convert_one(converter, images_ctx, source, "jpg", tmp_path=tmp_path,
                               background="#0000ff", width=200)
    with Image.open(out) as written:
        assert written.format == "JPEG"
        assert written.size == (200, 100)
        red, green, blue = written.convert("RGB").getpixel((3, 3))
        assert blue > 200 and red < 40 and green < 40


def test_svg_keeps_transparency_for_a_png(converter, images_ctx, tmp_path) -> None:
    source = tmp_path / "vector.svg"
    source.write_text(TRANSPARENT_SVG, encoding="utf-8")
    _result, out = convert_one(converter, images_ctx, source, "png", tmp_path=tmp_path, width=200)
    with Image.open(out) as written:
        assert written.mode == "RGBA"
        assert written.getpixel((3, 3))[3] == 0
        assert written.getpixel((100, 50))[3] == 255


def test_svg_rejects_an_absurd_scale(converter, images_ctx, fixture, tmp_path) -> None:
    ctx = images_ctx(tmp_path / "out.png")
    with pytest.raises(errors.ConversionError):
        converter.convert(ctx, [fixture("sample.svg")], "png", None, {"scale": 100})


# --------------------------------------------------------------------------- #
# Registry integration
# --------------------------------------------------------------------------- #

def test_registry_routes_use_this_converter(fake_backends) -> None:
    from offconv.core.registry import ConverterRegistry

    registry = ConverterRegistry(fake_backends)
    registry.load()
    for src, dst in (("heic", "jpg"), ("png", "webp"), ("psd", "png"), ("svg", "png")):
        route = registry.resolve(src, dst)
        assert route is not None and route.available
        assert route.last.converter_id == "images"
    same = registry.resolve("png", "png")
    assert same is not None and same.last.capability.op == "reencode"
    split = registry.resolve("gif", "png", op="split")
    assert split is not None and split.last.capability.arity is Arity.ONE_TO_MANY


def test_frames_are_seekable_after_a_round_trip(converter, images_ctx, fixture, tmp_path) -> None:
    """The animated WebP written here must decode back to five distinct frames."""
    _result, out = convert_one(converter, images_ctx, fixture("sample.gif"), "webp", tmp_path=tmp_path)
    with Image.open(out) as written:
        frames = [frame.convert("RGB").tobytes() for frame in ImageSequence.Iterator(written)]
    assert len(frames) == 5
    assert len(set(frames)) == 5


# --------------------------------------------------------------------------- #
# End-to-end through the engine (naming, verification, atomic commit)
# --------------------------------------------------------------------------- #

def test_engine_runs_a_single_image_job(engine, fixture, tmp_path) -> None:
    """The real converter placed in the engine: planned name, verification and commit."""
    engine.registry.register(ImagesConverter)
    source = tmp_path / "kapak.png"
    source.write_bytes(fixture("sample.png").read_bytes())
    jobs = engine.run([source], "jpg", options={"images": {"quality": 70}})
    assert [job.state.value for job in jobs] == ["done"], [job.error for job in jobs]
    out = tmp_path / "kapak.jpg"
    assert out.is_file()
    with Image.open(out) as written:
        assert written.format == "JPEG"
        assert written.size == (320, 200)
    assert not engine.temp_leftovers(tmp_path)


def test_engine_runs_a_split_job(engine, fixture, tmp_path) -> None:
    engine.registry.register(ImagesConverter)
    source = tmp_path / "hareket.gif"
    source.write_bytes(fixture("sample.gif").read_bytes())
    jobs = engine.run([source], "png", op="split")
    assert [job.state.value for job in jobs] == ["done"], [job.error for job in jobs]
    produced = sorted((tmp_path / "hareket_png").glob("*.png"))
    assert len(produced) == 5
    with Image.open(produced[0]) as page:
        assert page.format == "PNG"
        assert page.size == (320, 200)
    assert not engine.temp_leftovers(tmp_path)
