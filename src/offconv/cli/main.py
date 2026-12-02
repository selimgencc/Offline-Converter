"""``offconv`` command line: parser, subcommands and exit codes (Section 7).

Every Section 7 subcommand is implemented here.  ``doctor``, ``formats`` and ``resolve`` are
read-only and only need a :class:`CliContext`; ``convert``, ``pdf`` and ``self-test`` build a full
:class:`~offconv.core.session.Session` (engine + presets + history) through :func:`_open_session`,
run one batch and translate its outcome into an exit code.  ``shell`` and ``gui`` are thin fronts
over ``offconv.gui.*``, imported lazily so that the CLI keeps working without PySide6.

Exit codes (Section 7)::

    0   everything finished
    1   at least one job failed / was skipped (or no route exists)
    2   usage error
    3   a required backend is missing, so nothing could run
    130 Ctrl+C (jobs cancelled cleanly, temp files removed)
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import APP_NAME, __version__, i18n, paths
from offconv import log as applog
from offconv.cli import render
from offconv.core import formats as F
from offconv.core import options as options_mod
from offconv.core import settings as settings_mod
from offconv.core.backends import BUILTIN_BACKENDS, OFFICE_BACKENDS, BackendRegistry
from offconv.core.converter import Fidelity
from offconv.core.formats import CATEGORY_ORDER
from offconv.core.jobs import JobSnapshot, JobState
from offconv.core.naming import Collision, OutputMode, OutputPolicy
from offconv.core.registry import ConverterRegistry
from offconv.core.routes import Route
from offconv.core.settings import AppSettings
from offconv.i18n import t

if TYPE_CHECKING:      # heavy modules are imported lazily by _open_session / _preset_store
    from offconv.core.history import History
    from offconv.core.presets import Preset, PresetStore
    from offconv.core.session import Session

log = logging.getLogger("offconv.cli")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_BACKEND_MISSING = 3
EXIT_INTERRUPTED = 130

PROG = "offconv"
COLLISION_CHOICES = ("rename", "overwrite", "skip")

#: How long ``convert`` waits for the batch to finish before giving up (a full day: real batches
#: are bounded by the per-step watchdogs of the engine, not by this).
BATCH_TIMEOUT_S = 24 * 3600
#: Poll interval of the batch wait; short enough for Ctrl+C to be delivered promptly on Windows.
WAIT_TICK_S = 0.2

#: ``shell install`` flag destination -> ``offconv.gui.integration`` item id (Section 6.10), in the
#: order the items are installed and reported.
SHELL_FLAGS: dict[str, str] = {
    "start_menu": "start_menu",
    "desktop": "desktop",
    "sendto": "send_to",
    "preset_send_to": "preset_send_to",
    "context_menu": "context_menu",
    "app_paths": "app_paths",
}
#: Every integration item ``shell install --all`` (or no flag at all) installs.
SHELL_ITEMS: tuple[str, ...] = tuple(SHELL_FLAGS.values())


# --------------------------------------------------------------------------- #
# Shared context
# --------------------------------------------------------------------------- #

@dataclass
class CliContext:
    """Everything the commands need; the engine, presets and history are created on demand."""

    settings: AppSettings
    backends: BackendRegistry
    registry: ConverterRegistry
    settings_path: Path
    warnings: list[str] = field(default_factory=list)
    preset_store: PresetStore | None = None
    history_store: History | None = None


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


def _error(message: str) -> None:
    _err(t("cli.error", message=message))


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
        _error(warning)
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
# Session, options and output policy (shared by convert / pdf / self-test)
# --------------------------------------------------------------------------- #

def _preset_store(ctx: CliContext) -> PresetStore:
    """The preset store of this run (built once, validated against the loaded converters)."""
    if ctx.preset_store is None:
        from offconv.core.presets import PresetStore

        ctx.preset_store = PresetStore(ctx.registry, paths.presets_dir())
        for warning in ctx.preset_store.warnings:
            # Not an error for the user: a preset written for a newer converter simply loses that key.
            log.debug("preset: %s", warning)
    return ctx.preset_store


def _history_store(ctx: CliContext) -> History:
    if ctx.history_store is None:
        from offconv.core.history import History

        ctx.history_store = History(paths.history_db())
    return ctx.history_store


def _close_history(ctx: CliContext) -> None:
    if ctx.history_store is not None:
        ctx.history_store.close()
        ctx.history_store = None


def _open_session(ctx: CliContext, sink: Callable[[Any], None], *, record: bool = True) -> Session:
    """A full session around this context's settings/backends/registry (never touches settings.json).

    ``record=False`` keeps the batch out of the history: a ``--dry-run`` plan and the ``self-test``
    fixtures are not conversions the user asked for and must not show up under ``offconv history``.
    """
    from offconv.core.engine import ConversionEngine
    from offconv.core.session import Session

    paths.ensure_dirs()
    history = _history_store(ctx)
    presets = _preset_store(ctx)
    engine = ConversionEngine(ctx.registry, ctx.backends, ctx.settings, sink,
                              history=history if record else None)
    return Session(ctx.settings, ctx.backends, ctx.registry, presets, history, engine, ctx.settings_path)


def _discard_jobs(session: Session, snapshots: Sequence[JobSnapshot]) -> None:
    """Drop queued jobs before shutting down so they are never recorded as cancelled."""
    for snapshot in snapshots:
        try:
            session.engine.remove(snapshot.id)
        except Exception as exc:      # pragma: no cover - removal of a queued job cannot fail
            log.debug("cannot remove job %s: %s", snapshot.id, exc)


def _close_session(ctx: CliContext, session: Session) -> None:
    """Shut the engine down (removes the session temp folder) and close the history connection.

    Unlike :meth:`Session.close` this never writes ``settings.json``: a ``--workers`` override or a
    ``--force-basic`` probe pin must not leak into the user's stored settings.
    """
    try:
        session.engine.shutdown(wait=True)
    finally:
        _close_history(ctx)


def _prefer_basic(ctx: CliContext) -> None:
    """``--force-basic``: hide the Office COM backends so the Office-free route wins."""
    for backend_id in OFFICE_BACKENDS:
        ctx.backends.force(backend_id, False)


def parse_option_pairs(pairs: Sequence[str] | None) -> dict[str, str]:
    """``["dpi=150", "office_word.bookmarks=none"]`` -> ``{"dpi": "150", ...}`` (values stay strings).

    The engine places a plain key on the converter of the route that declares it and honours the
    ``converter_id.key`` form when the key is ambiguous; the schema coerces the string afterwards.
    """
    options: dict[str, str] = {}
    for item in pairs or ():
        key, sep, value = str(item).partition("=")
        key = key.strip()
        if not sep or not key:
            raise ValueError(t("cli.opt.bad_pair", value=item))
        options[key] = value
    return options


def _output_policy(ctx: CliContext, args: argparse.Namespace) -> OutputPolicy:
    """The settings' policy with the ``--out-dir`` / ``--same-dir`` / ``--subdir`` group applied."""
    policy = ctx.settings.output
    if getattr(args, "out_dir", None):
        policy = policy.with_overrides(mode=OutputMode.FIXED_DIR, base_dir=Path(args.out_dir))
    elif getattr(args, "same_dir", False):
        policy = policy.with_overrides(mode=OutputMode.SAME_DIR, base_dir=None)
    elif getattr(args, "subdir", None):
        policy = policy.with_overrides(mode=OutputMode.SUBDIR, subdir_name=str(args.subdir))
    if getattr(args, "template", None):
        policy = policy.with_overrides(template=str(args.template))
    if getattr(args, "on_exists", None):
        policy = policy.with_overrides(collision=Collision(args.on_exists))
    return policy


def _option_problems(snapshots: Sequence[JobSnapshot]) -> list[str]:
    """Turn the engine's ``opt:`` job warnings into user-facing ``-o`` errors.

    A bad *value* is always an error.  An unknown *key* is only an error when no job of the batch
    accepted it, so ``-o layout=slides`` on a mixed pptx/docx batch still runs the pptx files.
    """
    routed = [s for s in snapshots if s.options]
    if not routed:
        return []
    problems: list[str] = []
    unknown: dict[str, int] = {}
    for snapshot in routed:
        for warning in snapshot.warnings:
            if warning.startswith("opt:unknown:"):
                key = warning.split(":", 2)[2]
                unknown[key] = unknown.get(key, 0) + 1
            elif warning.startswith("opt:"):
                _, converter, detail = warning.split(":", 2)
                # The engine's warning ends with "; using default X" because the engine would fall
                # back; the CLI refuses to run instead, so that promise must not be repeated here.
                problems.append(t("cli.opt.invalid", converter=converter,
                                  detail=options_mod.reason_of(detail)))
    problems.extend(t("cli.opt.unknown", option=name)
                    for name, count in unknown.items() if count == len(routed))
    return list(dict.fromkeys(problems))


def _exit_code_for(snapshots: Sequence[JobSnapshot]) -> int:
    """0 when every job is DONE, 3 when nothing could run for lack of a backend, else 1."""
    bad = [s for s in snapshots if s.state is not JobState.DONE]
    if not bad:
        return EXIT_OK
    if len(bad) == len(snapshots) and all(s.error is not None and s.error.kind == "backend_missing" for s in bad):
        return EXIT_BACKEND_MISSING
    return EXIT_FAILED


def _plan_payload(snapshot: JobSnapshot) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event": "plan",
        "job": snapshot.id,
        "name": snapshot.display_name,
        "inputs": [str(p) for p in snapshot.inputs],
        "source": snapshot.source_format,
        "target": snapshot.target,
        "op": snapshot.op,
        "route": snapshot.route_text,
        "outputs": [str(p) for p in snapshot.planned_outputs],
        "state": snapshot.state.value,
        "options": snapshot.options,
    }
    if snapshot.error is not None:
        payload["error"] = snapshot.error.to_dict()
    return payload


def _render_plan(snapshots: Sequence[JobSnapshot], *, as_json: bool, quiet: bool, stream: Any) -> int:
    """``--dry-run``: print the resolved route and the planned output of every input."""
    planned = [s for s in snapshots if s.state is not JobState.SKIPPED]
    skipped = [s for s in snapshots if s.state is JobState.SKIPPED]
    if as_json:
        sink = render.JsonSink(stream)
        for snapshot in snapshots:
            sink.emit(_plan_payload(snapshot))
        sink.emit({"event": "batch_done", "dry_run": True, "done": 0, "failed": 0, "cancelled": 0,
                   "skipped": len(skipped), "planned": len(planned), "jobs": [s.id for s in snapshots]})
    elif not quiet:
        lines = [t("cli.convert.dry_run")]
        for snapshot in snapshots:
            lines.append("  " + snapshot.display_name)
            if snapshot.state is JobState.SKIPPED:
                lines.append("    " + t("cli.convert.plan_skip", reason=snapshot.message or "-"))
                continue
            lines.append("    " + t("cli.convert.plan_route", route=snapshot.route_text))
            for out in snapshot.planned_outputs:
                lines.append("    " + t("cli.convert.plan_output", output=str(out)))
        lines.append(t("cli.convert.plan_summary", planned=len(planned), skipped=len(skipped)))
        render.print_lines(lines, stream)
    return EXIT_FAILED if skipped else EXIT_OK


def _cancel_batch(session: Session, sink: Any) -> int:
    """Ctrl+C: cancel every job, let the lanes unwind, then report 130 (temp files go with shutdown)."""
    _err(t("cli.convert.cancelling"))
    try:
        session.engine.cancel(None, force=True)
        sink.wait(30.0)
    except Exception as exc:      # cancelling must never raise on top of the interrupt
        log.debug("cancel failed: %s", exc)
    _err(t("cli.interrupted"))
    return EXIT_INTERRUPTED


def _run_batch(ctx: CliContext, inputs: Sequence[Path], target: str, *, op: str | None = None,
               preset: Preset | None = None, options: dict[str, Any] | None = None,
               policy: OutputPolicy | None = None, combine: bool = False, recursive: bool = True,
               as_json: bool = False, quiet: bool = False, workers: int | None = None,
               force_basic: bool = False, dry_run: bool = False, stream: Any = None) -> int:
    """Submit one batch, render it and return the Section 7 exit code."""
    if force_basic:
        _prefer_basic(ctx)
    if workers and workers > 0:
        ctx.settings.cpu_workers = int(workers)
        ctx.settings.media_workers = max(1, min(int(workers), ctx.settings.media_workers or int(workers)))
    out = stream if stream is not None else sys.stdout
    reporter: Any = render.JsonSink(out) if as_json else render.TextSink(out, quiet=quiet)
    sink: Callable[[Any], None] = (lambda event: None) if dry_run else reporter
    session = _open_session(ctx, sink, record=not dry_run)
    try:
        snapshots = session.engine.submit([Path(p) for p in inputs], target, op=op, options=options,
                                          output_policy=policy, preset=preset, recurse=recursive,
                                          combine=combine)
        problems = _option_problems(snapshots)
        if problems:
            for problem in problems:
                _error(problem)
            _discard_jobs(session, snapshots)
            return EXIT_USAGE
        if dry_run:
            code = _render_plan(snapshots, as_json=as_json, quiet=quiet, stream=out)
            _discard_jobs(session, snapshots)
            return code
        session.engine.start()
        deadline = time.monotonic() + BATCH_TIMEOUT_S
        try:
            while not reporter.wait(WAIT_TICK_S):
                if time.monotonic() > deadline:      # pragma: no cover - watchdogs fire long before
                    break
        except KeyboardInterrupt:
            return _cancel_batch(session, reporter)
        final = [session.engine.get(s.id) or s for s in snapshots]
        return _exit_code_for(final)
    finally:
        _close_session(ctx, session)


# --------------------------------------------------------------------------- #
# convert
# --------------------------------------------------------------------------- #

def cmd_convert(args: argparse.Namespace, ctx: CliContext) -> int:
    """``convert <input>... --to FORMAT`` - the headline command (Section 7)."""
    preset = None
    if args.preset:
        preset = _preset_store(ctx).get(args.preset)
        if preset is None:
            _error(t("cli.preset.unknown", id=args.preset))
            return EXIT_USAGE
    wanted = args.target or (preset.target if preset else "")
    if not wanted:
        _error(t("cli.convert.no_target"))
        return EXIT_USAGE
    target = _format_id(wanted)
    if target is None:
        return _unknown_format(wanted)
    try:
        options = parse_option_pairs(args.options)
    except ValueError as exc:
        _error(str(exc))
        return EXIT_USAGE
    recursive = ctx.settings.recurse_folders if args.recursive is None else bool(args.recursive)
    return _run_batch(ctx, args.inputs, target, op=args.op or None, preset=preset, options=options,
                      policy=_output_policy(ctx, args), combine=bool(args.combine), recursive=recursive,
                      as_json=bool(args.json), quiet=bool(args.quiet), workers=args.workers,
                      force_basic=bool(args.force_basic), dry_run=bool(args.dry_run))


# --------------------------------------------------------------------------- #
# presets
# --------------------------------------------------------------------------- #

def _preset_rows(store: PresetStore) -> list[list[str]]:
    rows: list[list[str]] = []
    for preset in store.all():
        kind = t("cli.preset.builtin") if preset.builtin else t("cli.preset.user")
        rows.append([preset.id, preset.display_name(), preset.target, preset.op or "-",
                     ", ".join(preset.categories) or "*", kind])
    return rows


def cmd_presets(args: argparse.Namespace, ctx: CliContext) -> int:
    """``presets list|show|export|import|delete``."""
    store = _preset_store(ctx)
    action = getattr(args, "action", None) or "list"

    if action == "list":
        rows = _preset_rows(store)
        if not rows:
            _out(t("cli.preset.none"))
            return EXIT_OK
        headers = [t("cli.preset.col_id"), t("cli.preset.col_name"), t("cli.formats.col_target"),
                   t("cli.formats.col_op"), t("cli.preset.col_categories"), t("cli.preset.col_kind")]
        _out(render.table(rows, headers))
        return EXIT_OK

    if action == "import":
        from offconv.core.presets import PresetError

        path = Path(args.file)
        try:
            preset = store.import_json(path)
        except (OSError, ValueError, PresetError) as exc:
            _error(t("cli.preset.import_failed", path=str(path), message=str(exc)))
            return EXIT_USAGE
        _out(t("cli.preset.imported", id=preset.id, path=str(store.user_dir / f"{preset.id}.json")))
        return EXIT_OK

    preset = store.get(args.id)
    if preset is None:
        _error(t("cli.preset.unknown", id=args.id))
        return EXIT_USAGE

    if action == "show":
        _out(t("cli.preset.header", id=preset.id, name=preset.display_name()))
        rows = [
            [t("cli.formats.col_target"), preset.target],
            [t("cli.formats.col_op"), preset.op or "-"],
            [t("cli.preset.col_categories"), ", ".join(preset.categories) or "*"],
            [t("cli.preset.combine"), "yes" if preset.combine else "no"],
            [t("cli.preset.col_kind"), t("cli.preset.builtin") if preset.builtin else t("cli.preset.user")],
        ]
        _out(_indent(render.table(rows)))
        _out(t("cli.preset.options"))
        if not preset.options:
            _out("  -")
        for converter_id, values in sorted(preset.options.items()):
            _out(f"  {converter_id}: {json.dumps(values, ensure_ascii=False, sort_keys=True)}")
        return EXIT_OK

    if action == "export":
        path = Path(args.file)
        path.parent.mkdir(parents=True, exist_ok=True)
        store.export_json(preset.id, path)
        _out(t("cli.preset.exported", id=preset.id, path=str(path)))
        return EXIT_OK

    if action == "delete":
        if store.delete(preset.id):
            _out(t("cli.preset.deleted", id=preset.id))
            return EXIT_OK
        _error(t("cli.preset.not_user", id=preset.id))
        return EXIT_FAILED

    _error(t("cli.preset.unknown_action", action=action))
    return EXIT_USAGE


# --------------------------------------------------------------------------- #
# history
# --------------------------------------------------------------------------- #

def _history_rows(rows: Sequence[dict[str, Any]]) -> list[list[str]]:
    table: list[list[str]] = []
    for row in rows:
        when = row.get("finished_at") or row.get("queued_at") or 0
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(when))) if when else "-"
        inputs = [Path(p).name for p in row.get("inputs") or []]
        outputs = [Path(p).name for p in row.get("outputs") or []]
        name = inputs[0] if inputs else "-"
        if len(inputs) > 1:
            name = f"{name} (+{len(inputs) - 1})"
        produced = outputs[0] if outputs else "-"
        if len(outputs) > 1:
            produced = f"{produced} (+{len(outputs) - 1})"
        duration = row.get("duration")
        table.append([stamp, str(row.get("status") or "-"), name, str(row.get("target") or "-"), produced,
                      render.human_duration(duration) if duration else "-"])
    return table


def cmd_history(args: argparse.Namespace, ctx: CliContext) -> int:
    """``history [--limit N] [--query TEXT] [--json] | history clear``."""
    history = _history_store(ctx)
    try:
        if args.action == "clear":
            removed = history.count()
            history.clear()
            _out(t("cli.history.cleared", count=removed))
            return EXIT_OK
        rows = history.recent(limit=max(1, int(args.limit or 50)), query=args.query or None)
        if args.json:
            _out(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
            return EXIT_OK
        if not rows:
            _out(t("cli.history.none"))
            return EXIT_OK
        headers = [t("cli.history.col_when"), t("cli.history.col_status"), t("cli.history.col_input"),
                   t("cli.formats.col_target"), t("cli.history.col_output"), t("cli.history.col_duration")]
        _out(render.table(_history_rows(rows), headers))
        return EXIT_OK
    finally:
        _close_history(ctx)


# --------------------------------------------------------------------------- #
# pdf shortcuts
# --------------------------------------------------------------------------- #

def _pdf_request(args: argparse.Namespace) -> tuple[str, str | None, dict[str, Any]] | None:
    """``(target, op, options)`` for a ``pdf`` sub-action, or ``None`` when the format is unknown."""
    action = args.action
    if action == "merge":
        return ("pdf", "merge", {})
    if action == "split":
        options: dict[str, Any] = {}
        if args.every:
            options.update({"split_mode": "every", "every": int(args.every)})
        elif args.pages:
            options.update({"split_mode": "ranges", "pages": args.pages})
        else:
            options["split_mode"] = "pages"
        return ("pdf", "split", options)
    if action == "rotate":
        options = {"angle": int(args.angle)}
        if args.pages:
            options["pages"] = args.pages
        return ("pdf", "rotate", options)
    if action == "compress":
        return ("pdf", "compress", {"level": args.level} if args.level else {})
    if action == "protect":
        options = {"user_password": args.user_password}
        if args.owner_password:
            options["owner_password"] = args.owner_password
        return ("pdf", "protect", options)
    if action == "unlock":
        return ("pdf", "unlock", {"password": args.password})
    if action == "to-images":
        target = _format_id(args.image_format)
        if target is None:
            return None
        return (target, None, {"dpi": int(args.dpi)})
    if action == "to-text":
        return ("txt", None, {})
    return ("pdf", None, {})


def cmd_pdf(args: argparse.Namespace, ctx: CliContext) -> int:
    """``pdf merge|split|rotate|compress|protect|unlock|to-images|to-text`` (thin fronts over the ops)."""
    action = getattr(args, "action", None)
    if not action:
        _error(t("cli.pdf.no_action"))
        return EXIT_USAGE
    request = _pdf_request(args)
    if request is None:
        return _unknown_format(args.image_format)
    target, op, options = request

    if action == "merge":
        output = Path(args.output)
        directory = output.parent if str(output.parent) not in ("", ".") else Path.cwd()
        # ``merge`` is MANY_TO_ONE, so the name comes from ``combine_template``; ``template`` is set
        # as well so that a single input (which the engine routes ONE_TO_ONE) lands on the same name.
        name = F.strip_known_suffix(output.name)
        policy = ctx.settings.output.with_overrides(mode=OutputMode.FIXED_DIR, base_dir=directory,
                                                    template=name, combine_template=name)
        return _run_batch(ctx, [Path(p) for p in args.inputs], target, op=op, options=options,
                          policy=policy, combine=True)
    return _run_batch(ctx, [Path(args.input)], target, op=op, options=options,
                      policy=_pdf_policy(ctx, args, op))


#: Default name suffix per same-format PDF op, so ``compress nlp.pdf`` writes ``nlp_compressed.pdf``
#: next to the input instead of colliding with it and becoming ``nlp (1).pdf``.
PDF_OP_TEMPLATES = {
    "compress": "{stem}_compressed",
    "rotate": "{stem}_rotated",
    "protect": "{stem}_protected",
    "unlock": "{stem}_unlocked",
    "pages": "{stem}_pages",
}


def _pdf_policy(ctx: CliContext, args: argparse.Namespace, op: str | None) -> OutputPolicy:
    """Output policy for a single-input ``pdf`` action: ``-o`` wins, then the shared flags."""
    output = getattr(args, "output", None)
    if output is not None:
        output = Path(output)
        directory = output.parent if str(output.parent) not in ("", ".") else Path.cwd()
        return ctx.settings.output.with_overrides(mode=OutputMode.FIXED_DIR, base_dir=directory,
                                                  template=F.strip_known_suffix(output.name))
    policy = _output_policy(ctx, args)
    # Only default the template when the user did not ask for one and the result would otherwise
    # land on its own input's name.
    if not getattr(args, "template", None) and op in PDF_OP_TEMPLATES:
        policy = policy.with_overrides(template=PDF_OP_TEMPLATES[op])
    return policy


# --------------------------------------------------------------------------- #
# shell integration
# --------------------------------------------------------------------------- #

def _integration_module() -> tuple[Any, str]:
    """``offconv.gui.integration`` (written by the GUI package), or ``(None, reason)``."""
    try:
        return importlib.import_module("offconv.gui.integration"), ""
    except Exception as exc:
        return None, str(exc)


def _shell_presets(ctx: CliContext) -> list[Preset]:
    """The pinned presets (``settings.pinned_presets``) the per-preset entries are made for."""
    try:
        return _preset_store(ctx).pinned(ctx.settings.pinned_presets)
    except Exception as exc:      # a broken preset folder must not block the shortcuts
        log.warning("pinned presets unavailable for the shell integration: %s", exc)
        return []


def _shell_items(args: argparse.Namespace) -> list[str]:
    """Integration item ids selected by the ``shell install`` flags (all of them by default)."""
    items = [item for flag, item in SHELL_FLAGS.items() if getattr(args, flag, False)]
    if getattr(args, "all", False) or not items:
        items = list(SHELL_ITEMS)
    return items


def _shell_uninstall(module: Any, *, dry_run: bool) -> int:
    """``shell uninstall``: undo exactly what ``integration.json`` records."""
    if dry_run:
        record = module.load_record(module.default_locations().record)
        entries = [*record.shortcuts, *(f"HKCU\\{key}" for key in record.keys)]
        if entries:
            _out(t("cli.shell.would_remove", count=len(entries)))
            for entry in entries:
                _out("  " + entry)
        else:
            _out(t("cli.shell.nothing_recorded"))
        _out(t("cli.shell.dry_run"))
        return EXIT_OK
    try:
        count = module.remove_all()
    except Exception as exc:
        _error(t("cli.shell.failed", message=str(exc)))
        log.exception("shell uninstall failed")
        return EXIT_FAILED
    _out(t("cli.shell.removed", count=count))
    return EXIT_OK


def cmd_shell(args: argparse.Namespace, ctx: CliContext) -> int:
    """``shell install|uninstall`` - per-user Explorer / Send To integration (Section 6.10).

    The registrations themselves live in ``offconv.gui.integration``; this command only selects the
    items, applies the Store-Python rule (``integration.blocked_items()``) and reports per item what
    was installed, skipped or failed.  ``--dry-run`` prints the plan and writes nothing.
    """
    action = getattr(args, "action", None)
    if not action:
        _error(t("cli.shell.no_action"))
        return EXIT_USAGE
    module, reason = _integration_module()
    if module is None:
        _error(t("cli.shell.unavailable", reason=reason))
        return EXIT_BACKEND_MISSING
    dry_run = bool(getattr(args, "dry_run", False))
    if action == "uninstall":
        return _shell_uninstall(module, dry_run=dry_run)

    items = _shell_items(args)
    refused = set(module.blocked_items())
    blocked = [item for item in items if item in refused]
    if blocked:
        _out(module.store_python_notice())
        _out(t("cli.shell.skipped", items=", ".join(module.item_label(item) for item in blocked)))
        items = [item for item in items if item not in refused]
    if not items:
        _out(t("cli.shell.nothing"))
        return EXIT_FAILED
    presets = _shell_presets(ctx)

    if dry_run:
        for item, targets in module.plan(items, presets=presets).items():
            _out(t("cli.shell.would_install", item=module.item_label(item)))
            for target in targets or [t("cli.shell.no_targets")]:
                _out("  " + target)
        _out(t("cli.shell.dry_run"))
        return EXIT_OK

    try:
        report = module.install(items, presets=presets)
    except Exception as exc:
        _error(t("cli.shell.failed", message=str(exc)))
        log.exception("shell install failed")
        return EXIT_FAILED
    for item in report.installed:
        _out(t("cli.shell.installed", item=module.item_label(item)))
    for item, why in report.refused.items():
        _out(t("cli.shell.refused", item=module.item_label(item), reason=why))
    for item, message in report.failed.items():
        _error(t("cli.shell.item_failed", item=module.item_label(item), message=message))
    _out(t("cli.shell.summary", installed=len(report.installed), refused=len(report.refused),
           failed=len(report.failed)))
    return EXIT_FAILED if report.failed else EXIT_OK


# --------------------------------------------------------------------------- #
# self-test
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class SelfTestCase:
    """One end-to-end check: generate *file*, convert it to *target* and verify the result."""

    id: str
    file: str
    source: str
    target: str
    make: Callable[[Path], Path]
    ops: tuple[str | None, ...] = (None,)
    options: dict[str, Any] = field(default_factory=dict)
    combine: bool = False
    quick: bool = False


def _write_text(text: str) -> Callable[[Path], Path]:
    def make(path: Path) -> Path:
        path.write_text(text, encoding="utf-8")
        return path
    return make


def _make_png(path: Path) -> Path:
    from PIL import Image

    Image.new("RGB", (64, 48), (200, 60, 30)).save(paths.fs_path(path))
    return path


def _make_pdf(path: Path) -> Path:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 96), "Offline Converter self test", fontsize=14)
    try:
        doc.save(paths.fs_path(path))
    finally:
        doc.close()
    return path


def _make_wav(path: Path) -> Path:
    import math
    import struct
    import wave

    rate = 8000
    frames = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
                      for i in range(rate))
    with wave.open(paths.fs_path(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames)
    return path


SELF_TEST_CASES: tuple[SelfTestCase, ...] = (
    SelfTestCase("pillow", "selftest.png", "png", "jpg", _make_png, quick=True),
    SelfTestCase("pymupdf", "selftest_text.pdf", "pdf", "txt", _make_pdf, quick=True),
    SelfTestCase("markup", "selftest.md", "md", "html",
                 _write_text("# Self test\n\nOffline Converter, **markdown** -> html.\n"), quick=True),
    SelfTestCase("data-tree", "selftest.json", "json", "yaml",
                 _write_text('{"app": "offconv", "ok": true, "sayi": 42}\n'), quick=True),
    SelfTestCase("pdf-render", "selftest_image.pdf", "pdf", "png", _make_pdf, options={"dpi": 96}),
    SelfTestCase("data-tabular", "selftest.csv", "csv", "xlsx",
                 _write_text("ad,puan\nAyse,90\nMehmet,85\n")),
    SelfTestCase("subtitles", "selftest.srt", "srt", "vtt",
                 _write_text("1\n00:00:01,000 --> 00:00:03,000\nOffline Converter\n\n")),
    SelfTestCase("archive", "selftest_archive.txt", "txt", "zip",
                 _write_text("offline converter self test\n"), ops=(None, "compress"), combine=True),
    SelfTestCase("ffmpeg", "selftest.wav", "wav", "mp3", _make_wav),
)


def _selftest_route(ctx: CliContext, case: SelfTestCase) -> tuple[str | None, Route] | None:
    for op in case.ops:
        route = ctx.registry.resolve(case.source, case.target, op=op)
        if route is not None:
            return (op, route)
    return None


def cmd_self_test(args: argparse.Namespace, ctx: CliContext) -> int:
    """``self-test [--quick] [--out DIR]`` - generate inputs offline and run one conversion per library."""
    keep = bool(args.out)
    root = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="offconv-selftest-"))
    sources = root / "input"
    results = root / "output"
    sources.mkdir(parents=True, exist_ok=True)
    results.mkdir(parents=True, exist_ok=True)
    cases = [c for c in SELF_TEST_CASES if c.quick or not args.quick]
    policy = ctx.settings.output.with_overrides(mode=OutputMode.FIXED_DIR, base_dir=results,
                                                collision=Collision.OVERWRITE)
    reporter = render.TextSink(sys.stdout, quiet=True)
    session = _open_session(ctx, reporter, record=False)
    rows: list[list[str]] = []
    jobs: dict[str, SelfTestCase] = {}
    routes: dict[str, str] = {}
    try:
        for case in cases:
            resolved = _selftest_route(ctx, case)
            if resolved is None:
                rows.append([case.id, "-", t("cli.selftest.skip"), t("cli.selftest.no_route"), "-"])
                continue
            op, route = resolved
            try:
                source = case.make(sources / case.file)
            except Exception as exc:
                rows.append([case.id, route.describe(), t("cli.selftest.fail"), str(exc), "-"])
                continue
            snapshots = session.engine.submit([source], case.target, op=op, options=dict(case.options),
                                              output_policy=policy, combine=case.combine)
            for snapshot in snapshots:
                jobs[snapshot.id] = case
                routes[snapshot.id] = route.describe()
        if jobs:
            session.engine.start()
            reporter.wait(BATCH_TIMEOUT_S)
            for job_id, case in jobs.items():
                snapshot = session.engine.get(job_id)
                rows.append(_selftest_row(case, routes[job_id], snapshot))
    finally:
        _close_session(ctx, session)
        if not keep:
            shutil.rmtree(paths.fs_path(root), ignore_errors=True)

    headers = [t("cli.selftest.col_case"), t("cli.formats.col_route"), t("cli.selftest.col_result"),
               t("cli.selftest.col_detail"), t("cli.selftest.col_time")]
    _out(t("cli.selftest.title"))
    _out(_indent(render.table(rows, headers)))
    failed = sum(1 for row in rows if row[2] == t("cli.selftest.fail"))
    skipped = sum(1 for row in rows if row[2] == t("cli.selftest.skip"))
    _out(t("cli.selftest.summary", passed=len(rows) - failed - skipped, failed=failed, skipped=skipped))
    if keep:
        _out(t("cli.selftest.folder", path=str(root)))
    return EXIT_FAILED if failed else EXIT_OK


def _selftest_row(case: SelfTestCase, route: str, snapshot: JobSnapshot | None) -> list[str]:
    if snapshot is None:                                  # pragma: no cover - the engine keeps every job
        return [case.id, route, t("cli.selftest.fail"), "-", "-"]
    elapsed = render.human_duration(snapshot.elapsed)
    if snapshot.state is JobState.DONE:
        names = ", ".join(Path(p).name for p in snapshot.outputs) or "-"
        return [case.id, route, t("cli.selftest.pass"), names, elapsed]
    detail = snapshot.error.message if snapshot.error else (snapshot.message or "-")
    return [case.id, route, t("cli.selftest.fail"), detail, elapsed]


# --------------------------------------------------------------------------- #
# gui
# --------------------------------------------------------------------------- #

def cmd_gui(args: argparse.Namespace, ctx: CliContext) -> int:
    """``gui [files...]`` - hands over to ``offconv.gui.app.main`` (lazy import: PySide6 stays optional)."""
    try:
        module = importlib.import_module("offconv.gui.app")
    except Exception as exc:
        if importlib.util.find_spec("PySide6") is None:
            _error(t("cli.gui.unavailable", reason=t("cli.gui.needs_pyside")))
        else:
            _error(t("cli.gui.unavailable", reason=str(exc)))
        return EXIT_USAGE
    entry = getattr(module, "main", None)
    if not callable(entry):
        _error(t("cli.gui.unavailable", reason=t("cli.gui.needs_entry")))
        return EXIT_USAGE
    argv = [str(f) for f in args.files]
    if args.preset:
        argv += ["--preset", str(args.preset)]
    if args.target:
        argv += ["--to", str(args.target)]
    if args.start:
        argv += ["--start"]
    return int(entry(argv) or EXIT_OK)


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


def _add_pdf_output_args(parser: argparse.ArgumentParser, *, single_file: bool) -> None:
    """The output-location group every ``pdf`` action shares with ``convert``.

    Without it the result can only land next to the input, where the collision policy renames it
    to ``name (1).pdf`` - accurate but useless when the whole point was to compress or rotate.
    *single_file* actions additionally accept ``-o FILE`` as a shorthand for a directory plus a
    name.
    """
    if single_file:
        parser.add_argument("-o", dest="output", type=Path, metavar="FILE",
                            help="write to this exact file (implies its directory and name)")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--out-dir", dest="out_dir", type=Path, metavar="DIR")
    where.add_argument("--same-dir", dest="same_dir", action="store_true")
    where.add_argument("--subdir", dest="subdir", metavar="NAME")
    parser.add_argument("--template", dest="template", metavar="TEMPLATE")
    parser.add_argument("--on-exists", dest="on_exists", choices=COLLISION_CHOICES)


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
    _add_pdf_output_args(split, single_file=False)
    rotate = actions.add_parser("rotate")
    rotate.add_argument("input", type=Path)
    rotate.add_argument("--angle", type=int, choices=(90, 180, 270), required=True)
    rotate.add_argument("--pages", metavar="RANGES")
    _add_pdf_output_args(rotate, single_file=True)
    compress = actions.add_parser("compress")
    compress.add_argument("input", type=Path)
    compress.add_argument("--level", choices=("email", "screen", "ebook", "print", "lossless"))
    _add_pdf_output_args(compress, single_file=True)
    protect = actions.add_parser("protect")
    protect.add_argument("input", type=Path)
    protect.add_argument("--user", dest="user_password", required=True)
    protect.add_argument("--owner", dest="owner_password")
    _add_pdf_output_args(protect, single_file=True)
    unlock = actions.add_parser("unlock")
    unlock.add_argument("input", type=Path)
    unlock.add_argument("--password", required=True)
    _add_pdf_output_args(unlock, single_file=True)
    to_images = actions.add_parser("to-images")
    to_images.add_argument("input", type=Path)
    to_images.add_argument("--dpi", type=int, default=150)
    to_images.add_argument("--format", dest="image_format", default="png")
    _add_pdf_output_args(to_images, single_file=False)
    to_text = actions.add_parser("to-text")
    to_text.add_argument("input", type=Path)
    _add_pdf_output_args(to_text, single_file=True)
    parser.set_defaults(handler=cmd_pdf)


def _add_shell(sub: Any) -> None:
    parser = sub.add_parser("shell", help="Explorer / Send To integration (per user)")
    actions = parser.add_subparsers(dest="action")
    install = actions.add_parser("install", help="install shortcuts / Explorer entries (all by default)")
    install.add_argument("--start-menu", dest="start_menu", action="store_true")
    install.add_argument("--desktop", dest="desktop", action="store_true")
    install.add_argument("--sendto", "--send-to", dest="sendto", action="store_true")
    install.add_argument("--preset-send-to", dest="preset_send_to", action="store_true",
                         help="one Send To entry per pinned preset")
    install.add_argument("--context-menu", dest="context_menu", action="store_true")
    install.add_argument("--app-paths", dest="app_paths", action="store_true")
    install.add_argument("--all", dest="all", action="store_true")
    install.add_argument("--dry-run", dest="dry_run", action="store_true",
                         help="print what would be installed, write nothing")
    uninstall = actions.add_parser("uninstall", help="remove everything integration.json records")
    uninstall.add_argument("--dry-run", dest="dry_run", action="store_true",
                           help="print what would be removed, write nothing")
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
    """The complete Section 7 parser."""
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


def _is_tty(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):    # no isatty, or a closed stream
        return False


def _harden_console(*streams: Any) -> None:
    """Make the standard streams safe for Turkish text and odd characters.

    * Redirected or piped output (``offconv doctor > out.txt``, ``| less`` in Git Bash) would be
      written in the ANSI code page (cp1254 on a Turkish system), which turns ``ö ş ğ ı`` into
      mojibake for every UTF-8 reader.  Such a stream is switched to UTF-8 - unless the user chose
      an encoding explicitly with ``PYTHONIOENCODING``.  A real console is left alone: Python
      already writes to it through the wide-character console API.
    * Never let an unencodable character kill a command: a cp1254 console cannot encode ``->``
      arrows, ``…`` or emoji, which appear in preset names, route descriptions and file names.
      Replacing them beats a ``UnicodeEncodeError`` in the middle of a batch.

    *streams* defaults to ``sys.stdout`` and ``sys.stderr``; either may be ``None`` in the windowed
    (pythonw) build, which is skipped.
    """
    explicit = bool(os.environ.get("PYTHONIOENCODING"))
    for stream in streams or (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        kwargs: dict[str, str] = {"errors": "replace"}
        if not explicit and not _is_tty(stream):
            kwargs["encoding"] = "utf-8"
        try:
            reconfigure(**kwargs)
        except (ValueError, OSError, LookupError):   # pragma: no cover - a closed or exotic stream
            continue


def main(argv: Sequence[str] | None = None, *, context: CliContext | None = None) -> int:
    """Entry point of the ``offconv`` console script and of ``python -m offconv.cli``."""
    _harden_console()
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
        # Without this the root logger's "last resort" handler dumps warnings and tracebacks over
        # the command output; with it everything lands in the rotating log file instead.
        applog.setup_logging(ctx.settings.log_level, paths.logs_dir())
    except Exception as exc:      # a read-only log folder must not stop a command
        log.debug("logging not configured: %s", exc)
    try:
        return int(handler(args, ctx))
    except KeyboardInterrupt:
        _err(t("cli.interrupted"))
        return EXIT_INTERRUPTED
    except Exception as exc:
        from offconv.core.errors import ConversionError, map_exception

        error = exc if isinstance(exc, ConversionError) else map_exception(exc)
        _error(error.message)
        if error.hint:
            _err("  " + error.hint)
        log.exception("command %s failed", getattr(args, "command", "?"))
        return EXIT_BACKEND_MISSING if error.kind == "backend_missing" else EXIT_FAILED
    finally:
        _close_history(ctx)


if __name__ == "__main__":      # pragma: no cover - `python -m offconv.cli.main`
    sys.exit(main())
