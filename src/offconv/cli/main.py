"""``offconv`` command line: parser, subcommands and exit codes (Section 7).

Implemented in this stage: ``doctor``, ``formats`` and ``resolve``.  Every other subcommand of
Section 7 already has its full argparse skeleton and a named hook function so that flags, help
text and exit codes stay stable while the converters land; the hooks print a short notice and
exit with the usage code.

Exit codes (Section 7)::

    0   everything finished
    1   at least one job failed / was skipped (or no route exists)
    2   usage error, or a command that is not implemented yet
    3   a required backend is missing, so nothing could run
    130 Ctrl+C (jobs cancelled cleanly, temp files removed)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from offconv import APP_NAME, __version__, i18n, paths
from offconv.cli import render
from offconv.core import formats as F
from offconv.core import settings as settings_mod
from offconv.core.backends import BUILTIN_BACKENDS, BackendRegistry
from offconv.core.converter import Fidelity
from offconv.core.formats import CATEGORY_ORDER
from offconv.core.registry import ConverterRegistry
from offconv.core.routes import Route
from offconv.core.settings import AppSettings
from offconv.i18n import t

log = logging.getLogger("offconv.cli")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_BACKEND_MISSING = 3
EXIT_INTERRUPTED = 130

PROG = "offconv"
COLLISION_CHOICES = ("rename", "overwrite", "skip")


# --------------------------------------------------------------------------- #
# Shared context
# --------------------------------------------------------------------------- #

@dataclass
class CliContext:
    """Everything the read-only commands need (the engine is only built by ``convert``)."""

    settings: AppSettings
    backends: BackendRegistry
    registry: ConverterRegistry
    settings_path: Path
    warnings: list[str] = field(default_factory=list)


def build_context(args: argparse.Namespace | None = None) -> CliContext:
    """Load settings, set the language and load the converter registry (no engine, no probes)."""
    paths.ensure_dirs()
    settings_path = paths.settings_file()
    settings = settings_mod.load(settings_path)
    language = getattr(args, "lang", "") or settings.language
    i18n.set_language(language)
    backends = BackendRegistry(settings)
    registry = ConverterRegistry(backends)
    warnings: list[str] = []
    try:
        registry.load()
    except Exception as exc:      # a broken converter module must not kill `doctor`
        warnings.append(str(exc))
        log.exception("converter registry could not be loaded")
    return CliContext(settings, backends, registry, settings_path, warnings)


def _out(line: str = "") -> None:
    print(line)


def _indent(text: str, prefix: str = "  ") -> str:
    """Indent a rendered table under its section heading."""
    return "\n".join(prefix + line if line else line for line in text.splitlines())


def _err(line: str) -> None:
    print(line, file=sys.stderr)


def _format_id(value: str) -> str | None:
    return F.normalize_id(str(value or ""))


def _unknown_format(value: str) -> int:
    _err(t("cli.unknown_format", value=value))
    return EXIT_USAGE


# --------------------------------------------------------------------------- #
# doctor
# --------------------------------------------------------------------------- #

def _path_rows() -> list[tuple[str, Path]]:
    return [
        (t("cli.path.settings"), paths.settings_file()),
        (t("cli.path.presets"), paths.presets_dir()),
        (t("cli.path.history"), paths.history_db()),
        (t("cli.path.logs"), paths.logs_dir()),
        (t("cli.path.cache"), paths.cache_dir()),
        (t("cli.path.temp"), paths.temp_dir()),
    ]


def _doctor_data(ctx: CliContext) -> dict[str, Any]:
    backends: dict[str, Any] = {}
    for backend in BUILTIN_BACKENDS:
        result = ctx.backends.status(backend.id)
        entry = result.to_dict()
        entry["label"] = ctx.backends.label(backend.id)
        if not result.available:
            entry["hint"] = ctx.backends.install_hint(backend.id)
        backends[backend.id] = entry
    return {
        "app": {"name": APP_NAME, "version": __version__},
        "python": {
            "version": sys.version.split()[0],
            "executable": sys.executable,
            "store": paths.is_store_python(),
            "frozen": paths.is_frozen(),
            "portable": paths.is_portable(),
        },
        "language": i18n.get_language(),
        "paths": {
            "settings": str(paths.settings_file()),
            "presets": str(paths.presets_dir()),
            "history": str(paths.history_db()),
            "logs": str(paths.logs_dir()),
            "cache": str(paths.cache_dir()),
            "temp": str(paths.temp_dir()),
        },
        "backends": backends,
        "converters": sorted(ctx.registry.ids()),
        "warnings": list(ctx.warnings),
    }


def cmd_doctor(args: argparse.Namespace, ctx: CliContext) -> int:
    """Report backends, paths and the Store-Python notice (Section 7)."""
    data = _doctor_data(ctx)
    if args.json:
        _out(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return EXIT_OK

    _out(f"{APP_NAME} {__version__}")
    _out(t("cli.doctor.system"))
    python = data["python"]
    _out(f"  Python {python['version']}  {python['executable']}")
    if python["store"]:
        _out("  " + t("integration.store_python_notice"))
    if python["portable"]:
        _out("  " + t("cli.doctor.portable"))
    _out(f"  {t('cli.doctor.language')}: {data['language']}")

    _out()
    _out(t("cli.doctor.paths"))
    _out(_indent(render.table([(label, str(path)) for label, path in _path_rows()])))

    _out()
    _out(t("cli.doctor.backends"))
    rows: list[tuple[str, str, str, str]] = []
    for backend in BUILTIN_BACKENDS:
        entry = data["backends"][backend.id]
        mark = t("cli.status.ok") if entry["available"] else t("cli.status.missing")
        detail = entry["path"] if entry["available"] else entry.get("hint", "")
        rows.append((mark, backend.id, entry["version"], detail))
    _out(_indent(render.table(rows)))

    ffmpeg = data["backends"].get("ffmpeg", {})
    encoders = list(ffmpeg.get("extra", {}).get("encoders", []))
    if encoders:
        highlights = [e for e in ("libx264", "libx265", "libsvtav1", "libvpx-vp9", "aac", "libmp3lame",
                                  "libopus", "flac") if e in encoders]
        _out("  " + t("cli.doctor.encoders", count=len(encoders), names=", ".join(highlights)))

    _out()
    _out(t("cli.doctor.converters"))
    converters = data["converters"]
    _out("  " + (", ".join(converters) if converters else t("cli.doctor.no_converters")))
    for warning in ctx.warnings:
        _err(t("cli.error", message=warning))
    return EXIT_OK


# --------------------------------------------------------------------------- #
# formats
# --------------------------------------------------------------------------- #

def _fidelity_label(fidelity: Fidelity) -> str:
    return t(fidelity.label_key)


def _status_label(available: bool) -> str:
    return t("cli.status.ok") if available else t("cli.status.missing")


def _route_backends(route: Route) -> str:
    return ", ".join(route.requires) or "-"


def _targets_table(ctx: CliContext, source: str, *, include_unavailable: bool) -> list[list[str]]:
    rows: list[list[str]] = []
    for info in ctx.registry.targets_for(source):
        if not info.available and not include_unavailable:
            continue
        rows.append([info.target, info.op or "-", _fidelity_label(info.fidelity),
                     _route_backends(info.route), _status_label(info.available), info.route.describe()])
    return rows


def _sources_table(ctx: CliContext, target: str, *, include_unavailable: bool) -> list[list[str]]:
    rows: list[list[str]] = []
    for source in ctx.registry.sources():
        for info in ctx.registry.targets_for(source):
            if info.target != target or (not info.available and not include_unavailable):
                continue
            rows.append([source, info.op or "-", _fidelity_label(info.fidelity),
                         _route_backends(info.route), _status_label(info.available),
                         info.route.describe()])
    return rows


def _matrix_markdown(ctx: CliContext, *, include_unavailable: bool) -> str:
    headers = [t("cli.formats.col_source"), t("cli.formats.col_target"), t("cli.formats.col_op"),
               t("cli.formats.col_converter"), t("cli.formats.col_fidelity"),
               t("cli.formats.col_backends"), t("cli.formats.col_status")]
    rows: list[list[str]] = []
    for row in ctx.registry.matrix():
        if not row.available and not include_unavailable:
            continue
        rows.append([row.source, row.target, row.op or "", row.converter_id,
                     _fidelity_label(row.fidelity), ", ".join(row.requires),
                     _status_label(row.available)])
    title = f"# {t('cli.formats.title')}\n"
    if not rows:
        return title + "\n" + t("cli.formats.none")
    return title + "\n" + render.markdown_table(rows, headers)


def _format_overview(ctx: CliContext) -> str:
    """Every known format grouped by category, with how many targets it reaches."""
    blocks: list[str] = []
    for category in CATEGORY_ORDER:
        formats = F.formats_in(category)
        if not formats:
            continue
        rows: list[list[str]] = []
        for fmt in formats:
            targets = [i for i in ctx.registry.targets_for(fmt.id) if i.available]
            rows.append([fmt.id, ", ".join(fmt.extensions), F.label_of(fmt.id),
                         str(len(targets)) if targets else "-"])
        blocks.append(f"{category.label}\n" + _indent(render.table(
            rows, [t("cli.formats.col_format"), t("cli.formats.col_extensions"),
                   t("cli.formats.col_label"), t("cli.formats.col_targets")])))
    return "\n\n".join(blocks)


def cmd_formats(args: argparse.Namespace, ctx: CliContext) -> int:
    """List formats, the targets of one format or the whole matrix (also as markdown)."""
    include_unavailable = bool(args.all)
    source = target = None
    if args.source:
        source = _format_id(args.source)
        if source is None:
            return _unknown_format(args.source)
    if args.target:
        target = _format_id(args.target)
        if target is None:
            return _unknown_format(args.target)

    if args.markdown:
        _out(_matrix_markdown(ctx, include_unavailable=include_unavailable))
        return EXIT_OK

    headers = [t("cli.formats.col_target") if source else t("cli.formats.col_source"),
               t("cli.formats.col_op"), t("cli.formats.col_fidelity"), t("cli.formats.col_backends"),
               t("cli.formats.col_status"), t("cli.formats.col_route")]
    if source is not None:
        rows = _targets_table(ctx, source, include_unavailable=include_unavailable)
        if target is not None:
            rows = [r for r in rows if r[0] == target]
        _out(t("cli.formats.targets_of", format=source.upper()))
    elif target is not None:
        rows = _sources_table(ctx, target, include_unavailable=include_unavailable)
        _out(t("cli.formats.sources_of", format=target.upper()))
    else:
        _out(_format_overview(ctx))
        return EXIT_OK

    _out(_indent(render.table(rows, headers)) if rows else t("cli.formats.none"))
    return EXIT_OK


# --------------------------------------------------------------------------- #
# resolve
# --------------------------------------------------------------------------- #

def cmd_resolve(args: argparse.Namespace, ctx: CliContext) -> int:
    """Show the route ``src -> dst`` the engine would pick (Section 4.5)."""
    source = _format_id(args.src)
    if source is None:
        return _unknown_format(args.src)
    target = _format_id(args.dst)
    if target is None:
        return _unknown_format(args.dst)
    op = args.op or None
    route = ctx.registry.resolve(source, target, op=op, include_unavailable=True)
    if route is None:
        _out(t("cli.resolve.no_route", source=source.upper(), target=target.upper()))
        return EXIT_FAILED
    _out(t("cli.resolve.header", source=source.upper(), target=target.upper(), route=route.describe()))
    rows = [
        [t("cli.formats.col_fidelity"), _fidelity_label(route.fidelity)],
        [t("cli.formats.col_backends"), _route_backends(route)],
        [t("cli.formats.col_converter"), " -> ".join(route.converter_ids)],
        [t("cli.formats.col_status"), _status_label(route.available)],
    ]
    _out(_indent(render.table(rows)))
    if not route.available:
        _out(t("cli.resolve.missing", backends=", ".join(route.missing_backends)))
        return EXIT_BACKEND_MISSING
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Hooks for the subcommands of the later stages (Section 7)
# --------------------------------------------------------------------------- #

def _not_implemented(command: str) -> int:
    _err(t("cli.not_implemented", command=command))
    return EXIT_USAGE


def cmd_convert(args: argparse.Namespace, ctx: CliContext) -> int:
    """Batch conversion (Phase 0 remainder: implemented once the converters land)."""
    return _not_implemented("convert")


def cmd_presets(args: argparse.Namespace, ctx: CliContext) -> int:
    """``presets list|show|export|import|delete``."""
    return _not_implemented("presets")


def cmd_history(args: argparse.Namespace, ctx: CliContext) -> int:
    """``history [--limit] [--query] [--json] | history clear``."""
    return _not_implemented("history")


def cmd_pdf(args: argparse.Namespace, ctx: CliContext) -> int:
    """``pdf merge|split|rotate|compress|protect|unlock|to-images|to-text`` shortcuts."""
    return _not_implemented("pdf")


def cmd_shell(args: argparse.Namespace, ctx: CliContext) -> int:
    """``shell install|uninstall`` (per-user Explorer / Send To integration)."""
    return _not_implemented("shell")


def cmd_self_test(args: argparse.Namespace, ctx: CliContext) -> int:
    """``self-test [--quick] [--out DIR]``."""
    return _not_implemented("self-test")


def cmd_gui(args: argparse.Namespace, ctx: CliContext) -> int:
    """``gui [files...]`` - launches the PySide6 window."""
    return _not_implemented("gui")


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #

def _add_convert(sub: Any) -> None:
    parser = sub.add_parser("convert", help="convert files")
    parser.add_argument("inputs", nargs="+", type=Path, metavar="input")
    parser.add_argument("--to", dest="target", metavar="FORMAT")
    parser.add_argument("--op", dest="op", metavar="OP")
    parser.add_argument("--preset", dest="preset", metavar="ID")
    parser.add_argument("-o", dest="options", action="append", default=[], metavar="key=value")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--out-dir", dest="out_dir", type=Path, metavar="DIR")
    where.add_argument("--same-dir", dest="same_dir", action="store_true")
    where.add_argument("--subdir", dest="subdir", metavar="NAME")
    parser.add_argument("--template", dest="template", metavar="TEMPLATE")
    parser.add_argument("--on-exists", dest="on_exists", choices=COLLISION_CHOICES)
    parser.add_argument("--recursive", dest="recursive", action="store_true", default=None)
    parser.add_argument("--no-recursive", dest="recursive", action="store_false")
    parser.add_argument("--combine", action="store_true")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--workers", type=int, metavar="N")
    parser.add_argument("--force-basic", dest="force_basic", action="store_true")
    parser.set_defaults(handler=cmd_convert)


def _add_formats(sub: Any) -> None:
    parser = sub.add_parser("formats", help="list formats and routes")
    parser.add_argument("--from", dest="source", metavar="FORMAT")
    parser.add_argument("--to", dest="target", metavar="FORMAT")
    parser.add_argument("--all", action="store_true", help="include unavailable routes")
    parser.add_argument("--markdown", action="store_true", help="emit the docs/FORMATS.md table")
    parser.set_defaults(handler=cmd_formats)


def _add_resolve(sub: Any) -> None:
    parser = sub.add_parser("resolve", help="show the route between two formats")
    parser.add_argument("src", metavar="SRC")
    parser.add_argument("dst", metavar="DST")
    parser.add_argument("--op", dest="op", metavar="OP")
    parser.set_defaults(handler=cmd_resolve)


def _add_doctor(sub: Any) -> None:
    parser = sub.add_parser("doctor", help="report backends, paths and settings")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(handler=cmd_doctor)


def _add_presets(sub: Any) -> None:
    parser = sub.add_parser("presets", help="manage presets")
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("list")
    show = actions.add_parser("show")
    show.add_argument("id", metavar="ID")
    export = actions.add_parser("export")
    export.add_argument("id", metavar="ID")
    export.add_argument("file", type=Path)
    imp = actions.add_parser("import")
    imp.add_argument("file", type=Path)
    delete = actions.add_parser("delete")
    delete.add_argument("id", metavar="ID")
    parser.set_defaults(handler=cmd_presets)


def _add_history(sub: Any) -> None:
    parser = sub.add_parser("history", help="show or clear the conversion history")
    parser.add_argument("action", nargs="?", choices=("clear",))
    parser.add_argument("--limit", type=int, default=50, metavar="N")
    parser.add_argument("--query", metavar="TEXT")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(handler=cmd_history)


def _add_pdf(sub: Any) -> None:
    parser = sub.add_parser("pdf", help="PDF shortcuts")
    actions = parser.add_subparsers(dest="action")
    merge = actions.add_parser("merge")
    merge.add_argument("inputs", nargs="+", type=Path, metavar="pdf")
    merge.add_argument("-o", dest="output", type=Path, required=True)
    split = actions.add_parser("split")
    split.add_argument("input", type=Path)
    split.add_argument("--every", type=int, metavar="N")
    split.add_argument("--pages", metavar="RANGES")
    rotate = actions.add_parser("rotate")
    rotate.add_argument("input", type=Path)
    rotate.add_argument("--angle", type=int, choices=(90, 180, 270), required=True)
    rotate.add_argument("--pages", metavar="RANGES")
    compress = actions.add_parser("compress")
    compress.add_argument("input", type=Path)
    compress.add_argument("--level", choices=("email", "screen", "ebook", "print", "lossless"))
    protect = actions.add_parser("protect")
    protect.add_argument("input", type=Path)
    protect.add_argument("--user", dest="user_password", required=True)
    protect.add_argument("--owner", dest="owner_password")
    unlock = actions.add_parser("unlock")
    unlock.add_argument("input", type=Path)
    unlock.add_argument("--password", required=True)
    to_images = actions.add_parser("to-images")
    to_images.add_argument("input", type=Path)
    to_images.add_argument("--dpi", type=int, default=150)
    to_images.add_argument("--format", dest="image_format", default="png")
    to_text = actions.add_parser("to-text")
    to_text.add_argument("input", type=Path)
    parser.set_defaults(handler=cmd_pdf)


def _add_shell(sub: Any) -> None:
    parser = sub.add_parser("shell", help="Explorer / Send To integration (per user)")
    actions = parser.add_subparsers(dest="action")
    install = actions.add_parser("install")
    for flag in ("--start-menu", "--desktop", "--sendto", "--context-menu", "--app-paths", "--all"):
        install.add_argument(flag, action="store_true", dest=flag.lstrip("-").replace("-", "_"))
    install.add_argument("--dry-run", dest="dry_run", action="store_true")
    uninstall = actions.add_parser("uninstall")
    uninstall.add_argument("--dry-run", dest="dry_run", action="store_true")
    parser.set_defaults(handler=cmd_shell)


def _add_self_test(sub: Any) -> None:
    parser = sub.add_parser("self-test", help="run one conversion per bundled library")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--out", type=Path, metavar="DIR")
    parser.set_defaults(handler=cmd_self_test)


def _add_gui(sub: Any) -> None:
    parser = sub.add_parser("gui", help="launch the graphical interface")
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--preset", metavar="ID")
    parser.add_argument("--to", dest="target", metavar="FORMAT")
    parser.add_argument("--start", action="store_true")
    parser.set_defaults(handler=cmd_gui)


def build_parser() -> argparse.ArgumentParser:
    """The complete Section 7 parser (later subcommands included, with hook handlers)."""
    parser = argparse.ArgumentParser(prog=PROG, description=f"{APP_NAME} - offline file conversion")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--lang", choices=i18n.LANGUAGES, help="interface language for this run")
    sub = parser.add_subparsers(dest="command", metavar="command")
    _add_convert(sub)
    _add_formats(sub)
    _add_resolve(sub)
    _add_doctor(sub)
    _add_presets(sub)
    _add_history(sub)
    _add_pdf(sub)
    _add_shell(sub)
    _add_self_test(sub)
    _add_gui(sub)
    return parser


def main(argv: Sequence[str] | None = None, *, context: CliContext | None = None) -> int:
    """Entry point of the ``offconv`` console script and of ``python -m offconv.cli``."""
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:                     # argparse already printed the message
        return int(exc.code or EXIT_OK)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return EXIT_USAGE
    if getattr(args, "lang", None):
        i18n.set_language(args.lang)
    ctx = context if context is not None else build_context(args)
    try:
        return int(handler(args, ctx))
    except KeyboardInterrupt:
        _err(t("cli.interrupted"))
        return EXIT_INTERRUPTED
    except Exception as exc:
        from offconv.core.errors import ConversionError, map_exception

        error = exc if isinstance(exc, ConversionError) else map_exception(exc)
        _err(t("cli.error", message=error.message))
        if error.hint:
            _err("  " + error.hint)
        log.exception("command %s failed", getattr(args, "command", "?"))
        return EXIT_BACKEND_MISSING if error.kind == "backend_missing" else EXIT_FAILED


if __name__ == "__main__":      # pragma: no cover - `python -m offconv.cli.main`
    sys.exit(main())
