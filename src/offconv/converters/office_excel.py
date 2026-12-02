"""Excel COM converter: the workbook exports of DESIGN 5.1 (lane ``office.excel``).

``ExportAsFixedFormat`` writes PDF/XPS - for the whole workbook, for the active sheet or for a named
selection - after the requested page setup (fit to one page wide, orientation, gridlines) has been
applied to every sheet that takes part.  ``SaveAs`` writes the workbook formats; CSV is the special
case: Excel only ever writes the *active* sheet, so each sheet is copied into a throw-away workbook
and saved from there (ONE_TO_MANY, UTF-8 via ``xlCSVUTF8`` - never 6, which is ANSI).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from offconv import paths
from offconv.backends import office
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import Arity, Capability, ConvertContext, Converter, ConvertResult, Fidelity
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.i18n import t

LANE = "office.excel"
BACKEND = "office.excel"
STEP_TIMEOUT_S = 300

#: Workbook formats Excel opens natively.
BOOK_SOURCES: frozenset[str] = frozenset({"xlsx", "xlsm", "xlsb", "xls", "ods"})
#: Delimited text Excel also opens; the pure-Python data routes keep the workbook targets for these.
TEXT_SOURCES: frozenset[str] = frozenset({"csv", "tsv"})

SAVE_FORMATS: dict[str, int] = {
    "xlsx": office.XL.xlOpenXMLWorkbook,
    "xls": office.XL.xlExcel8,
    "ods": office.XL.xlOpenDocumentSpreadsheet,
    "html": office.XL.xlHtml,
}
SAVE_LABELS: dict[str, str] = {
    "xlsx": "office.label.xl_xlsx",
    "xls": "office.label.xl_xls",
    "ods": "office.label.xl_ods",
    "html": "office.label.xl_html",
}
FIXED_TYPES: dict[str, int] = {"pdf": office.XL.xlTypePDF, "xps": office.XL.xlTypeXPS}

#: ``xlSheetVisible`` - hidden sheets cannot be copied into a one-sheet workbook.
XL_SHEET_VISIBLE = -1


def _tr(key: str, **kw: Any) -> str:
    """Translate a key of the ``office`` catalog fragment (see :mod:`offconv.converters.office_word`)."""
    return t(key, **kw)


def _capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = []
    for target, label in (("pdf", "office.label.xl_pdf"), ("xps", "office.label.xl_xps")):
        caps.append(Capability(BOOK_SOURCES, target, requires=(BACKEND,), fidelity=Fidelity.NATIVE,
                               priority=10, lane=LANE, hub=target == "pdf", timeout_s=STEP_TIMEOUT_S,
                               label=label))
        caps.append(Capability(TEXT_SOURCES, target, requires=(BACKEND,), fidelity=Fidelity.GOOD,
                               lane=LANE, timeout_s=STEP_TIMEOUT_S, label=label))
    for target, label in SAVE_LABELS.items():
        sources = frozenset(BOOK_SOURCES - {target})
        caps.append(Capability(sources, target, requires=(BACKEND,), fidelity=Fidelity.NATIVE, priority=10,
                               lane=LANE, timeout_s=STEP_TIMEOUT_S, label=label))
    caps.append(Capability(BOOK_SOURCES, "csv", requires=(BACKEND,), arity=Arity.ONE_TO_MANY,
                           fidelity=Fidelity.NATIVE, priority=10, lane=LANE, timeout_s=STEP_TIMEOUT_S,
                           label="office.label.xl_csv"))
    return tuple(caps)


class OfficeExcelConverter(Converter):
    """Excel family -> pdf / xps / xlsx / xls / csv (per sheet) / ods / html (DESIGN 5.1)."""

    id = "office_excel"
    name = "office.conv.excel"
    capabilities = _capabilities()
    options = OptionsSchema([
        OptionSpec("sheets", "str", "all", label="office.opt.sheets", help="office.opt.sheets.help"),
        OptionSpec("fit_to_width", "bool", False, label="office.opt.fit_to_width",
                   help="office.opt.fit_to_width.help"),
        OptionSpec("orientation", "choice", "auto", label="opt.orientation", help="opt.orientation.help",
                   choices=(("auto", "opt.orientation.auto"), ("portrait", "opt.orientation.portrait"),
                            ("landscape", "opt.orientation.landscape"))),
        OptionSpec("gridlines", "bool", False, label="office.opt.gridlines", help="office.opt.gridlines.help"),
        OptionSpec("quality", "choice", "standard", label="office.opt.quality",
                   help="office.opt.quality.help",
                   choices=(("standard", "office.opt.quality.standard"),
                            ("minimum", "office.opt.quality.minimum")), group="advanced"),
        OptionSpec("ignore_print_areas", "bool", False, label="office.opt.ignore_print_areas",
                   help="office.opt.ignore_print_areas.help", group="advanced"),
        OptionSpec("doc_properties", "bool", True, label="office.opt.doc_properties",
                   help="office.opt.doc_properties.help", group="advanced"),
        OptionSpec("password", "str", "", label="opt.password", help="opt.password.help", group="advanced"),
    ])

    # ------------------------------------------------------------------ run
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        timeout = _timeout(ctx, STEP_TIMEOUT_S)
        app = ctx.office("excel")
        ctx.check_cancel()
        ctx.progress(0.05)
        src = office.scratch_copy(ctx, source)
        warnings: list[str] = []

        workbook = app.open_workbook(src, password=str(opts.get("password") or "") or None, timeout=timeout,
                                     cancel=ctx.cancel)
        try:
            ctx.check_cancel()
            ctx.progress(0.2)
            if target == "csv":
                outputs, info = self._export_csv(ctx, app, workbook, opts, timeout, warnings)
            elif target in FIXED_TYPES:
                outputs, info = self._export_fixed(ctx, app, workbook, target, opts, timeout, warnings)
            else:
                outputs, info = self._save_as(ctx, app, workbook, target, timeout, warnings)
        finally:
            app.close_workbook(workbook)

        ctx.progress(1.0)
        return ConvertResult(outputs, warnings=warnings, info=info)

    # -------------------------------------------------------------- exports
    def _export_fixed(self, ctx: ConvertContext, app: Any, workbook: Any, target: str, opts: dict[str, Any],
                      timeout: float, warnings: list[str]) -> tuple[list[Path], dict[str, Any]]:
        out = office.scratch_output(ctx, F.output_extension(target) or f".{target}")
        path = office.com_path(out)
        fixed_type = FIXED_TYPES[target]
        quality = (office.XL.xlQualityMinimum if opts.get("quality") == "minimum"
                   else office.XL.xlQualityStandard)
        include_props = bool(opts.get("doc_properties", True))
        ignore_areas = bool(opts.get("ignore_print_areas"))
        wanted = str(opts.get("sheets") or "all").strip()
        sheets = self._resolve_sheets(ctx, app, workbook, wanted, timeout, warnings)
        if _page_setup_wanted(opts):
            self._apply_page_setup(ctx, app, sheets or self._all_sheets(ctx, app, workbook, timeout), opts,
                                   timeout)
        ctx.progress(0.6)

        if not sheets:
            # whole workbook (sheets == "all"): Excel writes every printable sheet into one document
            app.call(lambda: workbook.ExportAsFixedFormat(fixed_type, path, quality, include_props,
                                                          ignore_areas), timeout=timeout, cancel=ctx.cancel)
        elif len(sheets) == 1:
            sheet = sheets[0]
            app.call(lambda: sheet.ExportAsFixedFormat(fixed_type, path, quality, include_props,
                                                       ignore_areas), timeout=timeout, cancel=ctx.cancel)
        else:
            def run() -> None:
                for index, sheet in enumerate(sheets):
                    sheet.Select(index == 0)          # Replace=True selects, False extends the selection
                workbook.Windows(1).SelectedSheets.ExportAsFixedFormat(fixed_type, path, quality,
                                                                       include_props, ignore_areas)

            app.call(run, timeout=timeout, cancel=ctx.cancel)
        ctx.progress(0.95)
        _require_output(out)
        return ([out], {"route_note": f"excel.fixed.{target}", "sheets": len(sheets) or None})

    def _export_csv(self, ctx: ConvertContext, app: Any, workbook: Any, opts: dict[str, Any], timeout: float,
                    warnings: list[str]) -> tuple[list[Path], dict[str, Any]]:
        """One UTF-8 CSV per sheet: the sheet is copied into a new workbook and saved from there."""
        wanted = str(opts.get("sheets") or "all").strip()
        sheets = self._resolve_sheets(ctx, app, workbook, wanted, timeout, warnings) or \
            self._all_sheets(ctx, app, workbook, timeout)
        visible: list[tuple[Any, str]] = []
        for sheet in sheets:
            ctx.check_cancel()
            name = str(app.call(lambda s=sheet: s.Name, timeout=timeout, cancel=ctx.cancel))
            state = int(app.call(lambda s=sheet: s.Visible, timeout=timeout, cancel=ctx.cancel))
            if state == XL_SHEET_VISIBLE:
                visible.append((sheet, name))
        if not visible:
            raise errors.ConversionError(_tr("office.err.empty_document"),
                                         hint=_tr("office.err.empty_document_hint"), kind="input",
                                         code="generic", detail="no visible sheet")

        outputs: list[Path] = []
        total = len(visible)
        for index, (sheet, name) in enumerate(visible, start=1):
            ctx.check_cancel()
            out = ctx.multi_output(index, page=index, sheet=_safe(name))
            dest = office.com_path(out)

            def run(source_sheet: Any = sheet, target_path: str = dest) -> None:
                source_sheet.Copy()                    # no arguments: Excel opens a new one-sheet workbook
                book = app.app.ActiveWorkbook
                try:
                    book.SaveAs(target_path, office.XL.xlCSVUTF8)
                finally:
                    book.Close(False)

            app.call(run, timeout=timeout, cancel=ctx.cancel)
            _require_output(out)
            outputs.append(out)
            ctx.progress(0.2 + 0.75 * index / total, f"{index}/{total}")
        return (outputs, {"route_note": "excel.csv", "sheets": total})

    def _save_as(self, ctx: ConvertContext, app: Any, workbook: Any, target: str, timeout: float,
                 warnings: list[str]) -> tuple[list[Path], dict[str, Any]]:
        out = office.scratch_output(ctx, F.output_extension(target) or f".{target}")
        path = office.com_path(out)
        file_format = SAVE_FORMATS[target]

        def run() -> None:
            if target == "html":
                # verified: without this the page is written as charset=Windows-1254
                workbook.WebOptions.Encoding = office.MSO.msoEncodingUTF8
            workbook.SaveAs(path, file_format)

        app.call(run, timeout=timeout, cancel=ctx.cancel)
        ctx.progress(0.9)
        _require_output(out)
        if target == "html" and _has_assets_folder(out):
            warnings.append("office.warn.html_assets")
        return ([out], {"route_note": f"excel.saveas.{target}"})

    # --------------------------------------------------------------- sheets
    def _all_sheets(self, ctx: ConvertContext, app: Any, workbook: Any, timeout: float) -> list[Any]:
        count = int(app.call(lambda: workbook.Worksheets.Count, timeout=timeout, cancel=ctx.cancel))
        return [app.call(lambda i=index: workbook.Worksheets(i), timeout=timeout, cancel=ctx.cancel)
                for index in range(1, count + 1)]

    def _resolve_sheets(self, ctx: ConvertContext, app: Any, workbook: Any, wanted: str, timeout: float,
                        warnings: list[str]) -> list[Any]:
        """``sheets`` -> the worksheets to export (an empty list means "the whole workbook")."""
        if not wanted or wanted.lower() == "all":
            return []
        if wanted.lower() == "active":
            return [app.call(lambda: workbook.ActiveSheet, timeout=timeout, cancel=ctx.cancel)]
        names = [part.strip() for part in wanted.split(",") if part.strip()]
        available = {str(app.call(lambda s=sheet: s.Name, timeout=timeout, cancel=ctx.cancel)): sheet
                     for sheet in self._all_sheets(ctx, app, workbook, timeout)}
        chosen = [available[name] for name in names if name in available]
        if not chosen:
            raise errors.sheet_not_found(", ".join(names), detail=f"available: {', '.join(available)}",
                                         message=_tr("office.err.no_sheet", sheet=", ".join(names)),
                                         hint=_tr("office.err.no_sheet_hint"), option="sheets")
        if len(chosen) != len(names):
            warnings.append("office.warn.sheet_missing")
        return chosen

    def _apply_page_setup(self, ctx: ConvertContext, app: Any, sheets: list[Any], opts: dict[str, Any],
                          timeout: float) -> None:
        """Fit to one page wide / orientation / gridlines - only when the user asked for them.

        Every ``PageSetup`` assignment talks to the printer driver and costs real time, so the
        untouched defaults are left alone.
        """
        fit = bool(opts.get("fit_to_width"))
        orientation = str(opts.get("orientation") or "auto")
        gridlines = bool(opts.get("gridlines"))
        landscape = orientation == "landscape"
        for sheet in sheets:
            ctx.check_cancel()

            def run(current: Any = sheet) -> None:
                setup = current.PageSetup
                if fit:
                    setup.Zoom = False
                    setup.FitToPagesWide = 1
                    setup.FitToPagesTall = False
                if orientation != "auto":
                    setup.Orientation = office.XL.xlLandscape if landscape else office.XL.xlPortrait
                if gridlines:
                    setup.PrintGridlines = True

            try:
                app.call(run, timeout=timeout, cancel=ctx.cancel)
            except errors.ConversionError:
                raise
            except Exception as exc:      # a sheet without a printable range refuses PageSetup
                ctx.log.debug("Excel: page setup skipped for one sheet: %s", exc)


def _page_setup_wanted(opts: dict[str, Any]) -> bool:
    """True when the user asked for something the workbook's own page setup does not already do."""
    return (bool(opts.get("fit_to_width")) or bool(opts.get("gridlines"))
            or str(opts.get("orientation") or "auto") != "auto")


def _timeout(ctx: ConvertContext, limit: float) -> float:
    budget = float(ctx.timeout_s) if ctx.timeout_s else float(limit)
    return min(budget, float(limit))


def _safe(name: str) -> str:
    """A sheet name usable inside an output file name."""
    cleaned = "".join("_" if ch in '<>:"/\\|?*' else ch for ch in name).strip()
    return cleaned or "sheet"


def _has_assets_folder(out: Path) -> bool:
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
                                     code="excel_save_failed", detail=str(out))


CONVERTERS = [OfficeExcelConverter]
