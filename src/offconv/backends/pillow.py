"""Pillow backend: opener registration, EXIF transpose and per-target save kwargs (Section 5.3).

The converters own the pixel work (resize, mode fixes, animation); this module owns the
boring parts that must be identical everywhere: which plugins are registered, how EXIF
orientation is applied and which keyword arguments each target format wants.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import paths
from offconv.core import errors

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends.pillow")

BACKEND_ID = "pillow"

#: format id -> Pillow format name (Section 5.3).
PIL_FORMATS: dict[str, str] = {
    "png": "PNG", "apng": "PNG", "jpg": "JPEG", "gif": "GIF", "bmp": "BMP", "tiff": "TIFF",
    "webp": "WEBP", "avif": "AVIF", "heic": "HEIF", "heif": "HEIF", "ico": "ICO", "icns": "ICNS",
    "tga": "TGA", "pcx": "PCX", "ppm": "PPM", "pgm": "PPM", "pbm": "PPM", "pnm": "PPM",
    "psd": "PSD", "dds": "DDS", "jp2": "JPEG2000", "qoi": "QOI", "xbm": "XBM", "xpm": "XPM",
    "sgi": "SGI", "mpo": "MPO", "jxl": "JXL",
}

#: Targets that keep an alpha channel; everything else is flattened onto ``background``.
ALPHA_TARGETS: frozenset[str] = frozenset({"png", "apng", "webp", "avif", "heic", "heif", "tiff",
                                           "gif", "ico", "icns", "qoi", "tga", "jxl", "sgi"})
#: Targets that only accept 8-bit palette / RGB data.
RGB_ONLY_TARGETS: frozenset[str] = frozenset({"jpg", "bmp", "pcx", "ppm", "pgm", "pbm", "pnm", "jp2"})
#: Targets Pillow can write as a multi-frame animation.
ANIMATED_TARGETS: frozenset[str] = frozenset({"gif", "webp", "apng", "png", "tiff"})

DEFAULT_QUALITY = 85
DEFAULT_PNG_COMPRESS_LEVEL = 6
ICO_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)
TIFF_COMPRESSION: dict[str, str] = {
    "none": "raw", "raw": "raw", "lzw": "tiff_lzw", "deflate": "tiff_deflate",
    "zip": "tiff_deflate", "jpeg": "jpeg", "packbits": "packbits",
}

_lock = threading.RLock()
_openers: dict[str, bool] = {}


# --------------------------------------------------------------------------- #
# Import guard and plugin registration
# --------------------------------------------------------------------------- #

def available() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


def require() -> Any:
    """The ``PIL.Image`` module (openers registered), or a "needs Pillow" error."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise errors.backend_missing(BACKEND_ID) from exc
    register_openers()
    return Image


def register_openers(*, refresh: bool = False) -> dict[str, bool]:
    """Register pillow-heif (HEIC/HEIF) and, when installed, the JPEG XL plugin.

    Returns ``{"heif": bool, "avif": bool, "jxl": bool}``; the call is idempotent and cheap
    after the first time.
    """
    global _openers
    with _lock:
        if _openers and not refresh:
            return dict(_openers)
        state: dict[str, bool] = {"heif": False, "avif": False, "jxl": False}
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
            state["heif"] = True
        except ImportError:
            pass
        except Exception as exc:      # a broken wheel must not stop the app
            log.warning("pillow-heif could not be registered: %s", exc)
        try:
            from PIL import features

            state["avif"] = bool(features.check("avif"))
        except Exception as exc:
            log.debug("cannot query Pillow features: %s", exc)
        try:
            import pillow_jxl  # noqa: F401  (registers itself on import)

            state["jxl"] = True
        except ImportError:
            pass
        except Exception as exc:
            log.debug("pillow-jxl could not be registered: %s", exc)
        _openers = state
        return dict(state)


def probe(settings: AppSettings | None = None) -> Any:
    """Probe with the registered openers and the built-in codec features in ``extra``."""
    from offconv.core.backends import ProbeResult

    if not available():
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}")
    import PIL
    from PIL import features

    state = register_openers()
    codecs = {name: bool(features.check(name)) for name in ("webp", "avif", "jpg_2000", "libtiff")}
    return ProbeResult(True, version=str(PIL.__version__), path=str(Path(PIL.__file__).parent),
                       extra={"features": codecs, "openers": state})


def supports(format_id: str) -> bool:
    """True when Pillow (with the registered plugins) can write *format_id*."""
    fid = str(format_id or "").lower()
    if fid not in PIL_FORMATS:
        return False
    state = register_openers()
    if fid in ("heic", "heif"):
        return state["heif"]
    if fid == "jxl":
        return state["jxl"]
    if fid == "avif":
        return state["avif"]
    return True


def pil_format(format_id: str) -> str:
    """Pillow format name of *format_id* (``"jpg"`` -> ``"JPEG"``)."""
    try:
        return PIL_FORMATS[str(format_id).lower()]
    except KeyError as exc:
        raise ValueError(f"no Pillow writer for {format_id!r}") from exc


# --------------------------------------------------------------------------- #
# Opening
# --------------------------------------------------------------------------- #

def open_image(path: Path | str) -> Any:
    """``Image.open`` on a long-path-safe string, mapped to a user-facing error on failure."""
    Image = require()
    try:
        return Image.open(paths.fs_path(path))
    except FileNotFoundError as exc:
        raise errors.input_missing(path) from exc
    except OSError as exc:
        raise errors.map_exception(exc, BACKEND_ID) from exc


EXIF_ORIENTATION_TAG = 0x0112


def exif_transpose(image: Any, *, in_place: bool = False) -> Any:
    """Apply the EXIF orientation tag (returns *image* itself when there is nothing to do)."""
    from PIL import ImageOps

    try:
        orientation = image.getexif().get(EXIF_ORIENTATION_TAG, 1)
    except Exception as exc:            # a broken EXIF block is not fatal
        log.debug("cannot read the EXIF orientation: %s", exc)
        return image
    if orientation in (None, 1):        # nothing to rotate: keep the original object
        return image
    try:
        result = ImageOps.exif_transpose(image, in_place=in_place)
    except (OSError, ValueError, KeyError) as exc:      # a broken EXIF block is not fatal
        log.debug("exif_transpose failed: %s", exc)
        return image
    return image if result is None else result


def load_image(path: Path | str, *, transpose: bool = True) -> Any:
    """Open *path* and apply the EXIF orientation (the default for every conversion)."""
    image = open_image(path)
    return exif_transpose(image) if transpose else image


def flatten_alpha(image: Any, background: str = "#ffffff") -> Any:
    """Composite an image with transparency onto *background* (for JPEG/BMP/PPM targets)."""
    Image = require()
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, _color(background))
        canvas.paste(rgba, mask=rgba.split()[-1])
        return canvas
    if image.mode not in ("RGB", "L"):
        return image.convert("RGB")
    return image


def _color(value: str) -> str:
    text = str(value or "#ffffff").strip()
    if text and not text.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in text) \
            and len(text) in (3, 6, 8):
        return "#" + text
    return text or "#ffffff"


# --------------------------------------------------------------------------- #
# Save kwargs
# --------------------------------------------------------------------------- #

def _int_opt(opts: dict[str, Any], key: str, default: int | None = None) -> int | None:
    value = opts.get(key, default)
    if value in (None, "", "keep"):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bool_opt(opts: dict[str, Any], key: str, default: bool = False) -> bool:
    value = opts.get(key, default)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "evet")
    return bool(value)


#: EXIF tags whose value is an offset into another IFD.  Pillow hands the EXIF block of a JPEG to
#: libtiff as a flat dictionary, and libtiff refuses these pointers ("Bad LONG8 or IFD8 value ...
#: for EXIFIFDOffset") and then fails the whole save with ``RuntimeError: Error setting from
#: dictionary``.  :func:`tiff_exif` drops them.
EXIF_IFD_POINTER_TAGS: tuple[int, ...] = (0x014A, 0x8769, 0x8825, 0xA005)


def tiff_exif(exif: bytes) -> bytes:
    """An EXIF block the TIFF writer accepts: the sub-IFD pointers of *exif* are dropped.

    A JPEG EXIF block carries an ``ExifIFD`` pointer (and often GPS / Interop pointers) whose
    offsets mean nothing once the block is written into a new TIFF; libtiff rejects them and
    Pillow turns that into ``RuntimeError("Error setting from dictionary")``.  Everything else
    (Make, Model, Software, DateTime, Orientation, ...) survives.  :func:`save_kwargs` applies it
    to every TIFF save that keeps metadata.
    """
    from PIL import Image

    if not exif:
        return exif
    try:
        block = Image.Exif()
        block.load(exif)
        if not any(tag in block for tag in EXIF_IFD_POINTER_TAGS):
            return exif
        for tag in EXIF_IFD_POINTER_TAGS:
            block.pop(tag, None)
        return block.tobytes()
    except Exception as exc:            # a broken EXIF block is never worth failing a save for
        log.debug("cannot rewrite the EXIF block for TIFF: %s", exc)
        return exif


def metadata_kwargs(image: Any, opts: dict[str, Any]) -> dict[str, Any]:
    """``exif`` / ``icc_profile`` when ``keep_metadata`` is on and the source carries them."""
    if image is None or not _bool_opt(opts, "keep_metadata", True):
        return {}
    kwargs: dict[str, Any] = {}
    exif = image.info.get("exif")
    if exif:
        kwargs["exif"] = exif
    icc = image.info.get("icc_profile")
    if icc:
        kwargs["icc_profile"] = icc
    return kwargs


def save_kwargs(target: str, opts: dict[str, Any] | None = None, image: Any = None) -> dict[str, Any]:
    """Keyword arguments for ``Image.save`` of *target* (Section 5.3 option vocabulary).

    Understood option keys: ``quality``, ``lossless``, ``keep_metadata``, ``dpi``, ``optimize``,
    ``compress_level``, ``progressive``, ``subsampling``, ``tiff_compression``, ``ico_sizes``,
    ``loop``, ``duration``.  Unknown keys are ignored so a converter can pass its whole option
    dict straight in.
    """
    fid = str(target or "").lower()
    values = dict(opts or {})
    quality = _int_opt(values, "quality", DEFAULT_QUALITY) or DEFAULT_QUALITY
    lossless = _bool_opt(values, "lossless", False)
    kwargs: dict[str, Any] = {}
    dpi = _int_opt(values, "dpi")

    if fid == "jpg":
        kwargs.update(quality=max(1, min(100, quality)), optimize=_bool_opt(values, "optimize", True))
        if _bool_opt(values, "progressive", False):
            kwargs["progressive"] = True
        subsampling = values.get("subsampling")
        if subsampling not in (None, "", "auto"):
            kwargs["subsampling"] = subsampling
        if dpi:
            kwargs["dpi"] = (dpi, dpi)
    elif fid in ("png", "apng"):
        kwargs.update(compress_level=max(0, min(9, _int_opt(values, "compress_level",
                                                            DEFAULT_PNG_COMPRESS_LEVEL) or 0)),
                      optimize=_bool_opt(values, "optimize", False))
        if dpi:
            kwargs["dpi"] = (dpi, dpi)
    elif fid == "webp":
        kwargs.update(quality=max(1, min(100, quality)), method=6)
        if lossless:
            kwargs["lossless"] = True
    elif fid == "avif":
        # Pillow's AVIF writer has no `lossless` flag: quality 100 with full chroma is lossless.
        kwargs["quality"] = 100 if lossless else max(1, min(100, quality))
        if lossless:
            kwargs["subsampling"] = "4:4:4"
    elif fid in ("heic", "heif"):
        # pillow-heif: quality=-1 means lossless.
        kwargs["quality"] = -1 if lossless else max(1, min(100, quality))
    elif fid == "tiff":
        compression = str(values.get("tiff_compression") or values.get("compression") or "lzw").lower()
        kwargs["compression"] = TIFF_COMPRESSION.get(compression, "tiff_lzw")
        if kwargs["compression"] == "jpeg":
            kwargs["quality"] = max(1, min(100, quality))
        if dpi:
            kwargs["dpi"] = (dpi, dpi)
    elif fid == "gif":
        kwargs["optimize"] = _bool_opt(values, "optimize", True)
    elif fid == "ico":
        kwargs["sizes"] = [(s, s) for s in ico_sizes(values.get("ico_sizes") or values.get("sizes"))]
    elif fid == "jp2":
        if quality >= 100 or lossless:
            kwargs["irreversible"] = False
        else:
            kwargs.update(irreversible=True, quality_mode="rates",
                          quality_layers=[max(1.0, 100.0 / max(1, quality))])
    elif fid == "jxl":
        kwargs["quality"] = max(1, min(100, quality))
        if lossless:
            kwargs["lossless"] = True
    elif fid == "bmp" and dpi:
        kwargs["dpi"] = (dpi, dpi)

    if fid in ANIMATED_TARGETS and values.get("save_all"):
        kwargs["save_all"] = True
        loop = _int_opt(values, "loop", 0)
        if loop is not None:
            kwargs["loop"] = loop
        duration = values.get("duration")
        if duration:
            kwargs["duration"] = duration
    if fid in ("jpg", "png", "webp", "tiff", "avif", "heic", "heif"):
        kwargs.update(metadata_kwargs(image, values))
        if fid == "tiff" and kwargs.get("exif"):
            kwargs["exif"] = tiff_exif(kwargs["exif"])
    return kwargs


def ico_sizes(value: Any = None) -> list[int]:
    """Normalize an ICO size list option (``"16,32,48"`` / ``[16, 32]``) to sorted ints."""
    if not value:
        return list(ICO_SIZES)
    text = value.replace("x", ",").split(",") if isinstance(value, str) else list(value)
    parts = [p for p in text if str(p).strip()]
    sizes: list[int] = []
    for part in parts:
        try:
            size = int(str(part).strip())
        except (TypeError, ValueError):
            continue
        if 1 <= size <= 256 and size not in sizes:
            sizes.append(size)
    return sorted(sizes) or list(ICO_SIZES)


def save_image(image: Any, path: Path | str, target: str, opts: dict[str, Any] | None = None,
               **extra: Any) -> Path:
    """``image.save(path, format, **save_kwargs(...))`` with mapped errors; returns *path*."""
    values = dict(opts or {})
    kwargs = save_kwargs(target, values, image)
    kwargs.update(extra)
    out = Path(path)
    try:
        image.save(paths.fs_path(out), pil_format(target), **kwargs)
    except errors.Cancelled:
        raise
    except Exception as exc:
        # Pillow's writers are not limited to OSError/ValueError/KeyError: the TIFF writer raises
        # RuntimeError("Error setting from dictionary") when libtiff refuses a tag, and plugins
        # raise struct.error / TypeError on odd input.  Every one of them must reach the user as a
        # mapped ConversionError instead of a traceback.
        raise errors.map_exception(exc, BACKEND_ID) from exc
    return out
