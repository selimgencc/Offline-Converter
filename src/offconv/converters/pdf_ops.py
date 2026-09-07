"""Same-format PDF operations (DESIGN 5.2): merge, split, pages, rotate, compress, protect,
unlock, metadata and flatten - all of them pure PyMuPDF, so they are always available.

This module also holds the small helpers the other three ``pdf_*`` converter modules share
(document opening with a password, page-range parsing, saving and the group's translations).
"""
from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

from offconv import paths
from offconv.backends import mupdf
from offconv.core import errors
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.errors import ConversionError
from offconv.core.naming import OutputPlan, PlanContext
from offconv.core.options import OptionsSchema, make_spec
from offconv.i18n import t

log = logging.getLogger("offconv.converters.pdf")

#: Every capability of this group needs PyMuPDF and nothing else.
REQUIRES: tuple[str, ...] = ("pymupdf",)
PDF_SOURCES: frozenset[str] = frozenset({"pdf"})

#: ``compress`` levels -> (image dpi, JPEG quality); ``lossless`` only re-writes the structure.
COMPRESS_LEVELS: dict[str, tuple[int, int]] = {
    "email": (96, 60),
    "screen": (120, 70),
    "ebook": (150, 75),
    "print": (300, 85),
}

#: ``permissions`` option values -> the PyMuPDF permission flags they stand for.
PERMISSION_FLAGS: dict[str, tuple[str, ...]] = {
    "print": ("PDF_PERM_PRINT", "PDF_PERM_PRINT_HQ"),
    "copy": ("PDF_PERM_COPY",),
    "modify": ("PDF_PERM_MODIFY", "PDF_PERM_ASSEMBLE"),
    "annotate": ("PDF_PERM_ANNOTATE", "PDF_PERM_FORM"),
}

#: File-name template of a ``split`` part; used unless the user changed the naming policy.
SPLIT_FILE_TEMPLATE = "{stem}_p{first}-{last}"
DEFAULT_MULTI_FILE_TEMPLATE = "{stem}_{index:03d}"


# --------------------------------------------------------------------------- #
# Shared helpers for the whole pdf converter group
# --------------------------------------------------------------------------- #

def msg(key: str, **kw: Any) -> str:
    """Translate a key of this group's catalog fragment (``resources/i18n/<lang>.pdf.json``).

    The fragments are merged into the catalog by :func:`offconv.i18n.catalog`, so the lookup is
    an ordinary :func:`~offconv.i18n.t` call; going through one named helper keeps every
    ``pdf.*`` string of the group in one grep-able place.
    """
    return t(key, **kw)


def open_pdf(path: Path | str, opts: dict[str, Any] | None = None, *, key: str = "password") -> Any:
    """Open *path* (authenticating with ``opts[key]``) and guarantee it has at least one page."""
    password = str((opts or {}).get(key) or "")
    doc = mupdf.open_document(path, password=password)
    if doc.page_count < 1:
        doc.close()
        raise ConversionError(msg("pdf.err.empty_document"), kind="input", code="generic", detail=str(path))
    return doc


def page_indexes(doc: Any, spec: str) -> list[int]:
    """``opts["pages"]`` -> validated 0-based page indexes of *doc* (empty spec = every page)."""
    try:
        return mupdf.parse_pages(str(spec or ""), int(doc.page_count))
    except ValueError as exc:
        raise ConversionError(msg("pdf.err.bad_pages", pages=spec, count=doc.page_count),
                              hint=t("opt.pages.help"), kind="input", code="generic",
                              detail=str(exc)) from exc


def save_pdf(doc: Any, out: Path, **kwargs: Any) -> Path:
    """``doc.save`` with the project's defaults and mapped errors; returns *out*."""
    options: dict[str, Any] = {"garbage": 3, "deflate": True}
    options.update(kwargs)
    try:
        doc.save(paths.fs_path(out), **options)
    except Exception as exc:
        raise errors.map_exception(exc, mupdf.BACKEND_ID) from exc
    return out


def is_encrypted(doc: Any) -> bool:
    """True when the (already authenticated) document carries an encryption dictionary."""
    metadata = doc.metadata or {}
    return bool(metadata.get("encryption"))


def encrypted_input_warnings(inputs: list[Path], opts: dict[str, Any]) -> list[str]:
    """``preflight`` helper: warn once when an input needs a password that was not given."""
    if str(opts.get("password") or ""):
        return []
    for path in inputs:
        try:
            doc = mupdf.require().open(paths.fs_path(path))
        except Exception as exc:                       # a bad input is reported by convert(), not here
            log.debug("preflight cannot open %s: %s", path, exc)
            continue
        try:
            if doc.needs_pass:
                return ["pdf.warn.encrypted_input"]
        finally:
            doc.close()
    return []


def contiguous_runs(indexes: list[int]) -> list[tuple[int, int]]:
    """``[0, 1, 2, 5]`` -> ``[(0, 2), (5, 5)]`` (what ``insert_pdf`` can copy in one call)."""
    runs: list[tuple[int, int]] = []
    for index in indexes:
        if runs and index == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], index)
        else:
            runs.append((index, index))
    return runs


def copy_pages(source: Any, indexes: list[int]) -> Any:
    """A new PDF holding the pages of *source* named by *indexes*, in that order."""
    pymupdf = mupdf.require()
    part = pymupdf.open()
    for first, last in contiguous_runs(indexes):
        part.insert_pdf(source, from_page=first, to_page=last)
    return part


# --------------------------------------------------------------------------- #
# Options
# --------------------------------------------------------------------------- #

def _label(key: str) -> dict[str, str]:
    return {"label": f"pdf.opt.{key}", "help": f"pdf.opt.{key}.help"}


OPTIONS = OptionsSchema([
    # merge -----------------------------------------------------------------
    make_spec("bookmarks", "bool", True, **_label("bookmarks")),
    # split -----------------------------------------------------------------
    make_spec("split_mode", "choice", "pages", **_label("split_mode"),
              choices=(("pages", "pdf.opt.split_mode.pages"), ("every", "pdf.opt.split_mode.every"),
                       ("ranges", "pdf.opt.split_mode.ranges"),
                       ("bookmarks", "pdf.opt.split_mode.bookmarks"))),
    make_spec("every", "int", 2, min=1, max=1000, **_label("every"), visible_if={"split_mode": "every"}),
    # pages -----------------------------------------------------------------
    make_spec("page_mode", "choice", "extract", **_label("page_mode"),
              choices=(("extract", "pdf.opt.page_mode.extract"), ("delete", "pdf.opt.page_mode.delete"),
                       ("reorder", "pdf.opt.page_mode.reorder"),
                       ("reverse", "pdf.opt.page_mode.reverse"))),
    make_spec("pages", "pages", ""),
    # rotate ----------------------------------------------------------------
    make_spec("angle", "choice", 90, **_label("angle"),
              choices=((90, "pdf.opt.angle.90"), (180, "pdf.opt.angle.180"), (270, "pdf.opt.angle.270"))),
    make_spec("rotate_only", "choice", "all", **_label("rotate_only"),
              choices=(("all", "pdf.opt.rotate_only.all"), ("landscape", "pdf.opt.rotate_only.landscape"),
                       ("portrait", "pdf.opt.rotate_only.portrait"))),
    # compress --------------------------------------------------------------
    make_spec("level", "choice", "ebook",
              choices=(("email", "opt.level.email"), ("screen", "opt.level.screen"),
                       ("ebook", "opt.level.ebook"), ("print", "opt.level.print"),
                       ("lossless", "opt.level.lossless"))),
    make_spec("grayscale", "bool", False),
    make_spec("keep_metadata", "bool", True),
    # protect / unlock ------------------------------------------------------
    make_spec("user_password", "str", "", **_label("user_password")),
    make_spec("owner_password", "str", "", **_label("owner_password")),
    make_spec("permissions", "multichoice", ["print", "copy"], **_label("permissions"),
              choices=(("print", "pdf.opt.permissions.print"), ("copy", "pdf.opt.permissions.copy"),
                       ("modify", "pdf.opt.permissions.modify"),
                       ("annotate", "pdf.opt.permissions.annotate"))),
    # metadata --------------------------------------------------------------
    make_spec("title", "str", "", **_label("title")),
    make_spec("author", "str", "", **_label("author")),
    make_spec("subject", "str", "", **_label("subject")),
    make_spec("keywords", "str", "", **_label("keywords")),
    make_spec("strip_metadata", "bool", False, **_label("strip_metadata")),
    # flatten ---------------------------------------------------------------
    make_spec("flatten_mode", "choice", "bake", **_label("flatten_mode"),
              choices=(("bake", "pdf.opt.flatten_mode.bake"), ("render", "pdf.opt.flatten_mode.render"))),
    make_spec("dpi", "int", 150, min=72, max=600, unit="dpi", group="advanced",
              visible_if={"flatten_mode": "render"}),
    # every operation -------------------------------------------------------
    make_spec("password", "str", "", group="advanced"),
])


def _capability(op: str, label: str, arity: Arity = Arity.ONE_TO_ONE) -> Capability:
    return Capability(PDF_SOURCES, "pdf", op=op, requires=REQUIRES, arity=arity, fidelity=Fidelity.NATIVE,
                      lane="cpu", timeout_s=600, label=label)


# --------------------------------------------------------------------------- #
# Converter
# --------------------------------------------------------------------------- #

class PdfOpsConverter(Converter):
    """PDF -> PDF operations; ``op`` picks the action (DESIGN 5.2)."""

    id = "pdf_ops"
    name = "pdf.conv.ops"
    capabilities = (
        _capability("merge", "pdf.label.merge", Arity.MANY_TO_ONE),
        _capability("split", "pdf.label.split", Arity.ONE_TO_MANY),
        _capability("pages", "pdf.label.pages"),
        _capability("rotate", "pdf.label.rotate"),
        _capability("compress", "pdf.label.compress"),
        _capability("protect", "pdf.label.protect"),
        _capability("unlock", "pdf.label.unlock"),
        _capability("metadata", "pdf.label.metadata"),
        _capability("flatten", "pdf.label.flatten"),
    )
    options = OPTIONS

    # ------------------------------------------------------------- contract
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        handlers = {
            "merge": self._merge, "split": self._split, "pages": self._pages, "rotate": self._rotate,
            "compress": self._compress, "protect": self._protect, "unlock": self._unlock,
            "metadata": self._metadata, "flatten": self._flatten,
        }
        handler = handlers.get(op or "")
        if handler is None:
            raise ConversionError(msg("pdf.err.unknown_op", op=op or "-"), kind="input", code="no_route")
        if not inputs:
            raise errors.input_missing()
        ctx.progress(0.0)
        return handler(ctx, inputs, opts)

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        return encrypted_input_warnings(list(inputs), opts)

    def output_plan(self, ctx_plan: PlanContext) -> OutputPlan:
        """``split`` parts are named ``{stem}_p{first}-{last}`` unless the policy was customised."""
        plan = ctx_plan.default_plan()
        if (ctx_plan.op == "split" and plan.arity is Arity.ONE_TO_MANY
                and plan.file_template == DEFAULT_MULTI_FILE_TEMPLATE):
            return replace(plan, file_template=SPLIT_FILE_TEMPLATE)
        return plan

    # ---------------------------------------------------------------- merge
    def _merge(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        pymupdf = mupdf.require()
        out = ctx.temp_output(ctx.planned_outputs[0])
        bookmarks = bool(opts.get("bookmarks", True))
        merged = pymupdf.open()
        toc: list[list[Any]] = []
        total = len(inputs)
        try:
            for index, source in enumerate(inputs):
                ctx.check_cancel()
                ctx.progress(index / (total + 1), msg("pdf.msg.file", index=index + 1, total=total))
                start = merged.page_count
                self._append(merged, Path(source), opts)
                if bookmarks and merged.page_count > start:
                    toc.append([1, Path(source).stem, start + 1])
            if merged.page_count < 1:
                raise ConversionError(msg("pdf.err.empty_document"), kind="input", code="generic")
            if toc:
                merged.set_toc(toc)
            ctx.progress(total / (total + 1), msg("pdf.msg.saving"))
            save_pdf(merged, out, garbage=4, clean=True)
            pages = int(merged.page_count)
        finally:
            merged.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages, "sources": total})

    @staticmethod
    def _append(merged: Any, source: Path, opts: dict[str, Any]) -> None:
        """Append *source* (a PDF, an image or anything else PyMuPDF opens) to *merged*."""
        pymupdf = mupdf.require()
        try:
            doc = open_pdf(source, opts)
        except ConversionError as exc:
            if exc.code == "pdf_encrypted":
                raise
            raise ConversionError(msg("pdf.err.unsupported_input", name=source.name), kind="input",
                                  code="unknown_format", detail=exc.detail or exc.message) from exc
        try:
            if doc.is_pdf:
                merged.insert_pdf(doc)
                return
            data = doc.convert_to_pdf()
        finally:
            doc.close()
        converted = pymupdf.open("pdf", data)
        try:
            merged.insert_pdf(converted)
        finally:
            converted.close()

    # ---------------------------------------------------------------- split
    def _split(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        doc = open_pdf(inputs[0], opts)
        outputs: list[Path] = []
        warnings: list[str] = []
        try:
            chunks, warnings = self._chunks(doc, opts)
            for index, indexes in enumerate(chunks):
                ctx.check_cancel()
                part = copy_pages(doc, indexes)
                try:
                    out = ctx.multi_output(index + 1, page=indexes[0] + 1, first=indexes[0] + 1,
                                           last=indexes[-1] + 1)
                    save_pdf(part, out)
                finally:
                    part.close()
                outputs.append(out)
                ctx.progress((index + 1) / len(chunks),
                             msg("pdf.msg.page", page=indexes[-1] + 1, total=doc.page_count))
            pages = int(doc.page_count)
        finally:
            doc.close()
        return ConvertResult(outputs, warnings=warnings, info={"count": len(outputs), "source_pages": pages})

    @staticmethod
    def _chunks(doc: Any, opts: dict[str, Any]) -> tuple[list[list[int]], list[str]]:
        """The page groups one ``split`` produces, plus the warnings collected on the way."""
        mode = str(opts.get("split_mode") or "pages")
        spec = str(opts.get("pages") or "")
        warnings: list[str] = []
        if mode == "bookmarks":
            starts = [max(0, int(entry[2]) - 1) for entry in (doc.get_toc() or []) if int(entry[0]) == 1]
            starts = sorted({s for s in starts if s < doc.page_count})
            if not starts:
                warnings.append("pdf.warn.no_bookmarks")
                return [list(range(doc.page_count))], warnings
            if starts[0] > 0:
                starts.insert(0, 0)
            bounds = [*starts, doc.page_count]
            return [list(range(bounds[i], bounds[i + 1])) for i in range(len(starts))], warnings
        if mode == "ranges" and spec:
            chunks: list[list[int]] = []
            for part in spec.split(","):
                if part.strip():
                    chunks.append(page_indexes(doc, part))
            if chunks:
                return chunks, warnings
        selected = page_indexes(doc, spec)
        if mode == "every":
            size = max(1, int(opts.get("every") or 1))
            return [selected[i:i + size] for i in range(0, len(selected), size)], warnings
        return [[index] for index in selected], warnings

    # ---------------------------------------------------------------- pages
    def _pages(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        doc = open_pdf(inputs[0], opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        try:
            mode = str(opts.get("page_mode") or "extract")
            selected = page_indexes(doc, str(opts.get("pages") or ""))
            if mode == "delete":
                dropped = set(selected)
                keep = [i for i in range(doc.page_count) if i not in dropped]
            elif mode == "reverse":
                keep = list(reversed(selected))
            else:                                   # extract / reorder: the given order is the new order
                keep = list(selected)
            if not keep:
                raise ConversionError(msg("pdf.err.no_pages_left"), kind="input", code="generic")
            ctx.check_cancel()
            doc.select(keep)
            ctx.progress(0.9, msg("pdf.msg.saving"))
            save_pdf(doc, out, garbage=4, clean=True)
            pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages})

    # --------------------------------------------------------------- rotate
    def _rotate(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        doc = open_pdf(inputs[0], opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        try:
            angle = int(opts.get("angle") or 90) % 360
            only = str(opts.get("rotate_only") or "all")
            selected = page_indexes(doc, str(opts.get("pages") or ""))
            rotated = 0
            for position, index in enumerate(selected):
                ctx.check_cancel()
                page = doc[index]
                landscape = page.rect.width > page.rect.height
                if (only == "landscape" and not landscape) or (only == "portrait" and landscape):
                    continue
                page.set_rotation((int(page.rotation) + angle) % 360)
                rotated += 1
                ctx.progress((position + 1) / len(selected),
                             msg("pdf.msg.page", page=index + 1, total=doc.page_count))
            save_pdf(doc, out, garbage=4, clean=True)
            pages = int(doc.page_count)
        finally:
            doc.close()
        return ConvertResult([out], info={"pages": pages, "rotated": rotated})

    # ------------------------------------------------------------- compress
    def _compress(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        doc = open_pdf(source, opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        warnings: list[str] = []
        try:
            level = str(opts.get("level") or "ebook")
            grayscale = bool(opts.get("grayscale"))
            ctx.progress(0.1)
            self._rewrite_images(doc, level, grayscale)
            ctx.check_cancel()
            ctx.progress(0.6)
            try:
                doc.subset_fonts()
            except Exception as exc:                  # font subsetting is an optimisation, never fatal
                log.debug("subset_fonts failed on %s: %s", source, exc)
            if not bool(opts.get("keep_metadata", True)):
                doc.set_metadata({})
                doc.del_xml_metadata()
            ctx.progress(0.8, msg("pdf.msg.saving"))
            # No "linearize" option: MuPDF 1.28 answers a linear save with
            # "Linearisation is no longer supported", and PyMuPDF is the only PDF writer we have.
            try:
                doc.ez_save(paths.fs_path(out), garbage=4, deflate=True, clean=True)
            except Exception as exc:
                raise errors.map_exception(exc, mupdf.BACKEND_ID) from exc
            pages = int(doc.page_count)
        finally:
            doc.close()
        before, after = _size_of(source), _size_of(out)
        if after and before and after >= before:
            warnings.append("pdf.warn.compress_grew")
        ctx.progress(1.0)
        return ConvertResult([out], warnings=warnings,
                             info={"pages": pages, "size_before": before, "size_after": after})

    @staticmethod
    def _rewrite_images(doc: Any, level: str, grayscale: bool) -> None:
        """Down-sample and re-encode the embedded images for *level* (``lossless`` keeps them)."""
        if level == "lossless":
            if grayscale:
                try:
                    doc.rewrite_images(set_to_gray=True)
                except Exception as exc:
                    log.debug("grayscale rewrite_images failed: %s", exc)
            return
        dpi, quality = COMPRESS_LEVELS.get(level, COMPRESS_LEVELS["ebook"])
        threshold = max(dpi + 1, int(dpi * 1.25))
        try:
            doc.rewrite_images(dpi_threshold=threshold, dpi_target=dpi, quality=quality, lossy=True,
                               lossless=False, set_to_gray=grayscale)
        except Exception as exc:                      # a single broken image must not fail the job
            log.debug("rewrite_images failed: %s", exc)

    # -------------------------------------------------------------- protect
    def _protect(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        pymupdf = mupdf.require()
        doc = open_pdf(inputs[0], opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        try:
            user = str(opts.get("user_password") or "")
            owner = str(opts.get("owner_password") or "") or user
            if not user and not owner:
                raise ConversionError(msg("pdf.err.protect_needs_password"), kind="input", code="generic")
            permissions = int(pymupdf.PDF_PERM_ACCESSIBILITY)
            for name in opts.get("permissions") or ():
                for flag in PERMISSION_FLAGS.get(str(name), ()):
                    permissions |= int(getattr(pymupdf, flag))
            ctx.progress(0.5, msg("pdf.msg.saving"))
            save_pdf(doc, out, garbage=4, clean=True, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                     owner_pw=owner or None, user_pw=user or None, permissions=permissions)
            pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages, "encrypted": True})

    # --------------------------------------------------------------- unlock
    def _unlock(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        pymupdf = mupdf.require()
        doc = open_pdf(inputs[0], opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        warnings: list[str] = []
        try:
            if not is_encrypted(doc):
                warnings.append("pdf.warn.not_encrypted")
            ctx.progress(0.5, msg("pdf.msg.saving"))
            save_pdf(doc, out, garbage=4, clean=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
            pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], warnings=warnings, info={"pages": pages})

    # ------------------------------------------------------------- metadata
    def _metadata(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        doc = open_pdf(inputs[0], opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        try:
            if bool(opts.get("strip_metadata")):
                doc.set_metadata({})
                doc.del_xml_metadata()
            else:
                metadata = dict(doc.metadata or {})
                for key in ("title", "author", "subject", "keywords"):
                    value = str(opts.get(key) or "")
                    if value:
                        metadata[key] = value
                doc.set_metadata(metadata)
            ctx.progress(0.8, msg("pdf.msg.saving"))
            save_pdf(doc, out, garbage=4, clean=True)
            pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages})

    # -------------------------------------------------------------- flatten
    def _flatten(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        doc = open_pdf(inputs[0], opts)
        out = ctx.temp_output(ctx.planned_outputs[0])
        try:
            if str(opts.get("flatten_mode") or "bake") == "render":
                flat = self._render_flat(ctx, doc, int(opts.get("dpi") or mupdf.DEFAULT_DPI))
                try:
                    save_pdf(flat, out, garbage=4, clean=True)
                    pages = int(flat.page_count)
                finally:
                    flat.close()
            else:
                doc.bake(annots=True, widgets=True)
                ctx.progress(0.8, msg("pdf.msg.saving"))
                save_pdf(doc, out, garbage=4, clean=True)
                pages = int(doc.page_count)
        finally:
            doc.close()
        ctx.progress(1.0)
        return ConvertResult([out], info={"pages": pages})

    @staticmethod
    def _render_flat(ctx: ConvertContext, doc: Any, dpi: int) -> Any:
        pymupdf = mupdf.require()
        flat = pymupdf.open()
        total = doc.page_count
        for index in range(total):
            ctx.check_cancel()
            page = doc[index]
            rect = page.rect
            pixmap = page.get_pixmap(dpi=dpi)
            new_page = flat.new_page(width=rect.width, height=rect.height)
            new_page.insert_image(new_page.rect, pixmap=pixmap)
            ctx.progress((index + 1) / total, msg("pdf.msg.page", page=index + 1, total=total))
        return flat


def _size_of(path: Path) -> int:
    try:
        return Path(paths.fs_path(path)).stat().st_size
    except OSError:
        return 0


CONVERTERS: list[type[Converter]] = [PdfOpsConverter]
