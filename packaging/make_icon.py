"""Render the application SVG into a multi-resolution ``packaging/app.ico``.

Called by ``packaging/build.ps1`` (step 4) and by ``packaging/OfflineConverter.spec``
when the icon is missing, so a bare ``pyinstaller packaging/OfflineConverter.spec``
still produces branded executables.

Rasterising happens with PyMuPDF (MuPDF renders SVG natively - no extra
dependency, and it is already a hard requirement of the application), once per
icon size rather than by downsampling a single large bitmap, so the 16 px frame
that Explorer and the taskbar use stays crisp.  Pillow writes the ``.ico``
container.

Source lookup order:

1. ``src/offconv/resources/icons/app.svg`` - the artwork shipped inside the
   package, if the GUI ever grows one (``offconv.gui.theme`` already lets an
   on-disk SVG in that folder win over its built-in glyphs);
2. ``packaging/app.svg`` - the artwork committed next to this script.

Usage::

    python packaging/make_icon.py [--svg PATH] [--out PATH] [--png-dir DIR]
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

#: Frame sizes written into the ``.ico``.  16/20/24/32 are the shell sizes,
#: 40/48/64 are the "medium icons" range, 96/128/256 cover large/extra-large
#: views and the Alt-Tab / task-view thumbnails.
ICON_SIZES: tuple[int, ...] = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)

PACKAGING_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGING_DIR.parent
PACKAGE_SVG = REPO_ROOT / "src" / "offconv" / "resources" / "icons" / "app.svg"
FALLBACK_SVG = PACKAGING_DIR / "app.svg"
DEFAULT_ICO = PACKAGING_DIR / "app.ico"


def source_svg() -> Path:
    """The SVG the icon is rendered from (package copy wins over the packaging copy)."""
    if PACKAGE_SVG.is_file():
        return PACKAGE_SVG
    return FALLBACK_SVG


def render_png(svg: Path, size: int) -> bytes:
    """Rasterise *svg* into a ``size x size`` RGBA PNG using MuPDF."""
    import pymupdf

    with pymupdf.open(svg) as doc:
        page = doc.load_page(0)
        rect = page.rect
        if not rect.width or not rect.height:
            raise ValueError(f"{svg} has an empty viewBox")
        matrix = pymupdf.Matrix(size / rect.width, size / rect.height)
        pixmap = page.get_pixmap(matrix=matrix, alpha=True)
        return bytes(pixmap.tobytes("png"))


def build_frames(svg: Path, sizes: tuple[int, ...] = ICON_SIZES) -> list[object]:
    """One RGBA :class:`PIL.Image.Image` per size, largest first (ICO frame order)."""
    from PIL import Image

    frames = []
    for size in sorted(sizes, reverse=True):
        image = Image.open(io.BytesIO(render_png(svg, size)))
        image.load()
        frames.append(image.convert("RGBA"))
    return frames


def write_ico(frames: list, out: Path) -> Path:
    """Write *frames* into a single multi-resolution ``.ico`` at *out*."""
    out.parent.mkdir(parents=True, exist_ok=True)
    largest, *rest = frames
    largest.save(
        out,
        format="ICO",
        sizes=[image.size for image in frames],
        append_images=rest,
    )
    return out


def verify(out: Path, sizes: tuple[int, ...] = ICON_SIZES) -> set[tuple[int, int]]:
    """Re-open the written ``.ico`` and return the frame sizes it actually contains."""
    from PIL import Image

    with Image.open(out) as image:
        found = set(image.ico.sizes())
    missing = {(s, s) for s in sizes} - found
    if missing:
        raise SystemExit(f"{out} is missing icon frames: {sorted(missing)}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--svg", type=Path, default=None, help="source SVG (default: auto-detected)")
    parser.add_argument("--out", type=Path, default=DEFAULT_ICO, help="output .ico path")
    parser.add_argument("--png-dir", type=Path, default=None,
                        help="also write one PNG per size into this directory (for the README)")
    args = parser.parse_args(argv)

    svg = args.svg if args.svg is not None else source_svg()
    if not svg.is_file():
        print(f"icon source not found: {svg}", file=sys.stderr)
        return 1

    frames = build_frames(svg)
    out = write_ico(frames, args.out)
    verify(out)

    if args.png_dir is not None:
        args.png_dir.mkdir(parents=True, exist_ok=True)
        for size in ICON_SIZES:
            (args.png_dir / f"app-{size}.png").write_bytes(render_png(svg, size))

    sizes = ", ".join(str(s) for s in ICON_SIZES)
    print(f"{out}  <-  {svg}  ({out.stat().st_size} bytes, sizes: {sizes})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
