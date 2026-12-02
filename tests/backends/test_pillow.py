"""Pillow backend tests: opener registration, EXIF transpose and the per-target save kwargs."""
from __future__ import annotations

from typing import ClassVar

import pytest

from offconv.backends import pillow as P
from offconv.core import errors

ROUND_TRIP_TARGETS = ["png", "jpg", "webp", "avif", "heic", "bmp", "tiff", "gif", "ico", "jp2",
                      "tga", "pcx", "ppm", "qoi"]


@pytest.fixture
def source_image(fixture):
    """``sample.png`` (RGBA) opened through the backend."""
    return P.load_image(fixture("sample.png"))


# --------------------------------------------------------------------------- #
# Registration and probing
# --------------------------------------------------------------------------- #

def test_register_openers_is_idempotent() -> None:
    first = P.register_openers(refresh=True)
    second = P.register_openers()
    assert first == second
    assert first["heif"] is True          # pillow-heif is a hard dependency
    assert isinstance(first["avif"], bool) and isinstance(first["jxl"], bool)


def test_probe_reports_features(app_settings) -> None:
    result = P.probe(app_settings)
    assert result.available and result.version.startswith("12.")
    assert result.extra["features"]["webp"] is True
    assert result.extra["openers"]["heif"] is True


def test_supports_matches_the_registered_plugins() -> None:
    assert P.supports("png") and P.supports("JPG")
    assert P.supports("heic") is P.register_openers()["heif"]
    assert P.supports("jxl") is P.register_openers()["jxl"]
    assert not P.supports("mp4")


def test_pil_format_mapping() -> None:
    assert P.pil_format("jpg") == "JPEG"
    assert P.pil_format("heic") == "HEIF"
    assert P.pil_format("jp2") == "JPEG2000"
    with pytest.raises(ValueError):
        P.pil_format("docx")


# --------------------------------------------------------------------------- #
# Opening
# --------------------------------------------------------------------------- #

def test_open_missing_file_is_reported(tmp_path) -> None:
    with pytest.raises(errors.ConversionError) as excinfo:
        P.open_image(tmp_path / "nope.png")
    assert excinfo.value.code == "input_missing"


def test_open_heic_fixture(fixture) -> None:
    image = P.load_image(fixture("sample.heic"))
    assert image.size[0] > 0 and image.size[1] > 0


def test_exif_transpose_applies_the_orientation(tmp_path, source_image) -> None:
    from PIL import Image

    rotated = source_image.convert("RGB").transpose(Image.Transpose.ROTATE_270)
    exif = rotated.getexif()
    exif[274] = 6                      # orientation: rotate 90 CW on display
    path = tmp_path / "oriented.jpg"
    rotated.save(path, "JPEG", exif=exif)

    raw = P.open_image(path)
    assert raw.size == rotated.size
    fixed = P.load_image(path)
    assert fixed.size == (rotated.size[1], rotated.size[0])


def test_exif_transpose_without_exif_returns_the_image(source_image) -> None:
    assert P.exif_transpose(source_image) is source_image


def test_flatten_alpha_uses_the_background(source_image) -> None:
    from PIL import Image

    transparent = Image.new("RGBA", (4, 4), (255, 0, 0, 0))
    flattened = P.flatten_alpha(transparent, "#00ff00")
    assert flattened.mode == "RGB"
    assert flattened.getpixel((0, 0)) == (0, 255, 0)
    assert P.flatten_alpha(source_image).mode == "RGB"


# --------------------------------------------------------------------------- #
# Save kwargs
# --------------------------------------------------------------------------- #

def test_jpeg_kwargs() -> None:
    kwargs = P.save_kwargs("jpg", {"quality": 120, "progressive": True, "dpi": 300})
    assert kwargs["quality"] == 100 and kwargs["optimize"] is True
    assert kwargs["progressive"] is True and kwargs["dpi"] == (300, 300)


def test_png_and_webp_kwargs() -> None:
    png = P.save_kwargs("png", {"compress_level": 42})
    assert png["compress_level"] == 9
    webp = P.save_kwargs("webp", {"quality": 70, "lossless": True})
    assert webp["lossless"] is True and webp["method"] == 6


def test_lossless_maps_per_format() -> None:
    assert P.save_kwargs("avif", {"lossless": True})["quality"] == 100
    assert P.save_kwargs("avif", {"lossless": True})["subsampling"] == "4:4:4"
    assert P.save_kwargs("heic", {"lossless": True})["quality"] == -1
    assert P.save_kwargs("heic", {"quality": 50})["quality"] == 50


def test_tiff_and_ico_kwargs() -> None:
    assert P.save_kwargs("tiff", {"tiff_compression": "deflate"})["compression"] == "tiff_deflate"
    assert P.save_kwargs("tiff", {"tiff_compression": "jpeg"})["quality"] == P.DEFAULT_QUALITY
    assert P.save_kwargs("ico", {"ico_sizes": "16,32,256"})["sizes"] == [(16, 16), (32, 32), (256, 256)]
    assert P.save_kwargs("ico", {})["sizes"] == [(s, s) for s in P.ICO_SIZES]


def test_ico_sizes_parsing() -> None:
    assert P.ico_sizes("48, 16, oops, 999") == [16, 48]
    assert P.ico_sizes([32, 32, 16]) == [16, 32]
    assert P.ico_sizes(None) == list(P.ICO_SIZES)


def test_jp2_quality_modes() -> None:
    lossy = P.save_kwargs("jp2", {"quality": 50})
    assert lossy["irreversible"] is True and lossy["quality_mode"] == "rates"
    assert P.save_kwargs("jp2", {"quality": 100})["irreversible"] is False


def test_metadata_kwargs_follow_keep_metadata(fixture) -> None:
    image = P.load_image(fixture("sample.jpg"))
    kept = P.save_kwargs("jpg", {"keep_metadata": True}, image)
    stripped = P.save_kwargs("jpg", {"keep_metadata": False}, image)
    assert "exif" not in stripped and "icc_profile" not in stripped
    assert set(kept) >= {"quality", "optimize"}


def test_animation_kwargs() -> None:
    kwargs = P.save_kwargs("gif", {"save_all": True, "loop": 3, "duration": 80})
    assert kwargs["save_all"] is True and kwargs["loop"] == 3 and kwargs["duration"] == 80
    assert "save_all" not in P.save_kwargs("jpg", {"save_all": True})


# --------------------------------------------------------------------------- #
# Round trips
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("target", ROUND_TRIP_TARGETS)
def test_save_round_trip(source_image, tmp_path, target) -> None:
    from PIL import Image

    image = P.flatten_alpha(source_image) if target in P.RGB_ONLY_TARGETS else source_image
    out = tmp_path / f"out.{target}"
    P.save_image(image, out, target, {"quality": 80})
    assert out.is_file() and out.stat().st_size > 0
    reopened = Image.open(out)
    reopened.load()
    assert reopened.format == P.pil_format(target)
    if target != "ico":                 # the ICO writer stores several scaled copies
        assert reopened.size == image.size


def test_save_image_reports_a_bad_target(source_image, tmp_path) -> None:
    with pytest.raises(errors.ConversionError):
        P.save_image(source_image, tmp_path / "x.xbm", "xbm")


def test_a_jpeg_exif_block_is_written_into_a_tiff(fixture, tmp_path) -> None:
    """``save_kwargs`` passes the EXIF block through ``tiff_exif``, so libtiff accepts it."""
    from PIL import Image

    image = P.load_image(fixture("sample.jpg"))
    assert image.info.get("exif"), "the fixture must carry an EXIF block"
    kept = P.save_kwargs("tiff", {"keep_metadata": True}, image)
    block = Image.Exif()
    block.load(kept["exif"])
    assert not any(tag in block for tag in P.EXIF_IFD_POINTER_TAGS)
    assert "exif" not in P.save_kwargs("tiff", {"keep_metadata": False}, image)

    out = P.save_image(image, tmp_path / "meta.tiff", "tiff", {"keep_metadata": True})
    with Image.open(out) as written:
        assert written.getexif().get(0x010F) == "offconv"
    bare = P.save_image(image, tmp_path / "bare.tiff", "tiff", {"keep_metadata": False})
    with Image.open(bare) as written:
        assert 0x010F not in written.getexif()


def test_a_raw_jpeg_exif_block_never_escapes_the_tiff_writer(fixture, tmp_path) -> None:
    """Handed the unfiltered block, libtiff refuses the ExifIFD pointer and Pillow raises ``RuntimeError``.

    The failure must reach the caller as a mapped :class:`ConversionError` (the images converter
    retries without metadata on one), never as a raw traceback.
    """
    image = P.load_image(fixture("sample.jpg"))
    with pytest.raises(errors.ConversionError) as caught:
        P.save_image(image, tmp_path / "meta.tiff", "tiff", {"keep_metadata": True}, exif=image.info["exif"])
    err = caught.value
    assert err.kind in errors.KINDS and err.code in errors.CODES
    assert err.message and "RuntimeError" in err.detail


def test_tiff_exif_drops_the_sub_ifd_pointers(fixture, tmp_path) -> None:
    """``tiff_exif`` keeps the flat tags and removes what libtiff cannot write."""
    from PIL import Image

    image = P.load_image(fixture("sample.jpg"))
    raw = image.info["exif"]
    before = Image.Exif()
    before.load(raw)
    assert any(tag in before for tag in P.EXIF_IFD_POINTER_TAGS), "fixture without a sub-IFD pointer"
    cleaned = Image.Exif()
    cleaned.load(P.tiff_exif(raw))
    assert not any(tag in cleaned for tag in P.EXIF_IFD_POINTER_TAGS)
    assert cleaned[0x010F] == before[0x010F]        # Make survives
    out = tmp_path / "clean.tiff"
    image.save(str(out), "TIFF", compression="tiff_lzw", exif=P.tiff_exif(raw))
    with Image.open(out) as written:
        assert written.getexif()[0x010F] == "offconv"
    assert P.tiff_exif(b"") == b""
    assert P.tiff_exif(b"not an exif block") == b"not an exif block"


def test_save_image_maps_every_writer_failure(source_image, tmp_path) -> None:
    """Anything the writer raises - RuntimeError included - becomes a ConversionError."""
    class Angry:
        info: ClassVar[dict] = {}

        def save(self, *args, **kwargs):
            raise RuntimeError("Error setting from dictionary")

    with pytest.raises(errors.ConversionError) as caught:
        P.save_image(Angry(), tmp_path / "x.tiff", "tiff")
    assert "RuntimeError" in caught.value.detail


def test_alpha_is_kept_only_where_the_format_allows_it(source_image, tmp_path) -> None:
    from PIL import Image

    png = tmp_path / "keep.png"
    P.save_image(source_image, png, "png")
    assert Image.open(png).mode in ("RGBA", "LA", "P")
    jpg = tmp_path / "flat.jpg"
    P.save_image(P.flatten_alpha(source_image, "#ffffff"), jpg, "jpg")
    assert Image.open(jpg).mode == "RGB"
