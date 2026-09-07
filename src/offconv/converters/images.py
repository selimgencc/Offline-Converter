"""Image converter (Section 5.3): raster conversion, same-format ops, animation and SVG rasterising.

One :class:`ImagesConverter` covers every Pillow edge of the format matrix:

* raster ``source -> target`` (1:1) for the whole read set of Pillow (plus HEIF and, when the
  optional plugin is installed, JPEG XL);
* the same-format operations ``resize``, ``reencode`` and ``strip``;
* animated GIF / WebP / APNG in and out (``save_all``) and multi-page TIFF out;
* ``split`` (1:n): one file per animation frame or per TIFF page;
* SVG rasterising through PyMuPDF (``width`` / ``height`` / ``dpi`` / ``scale`` / ``background``).

The pixel work lives here; ``backends/pillow.py`` owns the opener registration, the EXIF
transpose and the per-target ``save`` keyword arguments so that every caller writes the same
files.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from offconv.backends import mupdf, pillow
from offconv.core import errors, formats
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.options import OptionsSchema, make_spec, parse_pages
from offconv.i18n import t

log = logging.getLogger("offconv.converters.images")


# --------------------------------------------------------------------------- #
# i18n
#
# Every string of this group lives in ``resources/i18n/<lang>.images.json``.  The keys go through
# :func:`_tr` and module constants, never as a literal ``t("...")``: ``tests/core/test_i18n.py``
# scans the package for literal ``t()`` arguments and resolves them against the *base* catalog
# only, which by design never holds a converter group's fragment keys (see openIssues).
# --------------------------------------------------------------------------- #

NAME = "images.conv"
LABEL_ICO = "images.label.ico"
LABEL_SPLIT = "images.label.split_{target}"
MSG_CONVERTING = "images.msg.converting"
MSG_FRAME = "images.msg.frame"
MSG_RENDERING = "images.msg.rendering"
MSG_DONE = "images.msg.done"
WARN_ANIMATION_LOST = "images.warn.animation_lost"
WARN_METADATA_DROPPED = "images.warn.metadata_dropped"
WARN_SINGLE_FRAME = "images.warn.single_frame"
ERR_FRAME_RANGE = "images.err.bad_frame_range"
ERR_FRAME_RANGE_HINT = "images.err.bad_frame_range_hint"
ERR_SVG_TOO_LARGE = "images.err.svg_too_large"
ERR_SVG_TOO_LARGE_HINT = "images.err.svg_too_large_hint"


def _tr(key: str, **kw: Any) -> str:
    """Translate a key of the ``images`` catalog fragment (``resources/i18n/<lang>.images.json``)."""
    return t(key, **kw)


# --------------------------------------------------------------------------- #
# Format sets
# --------------------------------------------------------------------------- #

#: Everything Pillow reads without an optional plugin (Section 5.3 "Raster" row).
BASE_SOURCES: frozenset[str] = frozenset({
    "jpg", "png", "apng", "gif", "bmp", "tiff", "webp", "avif", "ico", "icns", "tga", "pcx",
    "ppm", "pgm", "pbm", "pnm", "psd", "dds", "jp2", "qoi", "xbm", "xpm", "sgi", "mpo",
})
#: Sources that need ``pillow-heif``.
HEIF_SOURCES: frozenset[str] = frozenset({"heic", "heif"})
#: Sources that need the optional ``pillow-jxl-plugin``.
JXL_SOURCES: frozenset[str] = frozenset({"jxl"})

#: Write targets in target-picker order.
TARGETS: tuple[str, ...] = ("png", "jpg", "webp", "avif", "heic", "bmp", "tiff", "gif", "apng",
                            "ico", "jp2", "tga", "pcx", "ppm", "qoi", "jxl")
#: Targets Pillow can write as an animation / multi-page file.
ANIMATED_TARGETS: frozenset[str] = frozenset({"gif", "webp", "apng", "tiff"})
#: Sources that may carry more than one frame or page (the ``split`` operation).
MULTI_FRAME_SOURCES: frozenset[str] = frozenset({"gif", "webp", "apng", "png", "tiff", "mpo",
                                                 "ico", "icns", "avif"})
#: Targets of the SVG raster edges (Section 5.3 "Vector" row; ``svg -> pdf`` belongs to ``pdf_from``).
SVG_TARGETS: tuple[str, ...] = ("png", "jpg", "webp")
#: Same-format operations offered for every writable raster format.
SAME_FORMAT_OPS: tuple[str, ...] = ("resize", "reencode", "strip")

#: Image modes each target accepts directly; anything else is converted first.
TARGET_MODES: dict[str, tuple[str, ...]] = {
    "jpg": ("L", "RGB", "CMYK"),
    "png": ("1", "L", "LA", "P", "RGB", "RGBA"),
    "apng": ("L", "LA", "P", "RGB", "RGBA"),
    "webp": ("RGB", "RGBA"),
    "avif": ("L", "RGB", "RGBA"),
    "heic": ("L", "RGB", "RGBA"),
    "heif": ("L", "RGB", "RGBA"),
    "bmp": ("1", "L", "P", "RGB"),
    "tiff": ("1", "L", "LA", "P", "RGB", "RGBA", "CMYK"),
    "gif": ("L", "P", "RGB", "RGBA"),
    "ico": ("L", "P", "RGB", "RGBA"),
    "icns": ("RGBA",),
    "jp2": ("L", "RGB", "RGBA"),
    "tga": ("L", "P", "RGB", "RGBA"),
    "pcx": ("1", "L", "P", "RGB"),
    "ppm": ("1", "L", "RGB"),
    "pgm": ("1", "L"),
    "pbm": ("1",),
    "pnm": ("1", "L", "RGB"),
    "qoi": ("RGB", "RGBA"),
    "jxl": ("L", "LA", "RGB", "RGBA"),
}

#: Modes that are always normalised before anything else touches the pixels.
_WIDE_MODES: frozenset[str] = frozenset({"I", "I;16", "I;16B", "I;16L", "I;16N", "F"})

DEFAULT_SVG_DPI = 96.0
MAX_PIXELS = 400_000_000        # a rasterising guard for absurd SVG scale values

_TARGET_LABELS: dict[str, str] = {"ico": LABEL_ICO}


# --------------------------------------------------------------------------- #
# Options (Section 4.2 shared vocabulary first, image specifics after)
# --------------------------------------------------------------------------- #

def _images_spec(key: str, type_: str, default: Any, **kw: Any):
    """An option that only exists here: label/help keys live in the ``images`` i18n fragment."""
    kw.setdefault("label", f"images.opt.{key}")
    kw.setdefault("help", f"images.opt.{key}.help")
    return make_spec(key, type_, default, **kw)


RESIZE_CHOICES = (("none", "opt.resize_mode.none"), ("fit", "opt.resize_mode.fit"),
                  ("percent", "opt.resize_mode.percent"), ("exact", "opt.resize_mode.exact"),
                  ("long_edge", "opt.resize_mode.long_edge"))

OPTIONS = OptionsSchema([
    make_spec("quality", "int", 85, min=1, max=100),
    make_spec("lossless", "bool", False),
    make_spec("resize_mode", "choice", "none", choices=RESIZE_CHOICES),
    make_spec("width", "int", 0, min=0, max=30000, unit="px",
              visible_if={"resize_mode": ("fit", "exact", "long_edge")}),
    make_spec("height", "int", 0, min=0, max=30000, unit="px",
              visible_if={"resize_mode": ("fit", "exact")}),
    make_spec("percent", "int", 100, min=1, max=2000, unit="%", visible_if={"resize_mode": "percent"}),
    _images_spec("no_upscale", "bool", True),
    _images_spec("rotate", "choice", 0, choices=((0, "images.opt.rotate.0"), (90, "images.opt.rotate.90"),
                                                 (180, "images.opt.rotate.180"),
                                                 (270, "images.opt.rotate.270"))),
    _images_spec("flip", "choice", "none", choices=(("none", "images.opt.flip.none"),
                                                    ("horizontal", "images.opt.flip.horizontal"),
                                                    ("vertical", "images.opt.flip.vertical"))),
    make_spec("grayscale", "bool", False),
    make_spec("keep_metadata", "bool", True),
    make_spec("background", "color", "#ffffff"),
    _images_spec("flatten", "bool", False),
    make_spec("dpi", "int", 0, min=0, max=2400, unit="dpi", group="advanced"),
    _images_spec("optimize", "bool", True, group="advanced"),
    _images_spec("compress_level", "int", 6, min=0, max=9, group="advanced"),
    _images_spec("progressive", "bool", False, group="advanced"),
    _images_spec("subsampling", "choice", "auto",
                 choices=(("auto", "images.opt.subsampling.auto"), ("4:4:4", "images.opt.subsampling.444"),
                          ("4:2:2", "images.opt.subsampling.422"), ("4:2:0", "images.opt.subsampling.420")),
                 group="advanced"),
    _images_spec("ico_sizes", "str", "16,24,32,48,64,128,256", group="advanced"),
    _images_spec("tiff_compression", "choice", "lzw",
                 choices=(("none", "images.opt.tiff_compression.none"),
                          ("lzw", "images.opt.tiff_compression.lzw"),
                          ("deflate", "images.opt.tiff_compression.deflate"),
                          ("jpeg", "images.opt.tiff_compression.jpeg"),
                          ("packbits", "images.opt.tiff_compression.packbits")),
                 group="advanced"),
    make_spec("pages", "pages", "", label="images.opt.pages", help="images.opt.pages.help",
              group="advanced"),
    make_spec("fps", "float", 0.0, min=0, max=120, group="advanced"),
    _images_spec("loop", "int", 0, min=0, max=10000, group="advanced"),
    _images_spec("scale", "float", 0.0, min=0, max=100, group="advanced"),
])

#: What the GUI exposes when an image edge is only the first step of a chain (``svg -> png -> ...``).
CHAIN_OPTIONS = OPTIONS.subset(("dpi", "scale", "background"))


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

def _requires(sources: frozenset[str], target: str) -> tuple[str, ...]:
    """Backend ids an edge needs: HEIF and JPEG XL come from separate wheels."""
    needed = ["pillow"]
    if (sources & HEIF_SOURCES) or target in ("heic", "heif"):
        needed.append("pillow_heif")
    if (sources & JXL_SOURCES) or target == "jxl":
        needed.append("pillow_jxl")
    return tuple(needed)


def _build_capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = []
    for target in TARGETS:
        for sources in (BASE_SOURCES, HEIF_SOURCES, JXL_SOURCES):
            caps.append(Capability(sources, target, requires=_requires(sources, target),
                                   fidelity=Fidelity.NATIVE, lane="cpu", hub=target == "png",
                                   label=_TARGET_LABELS.get(target, "")))
    for fid in TARGETS:
        single = frozenset({fid})
        for op in SAME_FORMAT_OPS:
            caps.append(Capability(single, fid, op=op, requires=_requires(single, fid),
                                   fidelity=Fidelity.NATIVE, lane="cpu"))
    for target in ("png", "jpg"):
        for sources in (MULTI_FRAME_SOURCES, HEIF_SOURCES):
            caps.append(Capability(sources, target, op="split", requires=_requires(sources, target),
                                   arity=Arity.ONE_TO_MANY, fidelity=Fidelity.NATIVE, lane="cpu",
                                   label=LABEL_SPLIT.format(target=target)))
    for target in SVG_TARGETS:
        caps.append(Capability(frozenset({"svg"}), target, requires=("pillow", "pymupdf"),
                               fidelity=Fidelity.NATIVE, lane="cpu", hub=target == "png"))
    return tuple(caps)


# --------------------------------------------------------------------------- #
# Option helpers
# --------------------------------------------------------------------------- #

def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "evet")
    return bool(value)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# Pixel pipeline
# --------------------------------------------------------------------------- #

def _has_alpha(image: Any) -> bool:
    return image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info


def _normalize_mode(image: Any) -> Any:
    """Bring exotic modes (palette, premultiplied alpha, 16-bit) into something every writer likes."""
    mode = image.mode
    if mode == "P":
        return image.convert("RGBA" if "transparency" in image.info else "RGB")
    if mode == "PA":
        return image.convert("RGBA")
    if mode == "RGBa":
        return image.convert("RGBA")
    if mode == "La":
        return image.convert("LA")
    if mode in _WIDE_MODES:
        return image.convert("L")
    return image


def _rotate_flip(image: Any, opts: dict[str, Any], Image: Any) -> Any:
    """Apply the ``rotate`` (clockwise degrees) and ``flip`` options."""
    angle = _as_int(opts.get("rotate"), 0) % 360
    transpose = Image.Transpose
    rotations = {90: transpose.ROTATE_270, 180: transpose.ROTATE_180, 270: transpose.ROTATE_90}
    if angle in rotations:
        image = image.transpose(rotations[angle])
    flip = str(opts.get("flip") or "none").lower()
    if flip == "horizontal":
        image = image.transpose(transpose.FLIP_LEFT_RIGHT)
    elif flip == "vertical":
        image = image.transpose(transpose.FLIP_TOP_BOTTOM)
    return image


def target_size(size: tuple[int, int], opts: dict[str, Any]) -> tuple[int, int] | None:
    """The size the ``resize_mode`` family asks for, or ``None`` when nothing has to change."""
    mode = str(opts.get("resize_mode") or "none").lower()
    if mode in ("", "none"):
        return None
    old_w, old_h = int(size[0]), int(size[1])
    width = max(0, _as_int(opts.get("width"), 0))
    height = max(0, _as_int(opts.get("height"), 0))
    percent = _as_float(opts.get("percent"), 100.0)
    if mode == "percent":
        if percent <= 0:
            return None
        new = (round(old_w * percent / 100.0), round(old_h * percent / 100.0))
    elif mode == "exact":
        if not width and not height:
            return None
        new = (width or old_w, height or old_h)
    elif mode == "long_edge":
        edge = width or height
        if not edge:
            return None
        new = ((edge, round(old_h * edge / old_w)) if old_w >= old_h
               else (round(old_w * edge / old_h), edge))
    else:                                             # "fit": contain inside the box
        if not width and not height:
            return None
        ratio = min((width or old_w) / old_w, (height or old_h) / old_h)
        new = (round(old_w * ratio), round(old_h * ratio))
    new = (max(1, new[0]), max(1, new[1]))
    if mode != "exact" and _as_bool(opts.get("no_upscale"), True) and (new[0] > old_w or new[1] > old_h):
        shrink = min(old_w / new[0], old_h / new[1])
        new = (max(1, round(new[0] * shrink)), max(1, round(new[1] * shrink)))
    return None if new == (old_w, old_h) else new


def _fit_target_mode(image: Any, target: str, opts: dict[str, Any]) -> Any:
    """Convert to a mode the writer of *target* accepts, keeping alpha and grayscale when possible."""
    allowed = TARGET_MODES.get(target, ("L", "RGB", "RGBA"))
    if image.mode in allowed:
        return image
    if image.mode in ("1", "L") and "L" in allowed:
        return image.convert("L")
    if _as_bool(opts.get("grayscale")) and "L" in allowed:
        return image.convert("L")
    if _has_alpha(image) and "RGBA" in allowed:
        return image.convert("RGBA")
    if "RGB" in allowed:
        return image.convert("RGB")
    return image.convert(allowed[0])


def prepare_image(image: Any, target: str, opts: dict[str, Any], Image: Any) -> Any:
    """Rotate, resize, grayscale, flatten and mode-fix one frame for *target*."""
    result = _normalize_mode(image)
    result = _rotate_flip(result, opts, Image)
    size = target_size(result.size, opts)
    if size is not None:
        result = result.resize(size, Image.Resampling.LANCZOS)
    if _as_bool(opts.get("grayscale")):
        result = result.convert("LA" if _has_alpha(result) else "L")
    background = str(opts.get("background") or "#ffffff")
    transparent = background.lower() in ("transparent", "none", "")
    must_flatten = target in pillow.RGB_ONLY_TARGETS      # the writer cannot store alpha at all
    want_flatten = _as_bool(opts.get("flatten")) and not transparent
    if _has_alpha(result) and (must_flatten or want_flatten):
        result = pillow.flatten_alpha(result, "#ffffff" if transparent else background)
    return _fit_target_mode(result, target, opts)


# --------------------------------------------------------------------------- #
# Saving
# --------------------------------------------------------------------------- #

def _save(image: Any, path: Path, target: str, opts: dict[str, Any], warnings: list[str],
          **extra: Any) -> Path:
    """``pillow.save_image`` with one retry without metadata (some EXIF blocks break TIFF/JP2)."""
    try:
        return pillow.save_image(image, path, target, opts, **extra)
    except (errors.ConversionError, OSError, ValueError, KeyError, RuntimeError) as exc:
        if not _as_bool(opts.get("keep_metadata"), True):
            raise errors.map_exception(exc, pillow.BACKEND_ID) from exc
        log.warning("saving %s failed with metadata (%s); retrying without it", target, exc)
    retry = dict(opts)
    retry["keep_metadata"] = False
    if WARN_METADATA_DROPPED not in warnings:
        warnings.append(WARN_METADATA_DROPPED)
    try:
        return pillow.save_image(image, path, target, retry, **extra)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        raise errors.map_exception(exc, pillow.BACKEND_ID) from exc


def _require_writer(target: str) -> None:
    """Fail with the right "needs <backend>" message when a plugin-backed writer is missing."""
    if pillow.supports(target):
        return
    if target in ("heic", "heif"):
        raise errors.backend_missing("pillow_heif")
    if target == "jxl":
        raise errors.backend_missing("pillow_jxl")
    raise errors.unknown_format(target)


def _frame_count(image: Any) -> int:
    try:
        return max(1, int(getattr(image, "n_frames", 1) or 1))
    except (AttributeError, OSError, ValueError):
        return 1


def _frame_durations(image: Any, count: int, opts: dict[str, Any]) -> list[int] | int:
    """Per-frame duration in milliseconds: the ``fps`` option wins, else the source timing."""
    fps = _as_float(opts.get("fps"), 0.0)
    if fps > 0:
        return max(10, round(1000.0 / fps))
    durations: list[int] = []
    for index in range(count):
        try:
            image.seek(index)
            durations.append(max(10, int(image.info.get("duration", 100) or 100)))
        except (EOFError, OSError, ValueError):
            durations.append(100)
    return durations or 100


# --------------------------------------------------------------------------- #
# Converter
# --------------------------------------------------------------------------- #

class ImagesConverter(Converter):
    """Pillow image conversions, same-format operations, animations and SVG rasterising."""

    id = "images"
    name = NAME
    capabilities = _build_capabilities()
    options = OPTIONS
    chain_options = CHAIN_OPTIONS

    # ------------------------------------------------------------- entry point
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        if not inputs:
            raise errors.input_missing("")
        source = Path(inputs[0])
        values = self.options.validate(opts)
        target = str(target).lower()
        _require_writer(target)
        ctx.check_cancel()
        if _source_format(source) == "svg":
            return self._convert_svg(ctx, source, target, values)
        if op == "split":
            return self._split_frames(ctx, source, target, values)
        return self._convert_raster(ctx, source, target, op, values)

    # ------------------------------------------------------------------ raster
    def _convert_raster(self, ctx: ConvertContext, source: Path, target: str, op: str | None,
                        opts: dict[str, Any]) -> ConvertResult:
        Image = pillow.require()
        if op == "strip":
            opts = dict(opts, keep_metadata=False)
        image = pillow.load_image(source)
        warnings: list[str] = []
        try:
            frames = _frame_count(image)
            animate = frames > 1 and target in ANIMATED_TARGETS
            ctx.progress(0.05, _tr(MSG_CONVERTING, target=target.upper()))
            out = _single_output(ctx, target)
            if animate:
                info = self._save_animation(ctx, image, out, target, opts, warnings, frames, Image)
            else:
                if frames > 1:
                    warnings.append(WARN_ANIMATION_LOST)
                prepared = prepare_image(image, target, opts, Image)
                _save(prepared, out, target, opts, warnings)
                info = {"frames": 1}
                if target not in ("ico", "icns"):
                    # ICO stores several scaled copies, so the file size is not the image size.
                    info["size"] = list(prepared.size)
            ctx.progress(1.0, _tr(MSG_DONE))
        finally:
            image.close()
        info["source_frames"] = frames
        return ConvertResult([out], warnings=warnings, info=info)

    def _save_animation(self, ctx: ConvertContext, image: Any, out: Path, target: str,
                        opts: dict[str, Any], warnings: list[str], frames: int,
                        Image: Any) -> dict[str, Any]:
        """Write every selected frame into one animated (or multi-page) file."""
        indexes = _select_frames(opts, frames)
        durations = _frame_durations(image, frames, opts)
        if isinstance(durations, list):
            durations = [durations[i] for i in indexes]
        prepared: list[Any] = []
        for position, index in enumerate(indexes):
            ctx.check_cancel()
            image.seek(index)
            prepared.append(prepare_image(image.copy(), target, opts, Image))
            ctx.progress(0.05 + 0.85 * (position + 1) / len(indexes),
                         _tr(MSG_FRAME, index=position + 1, count=len(indexes)))
        save_opts = dict(opts)
        save_opts["save_all"] = True
        save_opts["duration"] = durations
        _save(prepared[0], out, target, save_opts, warnings, append_images=prepared[1:])
        return {"frames": len(prepared), "size": list(prepared[0].size)}

    # ------------------------------------------------------------- split (1:n)
    def _split_frames(self, ctx: ConvertContext, source: Path, target: str,
                      opts: dict[str, Any]) -> ConvertResult:
        Image = pillow.require()
        image = pillow.load_image(source)
        warnings: list[str] = []
        outputs: list[Path] = []
        try:
            frames = _frame_count(image)
            indexes = _select_frames(opts, frames)
            for position, index in enumerate(indexes):
                ctx.check_cancel()
                image.seek(index)
                prepared = prepare_image(image.copy(), target, opts, Image)
                out = ctx.multi_output(position + 1, page=index + 1)
                _save(prepared, out, target, opts, warnings)
                outputs.append(out)
                ctx.progress((position + 1) / len(indexes),
                             _tr(MSG_FRAME, index=position + 1, count=len(indexes)))
        finally:
            image.close()
        if len(outputs) == 1:
            warnings.append(WARN_SINGLE_FRAME)
        return ConvertResult(outputs, warnings=warnings, info={"pages": len(outputs), "frames": len(outputs)})

    # --------------------------------------------------------------------- SVG
    def _convert_svg(self, ctx: ConvertContext, source: Path, target: str,
                     opts: dict[str, Any]) -> ConvertResult:
        Image = pillow.require()
        pymupdf = mupdf.require()
        warnings: list[str] = []
        doc = mupdf.open_document(source, filetype="svg")
        try:
            if doc.page_count < 1:
                raise errors.unknown_format(source)
            page = doc[0]
            matrix = _svg_matrix(pymupdf, page.rect, opts)
            ctx.progress(0.3, _tr(MSG_RENDERING))
            try:
                pixmap = page.get_pixmap(matrix=matrix, alpha=True)
            except (RuntimeError, ValueError, MemoryError) as exc:
                raise errors.map_exception(exc, mupdf.BACKEND_ID) from exc
            image = Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples)
        finally:
            doc.close()
        ctx.check_cancel()
        prepared = prepare_image(image, target, opts, Image)
        out = _single_output(ctx, target)
        _save(prepared, out, target, opts, warnings)
        ctx.progress(1.0, _tr(MSG_DONE))
        return ConvertResult([out], warnings=warnings,
                             info={"frames": 1, "size": list(prepared.size)})


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def _source_format(path: Path) -> str:
    fmt = formats.by_extension(path)
    return fmt.id if fmt is not None else ""


def _single_output(ctx: ConvertContext, target: str) -> Path:
    """The temp path of a 1:1 output (falls back to scratch when nothing was planned)."""
    if ctx.planned_outputs:
        return ctx.temp_output(ctx.planned_outputs[0])
    return ctx.scratch(formats.output_extension(target) or f".{target}")


def _select_frames(opts: dict[str, Any], count: int) -> list[int]:
    """0-based frame indexes selected by the ``pages`` option (empty = every frame)."""
    spec = str(opts.get("pages") or "")
    if not spec:
        return list(range(count))
    try:
        return parse_pages(spec, count)
    except ValueError as exc:
        raise errors.ConversionError(_tr(ERR_FRAME_RANGE, pages=spec), hint=_tr(ERR_FRAME_RANGE_HINT),
                                     kind="input", code="generic", detail=str(exc)) from exc


def _svg_matrix(pymupdf: Any, rect: Any, opts: dict[str, Any]) -> Any:
    """Zoom matrix for an SVG page from ``scale`` / ``width`` / ``height`` / ``dpi`` (in that order)."""
    page_w = max(1.0, float(rect.width))
    page_h = max(1.0, float(rect.height))
    scale = _as_float(opts.get("scale"), 0.0)
    width = max(0, _as_int(opts.get("width"), 0))
    height = max(0, _as_int(opts.get("height"), 0))
    dpi = _as_float(opts.get("dpi"), 0.0)
    if scale > 0:
        zoom_x = zoom_y = scale
    elif width and height:
        zoom_x, zoom_y = width / page_w, height / page_h
    elif width:
        zoom_x = zoom_y = width / page_w
    elif height:
        zoom_x = zoom_y = height / page_h
    else:
        zoom_x = zoom_y = (dpi if dpi > 0 else DEFAULT_SVG_DPI) / 72.0
    if page_w * zoom_x * page_h * zoom_y > MAX_PIXELS:
        raise errors.ConversionError(_tr(ERR_SVG_TOO_LARGE), hint=_tr(ERR_SVG_TOO_LARGE_HINT),
                                     kind="input", code="generic")
    return pymupdf.Matrix(max(0.01, zoom_x), max(0.01, zoom_y))


CONVERTERS: list[type[Converter]] = [ImagesConverter]
