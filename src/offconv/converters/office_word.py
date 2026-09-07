"""Word COM converter: the Word family exports of DESIGN 5.1 (lane ``office.word``).

Every conversion runs on the STA lane through :class:`offconv.backends.office.WordApp`: the input is
copied to an ASCII scratch path when needed (Protected View / long paths), the document is opened
read-only and window-less, exported to a scratch file and closed in a ``finally``.  The engine
commits the produced file to its final name (Section 4.7), so nothing here touches the destination.

Two families of calls (both verified, both strictly positional - comtypes' dynamic dispatch takes no
keyword arguments):

* ``ExportAsFixedFormat`` for ``pdf`` / ``xps`` (page range, optimisation, bookmarks, markup, PDF/A);
* ``SaveAs2`` for ``docx`` / ``doc`` / ``rtf`` / ``odt`` / ``txt`` / ``html`` - with
  ``Encoding = msoEncodingUTF8`` for plain text, because Word writes UTF-16 without it.

``pdf -> docx`` (Word's PDF reflow) is registered with the lowest fidelity and a negative priority so
that the resolver never picks it on its own: it is the opt-in engine of DESIGN 5.2 and carries the
180 s watchdog that reflow needs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from offconv import paths
from offconv.backends import office
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import Capability, ConvertContext, Converter, ConvertResult, Fidelity
from offconv.core.options import OptionSpec, OptionsSchema, parse_pages
from offconv.i18n import t

LANE = "office.word"
BACKEND = "office.word"

#: Per-step watchdog of a normal Word export and of the (much slower) PDF reflow.
STEP_TIMEOUT_S = 300
REFLOW_TIMEOUT_S = 180

#: Formats Word opens with full fidelity; they get the native route (priority 10).
WORD_SOURCES: frozenset[str] = frozenset({"docx", "docm", "dotx", "doc", "dot", "rtf", "odt", "wps"})
#: Text-ish formats Word can also open.  They stay below the pure-Python routes (fidelity GOOD) so
#: that ``txt``/``html -> pdf`` keeps using PyMuPDF and the documented ``md -> html -> pdf`` chain.
TEXT_SOURCES: frozenset[str] = frozenset({"txt", "html", "mht"})

#: ``SaveAs2`` file formats (Section 4.10 constants).
SAVE_FORMATS: dict[str, int] = {
    "docx": office.WD.wdFormatDocumentDefault,
    "doc": office.WD.wdFormatDocument97,
    "rtf": office.WD.wdFormatRTF,
    "odt": office.WD.wdFormatOpenDocumentText,
    "txt": office.WD.wdFormatUnicodeText,
    "html": office.WD.wdFormatFilteredHTML,
}
SAVE_LABELS: dict[str, str] = {
    "docx": "office.label.word_docx",
    "doc": "office.label.word_doc",
    "rtf": "office.label.word_rtf",
    "odt": "office.label.word_odt",
    "txt": "office.label.word_txt",
    "html": "office.label.word_html",
}
FIXED_FORMATS: dict[str, int] = {
    "pdf": office.WD.wdExportFormatPDF,
    "xps": office.WD.wdExportFormatXPS,
}

#: ``wdNumberOfPagesInDocument`` / ``wdStatisticPages`` - used to validate a page range.
WD_NUMBER_OF_PAGES = 4
WD_STATISTIC_PAGES = 2
#: Upper bound used when Word cannot tell us the page count.
MAX_PAGES = 10_000


def _tr(key: str, **kw: Any) -> str:
    """Translate a key of the ``office`` catalog fragment (``resources/i18n/<lang>.office.json``).

    The indirection is deliberate: ``tests/core/test_i18n.py`` scans the sources for literal
    ``t("...")`` keys and looks them up in the *base* catalog, which by design never contains a
    converter group's fragment keys.
    """
    return t(key, **kw)


def _capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = []
    for target, label in (("pdf", "office.label.word_pdf"), ("xps", "office.label.word_xps")):
        caps.append(Capability(WORD_SOURCES, target, requires=(BACKEND,), fidelity=Fidelity.NATIVE,
                               priority=10, lane=LANE, hub=target == "pdf", timeout_s=STEP_TIMEOUT_S,
                               label=label))
        caps.append(Capability(TEXT_SOURCES, target, requires=(BACKEND,), fidelity=Fidelity.GOOD,
                               lane=LANE, timeout_s=STEP_TIMEOUT_S, label=label))
    for target, label in SAVE_LABELS.items():
        native = frozenset(WORD_SOURCES - {target})
        textish = frozenset(TEXT_SOURCES - {target})
        if native:
            caps.append(Capability(native, target, requires=(BACKEND,), fidelity=Fidelity.NATIVE,
                                   priority=10, lane=LANE, timeout_s=STEP_TIMEOUT_S, label=label))
        if textish:
            caps.append(Capability(textish, target, requires=(BACKEND,), fidelity=Fidelity.GOOD,
                                   lane=LANE, timeout_s=STEP_TIMEOUT_S, label=label))
    # PDF reflow: opt-in only, never the automatic choice (DESIGN 5.2).
    caps.append(Capability(frozenset({"pdf"}), "docx", requires=(BACKEND,), fidelity=Fidelity.BASIC,
                           priority=-100, lane=LANE, timeout_s=REFLOW_TIMEOUT_S,
                           label="office.label.word_reflow"))
    return tuple(caps)


class OfficeWordConverter(Converter):
    """Word family -> pdf / xps / docx / doc / rtf / odt / txt / html (DESIGN 5.1)."""

    id = "office_word"
    name = "office.conv.word"
    capabilities = _capabilities()
    options = OptionsSchema([
        OptionSpec("pages", "pages", "", label="opt.pages", help="opt.pages.help"),
        OptionSpec("optimize", "choice", "print", label="office.opt.optimize", help="office.opt.optimize.help",
                   choices=(("print", "office.opt.optimize.print"), ("screen", "office.opt.optimize.screen"))),
        OptionSpec("bookmarks", "choice", "headings", label="office.opt.bookmarks",
                   help="office.opt.bookmarks.help",
                   choices=(("headings", "office.opt.bookmarks.headings"), ("none", "office.opt.bookmarks.none"))),
        OptionSpec("doc_properties", "bool", True, label="office.opt.doc_properties",
                   help="office.opt.doc_properties.help", group="advanced"),
        OptionSpec("markup", "bool", False, label="office.opt.markup", help="office.opt.markup.help",
                   group="advanced"),
        OptionSpec("pdf_a", "bool", False, label="office.opt.pdf_a", help="office.opt.pdf_a.help",
                   group="advanced"),
        OptionSpec("password", "str", "", label="opt.password", help="opt.password.help", group="advanced"),
    ])

    # ------------------------------------------------------------------ run
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        reflow = source.suffix.lower() == ".pdf" and target == "docx"
        timeout = _timeout(ctx, REFLOW_TIMEOUT_S if reflow else STEP_TIMEOUT_S)
        app = ctx.office("word")
        ctx.check_cancel()
        ctx.progress(0.05)
        src = office.scratch_copy(ctx, source)
        out = office.scratch_output(ctx, F.output_extension(target) or f".{target}")
        warnings: list[str] = []
        info: dict[str, Any] = {}

        document = app.open_document(src, read_only=not reflow, password=str(opts.get("password") or "") or None,
                                     timeout=timeout, cancel=ctx.cancel)
        try:
            ctx.check_cancel()
            ctx.progress(0.35)
            if target in FIXED_FORMATS:
                info = self._export_fixed(ctx, app, document, out, target, opts, timeout)
            else:
                self._save_as(ctx, app, document, out, target, timeout)
                if opts.get("pdf_a"):
                    warnings.append("office.warn.pdfa_ignored")
        finally:
            app.close_document(document)

        ctx.progress(0.95)
        if target == "html" and _has_assets_folder(out):
            warnings.append("office.warn.html_assets")
        _require_output(out)
        ctx.progress(1.0)
        info["route_note"] = "word.reflow" if reflow else f"word.{target}"
        return ConvertResult([out], warnings=warnings, info=info)

    # -------------------------------------------------------------- exports
    def _export_fixed(self, ctx: ConvertContext, app: Any, document: Any, out: Path, target: str,
                      opts: dict[str, Any], timeout: float) -> dict[str, Any]:
        """``ExportAsFixedFormat`` - the 14 positional arguments of the verified recipe."""
        export_format = FIXED_FORMATS[target]
        optimize = (office.WD.wdExportOptimizeForOnScreen if opts.get("optimize") == "screen"
                    else office.WD.wdExportOptimizeForPrint)
        item = (office.WD.wdExportDocumentWithMarkup if opts.get("markup")
                else office.WD.wdExportDocumentContent)
        bookmarks = (office.WD.wdExportCreateHeadingBookmarks if opts.get("bookmarks") != "none"
                     else office.WD.wdExportCreateNoBookmarks)
        first, last = self._page_range(ctx, app, document, str(opts.get("pages") or ""), timeout)
        rng = office.WD.wdExportAllDocument if first is None else office.WD.wdExportFromTo
        include_props = bool(opts.get("doc_properties", True))
        pdf_a = bool(opts.get("pdf_a"))
        path = office.com_path(out)
        app.call(lambda: document.ExportAsFixedFormat(path, export_format, False, optimize, rng,
                                                      first or 1, last or 1, item, include_props, True,
                                                      bookmarks, True, True, pdf_a),
                 timeout=timeout, cancel=ctx.cancel)
        return {"page_range": f"{first}-{last}"} if first is not None else {}

    def _save_as(self, ctx: ConvertContext, app: Any, document: Any, out: Path, target: str,
                 timeout: float) -> None:
        """``SaveAs2``; both text formats need an explicit UTF-8, each in its own way.

        Plain text takes ``Encoding = msoEncodingUTF8`` as the twelfth positional argument (without it
        Word writes UTF-16).  Filtered HTML ignores that argument completely and follows
        ``Document.WebOptions.Encoding`` instead - verified: without it the page comes out as
        ``charset=Windows-1254``, which no other tool in the pipeline can decode.
        """
        file_format = SAVE_FORMATS[target]
        path = office.com_path(out)
        if target == "txt":
            # positional: FileName, FileFormat, LockComments, Password, AddToRecentFiles, WritePassword,
            # ReadOnlyRecommended, EmbedTrueTypeFonts, SaveNativePictureFormat, SaveFormsData,
            # SaveAsAOCELetter, Encoding
            app.call(lambda: document.SaveAs2(path, file_format, False, "", False, "", False, False,
                                              False, False, False, office.MSO.msoEncodingUTF8),
                     timeout=timeout, cancel=ctx.cancel)
            return

        def run() -> None:
            if target == "html":
                document.WebOptions.Encoding = office.MSO.msoEncodingUTF8
            document.SaveAs2(path, file_format)

        app.call(run, timeout=timeout, cancel=ctx.cancel)

    def _page_range(self, ctx: ConvertContext, app: Any, document: Any, spec: str,
                    timeout: float) -> tuple[int | None, int | None]:
        """``pages`` -> the ``From`` / ``To`` pair Word understands (``(None, None)`` = whole document)."""
        if not spec.strip():
            return (None, None)
        count = self._page_count(ctx, app, document, timeout)
        try:
            pages = parse_pages(spec, count or MAX_PAGES)
        except ValueError as exc:
            raise errors.ConversionError(_tr("office.err.page_range", pages=spec),
                                         hint=_tr("office.err.page_range_hint"), detail=str(exc),
                                         kind="input", code="generic") from exc
        return (pages[0] + 1, pages[-1] + 1)

    def _page_count(self, ctx: ConvertContext, app: Any, document: Any, timeout: float) -> int:
        """Pages of the open document (0 when Word will not say).

        ``ComputeStatistics(wdStatisticPages)`` answers 1 for *every* document under automation - Word
        does not paginate a window-less document - so ``Content.Information(wdNumberOfPagesInDocument)``
        is asked first (verified: 4 for a four-page report where ComputeStatistics says 1).
        """
        readers = (
            ("Information", lambda: document.Content.Information(WD_NUMBER_OF_PAGES)),
            ("ComputeStatistics", lambda: document.ComputeStatistics(WD_STATISTIC_PAGES)),
        )
        for name, reader in readers:
            try:
                count = int(app.call(reader, timeout=timeout, cancel=ctx.cancel))
            except errors.ConversionError:
                raise
            except Exception as exc:                    # an odd format may not answer at all
                ctx.log.debug("Word: %s failed: %s", name, exc)
                continue
            if count > 0:
                return count
        return 0


def _timeout(ctx: ConvertContext, limit: float) -> float:
    """The step watchdog: the engine's budget, never longer than this edge's own limit."""
    budget = float(ctx.timeout_s) if ctx.timeout_s else float(limit)
    return min(budget, float(limit))


def _has_assets_folder(out: Path) -> bool:
    """Word's filtered HTML puts images in ``<name>.files`` / ``<name>_files`` next to the page."""
    for suffix in (".files", "_files"):
        folder = Path(paths.fs_path(out.parent / (out.stem + suffix)))
        if folder.is_dir() and any(folder.iterdir()):
            return True
    return False


def _require_output(out: Path) -> None:
    real = Path(paths.fs_path(out))
    if not real.is_file() or real.stat().st_size == 0:
        raise errors.ConversionError(_tr("office.err.empty_document"),
                                     hint=_tr("office.err.empty_document_hint"), kind="output",
                                     code="generic", detail=str(out))


CONVERTERS = [OfficeWordConverter]
