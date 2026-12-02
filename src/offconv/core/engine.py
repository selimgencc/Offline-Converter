"""The conversion engine: submit / schedule / run / commit / verify / cancel (Sections 4.6 and 4.7).

Threads:

* callers (GUI main thread, CLI) mutate the queue through the public methods;
* one scheduler thread dispatches step units to lanes;
* lane threads run converters; every job mutation happens under ``_lock``;
* ``threading.Timer`` watchdogs trip the cancel token of an overdue step.

Events are delivered to the ``sink`` callable from whichever thread produced them;
sinks must be cheap and thread-safe (a ``queue.Queue.put`` in the GUI bridge).
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from offconv import log as applog
from offconv import paths
from offconv.core import companions as side
from offconv.core import errors, naming, sniff
from offconv.core import formats as F
from offconv.core.backends import BackendRegistry
from offconv.core.converter import Arity, ConvertContext, Converter, ConvertResult
from offconv.core.errors import Cancelled, ConversionError
from offconv.core.formats import FOLDER, Category
from offconv.core.jobs import (
    ACTIVE_STATES,
    PENDING_STATES,
    Job,
    JobEvent,
    JobSnapshot,
    JobState,
    StepUnit,
    new_job_id,
)
from offconv.core.lanes import Lane, StaLane, build_lanes
from offconv.core.naming import OutputPlan, OutputPolicy, PlanContext
from offconv.core.presets import Preset
from offconv.core.registry import ConverterRegistry
from offconv.core.routes import Route
from offconv.core.settings import AppSettings
from offconv.core.verify import verify_output
from offconv.i18n import t

log = logging.getLogger("offconv.engine")

Sink = Callable[[JobEvent], None]
LANE_LABEL_KEYS = {
    "office.word": "lane.office.word",
    "office.powerpoint": "lane.office.powerpoint",
    "office.excel": "lane.office.excel",
    "cpu": "lane.cpu",
    "media": "lane.media",
    "io": "lane.io",
}
PROGRESS_INTERVAL = 0.1
MAX_AUTO_ATTEMPTS = 2


def sweep_stale_temps(directories: Iterable[Path], max_age_s: float = 24 * 3600) -> int:
    """Delete ``*.offconv-tmp-*`` leftovers older than *max_age_s* in *directories*."""
    removed = 0
    now = time.time()
    for directory in directories:
        for entry in naming.find_temp_paths(Path(directory)):
            try:
                if now - entry.stat().st_mtime < max_age_s:
                    continue
                _remove_path(entry)
                removed += 1
            except OSError:
                continue
    return removed


def _remove_path(path: Path) -> None:
    target = paths.fs_path(path)
    if path.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    else:
        Path(target).unlink(missing_ok=True)


class _BatchStats:
    """Moving-average throughput per lane for the ETA (last 10 finished jobs)."""

    def __init__(self) -> None:
        self.samples: dict[str, deque[tuple[float, float]]] = {}

    def add(self, lane: str, weight: float, seconds: float) -> None:
        if seconds <= 0:
            return
        self.samples.setdefault(lane, deque(maxlen=10)).append((weight, seconds))

    def throughput(self, lane: str) -> float | None:
        samples = self.samples.get(lane)
        if not samples:
            return None
        weight = sum(w for w, _ in samples)
        seconds = sum(s for _, s in samples)
        return weight / seconds if seconds > 0 else None


class ConversionEngine:
    """Queue + scheduler; see the module docstring for the threading model."""

    def __init__(self, registry: ConverterRegistry, backends: BackendRegistry, settings: AppSettings, sink: Sink,
                 *, history: Any | None = None, lanes: dict[str, Lane] | None = None,
                 session_tmp: Path | None = None) -> None:
        self.registry = registry
        self.backends = backends
        self.settings = settings
        self.sink = sink
        self.history = history
        self.lanes: dict[str, Lane] = lanes if lanes is not None else build_lanes(
            settings.cpu_workers, settings.media_workers)
        self.session_tmp = session_tmp if session_tmp is not None else paths.new_session_temp()
        self.session_tmp.mkdir(parents=True, exist_ok=True)

        self._jobs: dict[str, Job] = {}
        self._seq = 0
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._ready: set[str] = set()
        self._dispatch_enabled = False
        self._paused = False
        self._closed = False
        self._shutdown_event = threading.Event()
        self._batch_active = False
        self._batch_ids: set[str] = set()
        self._reported: set[str] = set()
        self._watchdogs: dict[str, threading.Timer] = {}
        self._idle_timers: dict[str, threading.Timer] = {}
        self._last_progress_emit: dict[str, float] = {}
        self._stats = _BatchStats()
        self._log_handler = applog.install_dispatcher(self._on_job_log)
        self._scheduler = threading.Thread(target=self._scheduler_loop, name="offconv-scheduler", daemon=True)
        self._scheduler.start()
        self._wire_office_lanes()
        try:
            dirs = list(history.output_dirs(50)) if history is not None else []
            if dirs:
                sweep_stale_temps(dirs)
        except Exception as exc:  # never fail construction because of a sweep problem
            log.debug("stale temp sweep failed: %s", exc)

    # ------------------------------------------------------------------ helpers
    def _wire_office_lanes(self) -> None:
        """Attach the Office lifecycle hooks to every ``office.*`` STA lane (Section 4.10).

        ``offconv.backends.office`` is imported lazily and never creates a COM object here: the
        instance is built on first ``ctx.office(...)`` call, reused for the batch and quit when the
        lane goes idle or the engine shuts down.  Lanes that already carry hooks (tests) are left alone.
        """
        pending = {name: lane for name, lane in self.lanes.items()
                   if name.startswith("office.") and lane.hooks.provider is None}
        if not pending:
            return
        try:
            from offconv.backends import office

            office.attach_lanes(pending, self.settings)
        except Exception as exc:      # a machine without Office must still get a working engine
            log.debug("Office lanes not wired: %s", exc)

    def _emit(self, kind: str, job: Job | None, payload: dict[str, Any] | None = None) -> None:
        snapshot = job.snapshot() if job is not None else None
        event = JobEvent(kind, job.id if job else None, snapshot, payload or {})  # type: ignore[arg-type]
        try:
            self.sink(event)
        except Exception:  # a broken sink must never stop the engine
            log.exception("event sink failed")

    def _set_state(self, job: Job, state: JobState, message: str = "", *, emit: bool = True) -> None:
        with self._lock:
            job.state = state
            job.message = message
            if state in ACTIVE_STATES and job.started_at is None:
                job.started_at = time.time()
            if state.terminal:
                job.finished_at = time.time()
                self._ready.discard(job.id)
        if emit:
            self._emit("state", job, {"state": state.value, "message": message})
        if state.terminal:
            self._after_terminal(job)

    def _after_terminal(self, job: Job) -> None:
        if job.state is JobState.DONE and job.started_at and job.finished_at:
            self._stats.add(job.lane, job.estimate, job.finished_at - job.started_at)
        if self.history is not None and job.state in (JobState.DONE, JobState.FAILED, JobState.CANCELLED):
            try:
                self.history.add(job.snapshot())
            except Exception as exc:
                log.warning("history write failed: %s", exc)
        remove_after = False
        with self._cv:
            if job.remove_when_done:
                remove_after = True
            self._cv.notify_all()
        if remove_after:
            self.remove(job.id)
        self._check_batch_done()

    def _on_job_log(self, job_id: str, level: int, line: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.log_lines.append(line)
        self._emit("log", job, {"line": line, "level": logging.getLevelName(level)})

    def _lane_for(self, name: str) -> Lane:
        lane = self.lanes.get(name)
        if lane is None:
            lane = self.lanes.get("cpu")
        if lane is None:
            raise RuntimeError(f"no lane {name!r} configured")
        return lane

    @staticmethod
    def _lane_label(name: str) -> str:
        return t(LANE_LABEL_KEYS.get(name, "lane.cpu"))

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _reserved_outputs(self, exclude: str | None = None) -> set[Path]:
        reserved: set[Path] = set()
        for job in self._jobs.values():
            if job.id == exclude or job.state in (JobState.CANCELLED, JobState.SKIPPED, JobState.FAILED):
                continue
            reserved.update(job.planned_outputs)
            reserved.update(job.outputs)
        return reserved

    # ------------------------------------------------------------------ submit
    def submit(self, inputs: list[Path], target: str | None, *, op: str | None = None,
               options: dict | None = None, output_policy: OutputPolicy | None = None,
               preset: Preset | None = None, recurse: bool = True, combine: bool = False) -> list[JobSnapshot]:
        """Expand folders, sniff, resolve a route per file and queue jobs (SKIPPED ones carry the reason)."""
        if self._closed:
            raise RuntimeError("engine is shut down")
        if preset is not None:
            target = target or preset.target
            if op is None:
                op = preset.op
            combine = combine or preset.combine
            if output_policy is None and preset.output is not None:
                output_policy = preset.output
        if not target:
            raise ValueError("a target format is required")
        target = F.normalize_id(target) or target.lower()
        policy = output_policy or self.settings.output
        expanded = self._expand_inputs([Path(p) for p in inputs], recurse)
        snapshots: list[JobSnapshot] = []
        if combine and len(expanded) >= 1:
            jobs = self._build_combined(expanded, target, op, options, policy, preset)
        else:
            jobs = [self._build_job([p], [root], target, op, options, policy, preset) for p, root in expanded]
        for job in jobs:
            with self._cv:
                self._jobs[job.id] = job
                if job.state is JobState.QUEUED:
                    self._ready.add(job.id)
                    if self._batch_active:
                        self._batch_ids.add(job.id)
                self._cv.notify_all()
            self._emit("added", job)
            if job.state is JobState.SKIPPED:
                self._emit("state", job, {"state": job.state.value, "message": job.message})
                if self._batch_active:
                    with self._lock:
                        self._batch_ids.add(job.id)
                    self._check_batch_done()
            snapshots.append(job.snapshot())
        return snapshots

    def _expand_inputs(self, inputs: list[Path], recurse: bool) -> list[tuple[Path, Path | None]]:
        expanded: list[tuple[Path, Path | None]] = []
        seen: set[str] = set()
        for path in inputs:
            if path.is_dir():
                walker = path.rglob("*") if recurse else path.glob("*")
                files = sorted((p for p in walker if p.is_file() and not naming.is_temp_path(p)),
                               key=lambda p: [s.lower() for s in p.parts])
                for file in files:
                    key = str(file).lower()
                    if key not in seen:
                        seen.add(key)
                        expanded.append((file, path))
            else:
                key = str(path).lower()
                if key not in seen:
                    seen.add(key)
                    expanded.append((path, None))
        return expanded

    def _detect(self, path: Path) -> tuple[str | None, ConversionError | None, bool]:
        try:
            det = sniff.detect(path)
        except FileNotFoundError:
            return None, errors.input_missing(path), False
        except OSError as exc:
            return None, errors.map_exception(exc), False
        source = det.format_id or det.extension_format
        if not source:
            return None, errors.unknown_format(path), False
        return source, None, det.mismatch

    def _skipped_job(self, inputs: list[Path], roots: list[Path | None], source: str | None, target: str,
                     op: str | None, policy: OutputPolicy, preset: Preset | None, error: ConversionError,
                     route: Route | None = None) -> Job:
        category = F.category_of(source) if source and F.is_known(source) else Category.DOCUMENT
        job = Job(id=new_job_id(), inputs=list(inputs), source_format=source or "", category=category,
                  target=target, op=op, route=route, options={}, output_policy=policy,  # type: ignore[arg-type]
                  preset_id=preset.id if preset else None, planned_outputs=[], state=JobState.SKIPPED,
                  message=error.message, error=error, queued_at=time.time(), finished_at=time.time())
        job.seq = self._next_seq()
        job.input_roots = list(roots)
        job.input_current = list(inputs)
        self._track(job)
        return job

    def _track(self, job: Job) -> None:
        """Make a freshly built job visible to the queue so the next one plans around its outputs."""
        with self._lock:
            self._jobs[job.id] = job

    def _resolve_or_skip(self, source: str, target: str, op: str | None) -> tuple[Route | None, ConversionError | None]:
        route = self.registry.resolve(source, target, op=op)
        if route is not None:
            return route, None
        unavailable = self.registry.resolve(source, target, op=op, include_unavailable=True)
        if unavailable is not None and unavailable.missing_backends:
            err = errors.backend_missing(unavailable.missing_backends[0])
            return unavailable, err
        return None, errors.no_route(source, target, op)

    def _build_job(self, inputs: list[Path], roots: list[Path | None], target: str, op: str | None,
                   options: dict | None, policy: OutputPolicy, preset: Preset | None) -> Job:
        source, err, mismatch = self._detect(inputs[0])
        if err is not None:
            return self._skipped_job(inputs, roots, source, target, op, policy, preset, err)
        assert source is not None
        route, err = self._resolve_or_skip(source, target, op)
        if err is not None:
            return self._skipped_job(inputs, roots, source, target, op, policy, preset, err, route)
        assert route is not None
        return self._make_job(inputs, roots, source, route, [route], target, op, options, policy, preset,
                              mismatch=mismatch)

    def _build_combined(self, expanded: list[tuple[Path, Path | None]], target: str, op: str | None,
                        options: dict | None, policy: OutputPolicy, preset: Preset | None) -> list[Job]:
        jobs: list[Job] = []
        valid: list[tuple[Path, Path | None, str, Route]] = []
        final_key: tuple[str, str, str | None] | None = None
        for path, root in expanded:
            source, err, _mismatch = self._detect(path)
            if err is not None:
                jobs.append(self._skipped_job([path], [root], source, target, op, policy, preset, err))
                continue
            assert source is not None
            route, err = self._resolve_or_skip(source, target, op)
            if err is not None:
                jobs.append(self._skipped_job([path], [root], source, target, op, policy, preset, err, route))
                continue
            assert route is not None
            if route.arity is not Arity.MANY_TO_ONE:
                jobs.append(self._make_job([path], [root], source, route, [route], target, op, options, policy,
                                           preset))
                continue
            key = (route.last.converter_id, route.last.target, route.last.op)
            if final_key is None:
                final_key = key
            if key != final_key:
                jobs.append(self._skipped_job([path], [root], source, target, op, policy, preset,
                                              errors.no_route(source, target, op), route))
                continue
            valid.append((path, root, source, route))
        if valid:
            inputs = [v[0] for v in valid]
            roots = [v[1] for v in valid]
            routes = [v[3] for v in valid]
            jobs.insert(0, self._make_job(inputs, roots, valid[0][2], routes[0], routes, target, op, options,
                                          policy, preset))
        return jobs

    def _make_job(self, inputs: list[Path], roots: list[Path | None], source: str, route: Route,
                  input_routes: list[Route], target: str, op: str | None, options: dict | None,
                  policy: OutputPolicy, preset: Preset | None, *, mismatch: bool = False) -> Job:
        job = Job(id=new_job_id(), inputs=list(inputs), source_format=source, category=F.category_of(source),
                  target=target, op=op, route=route, options={}, output_policy=policy,
                  preset_id=preset.id if preset else None, planned_outputs=[], queued_at=time.time())
        job.seq = self._next_seq()
        # Measured at submit time, not when the job starts: the queue shows the batch size before
        # anything runs, and the status bar sums it.  It is refreshed in _run_unit in case the file
        # changed between queueing and conversion.
        job.size_in = sum(_size(p) for p in inputs)
        job.input_roots = list(roots)
        job.input_routes = list(input_routes)
        job.input_current = list(inputs)
        job.units = self._build_units(job)
        job.lane = job.units[0].step.lane if job.units else "cpu"
        if mismatch:
            job.warnings.append("warn.extension_mismatch")
        job.options = self._build_options(job, preset, options)
        converter = self.registry.get(route.last.converter_id)
        try:
            job.estimate = float(converter.estimate(inputs))
        except Exception:
            job.estimate = 0.0
        try:
            job.warnings.extend(converter.preflight(inputs, target, op, job.options.get(converter.id, {})))
        except Exception as exc:
            log.debug("preflight of %s failed: %s", converter.id, exc)
        with self._lock:
            self._plan_job(job)
            self._track(job)
        return job

    @staticmethod
    def _build_units(job: Job) -> list[StepUnit]:
        units: list[StepUnit] = []
        if len(job.input_routes) > 1:
            for index, route in enumerate(job.input_routes):
                for k in range(len(route.steps) - 1):
                    units.append(StepUnit(index, route, k))
            units.append(StepUnit(None, job.route, len(job.route.steps) - 1))
        else:
            units = [StepUnit(None, job.route, k) for k in range(len(job.route.steps))]
        return units

    def _converter_ids(self, job: Job) -> list[str]:
        ids: list[str] = []
        for unit in job.units:
            cid = unit.step.converter_id
            if cid not in ids:
                ids.append(cid)
        return ids

    def _schema_for(self, job: Job, cid: str):
        converter = self.registry.get(cid)
        schema = converter.options
        for route in job.input_routes or [job.route]:
            if len(route.steps) > 1 and route.steps[0].converter_id == cid:
                schema = schema.merge(converter.chain_options)
                break
        return schema

    def _build_options(self, job: Job, preset: Preset | None, options: dict | None) -> dict[str, dict[str, Any]]:
        ids = self._converter_ids(job)
        merged: dict[str, dict[str, Any]] = {cid: {} for cid in ids}
        if preset is not None:
            for cid, values in preset.options.items():
                if cid in merged:
                    merged[cid].update(values)
        if options:
            self._merge_option_values(job, merged, options)
        result: dict[str, dict[str, Any]] = {}
        for cid in ids:
            schema = self._schema_for(job, cid)
            values, problems = schema.check(merged[cid])
            for problem in problems:
                job.warnings.append(f"opt:{cid}:{problem}")
                log.warning("job %s [%s]: %s", job.id, cid, problem)
            result[cid] = values
        return result

    def _merge_option_values(self, job: Job, merged: dict[str, dict[str, Any]], options: dict) -> None:
        ids = list(merged)
        scoped = {k: v for k, v in options.items() if k in ids and isinstance(v, dict)}
        flat = {k: v for k, v in options.items() if k not in scoped}
        for cid, values in scoped.items():
            merged[cid].update(values)
        for key, value in flat.items():
            if "." in key and key.split(".", 1)[0] in ids:
                cid, _, real = key.partition(".")
                merged[cid][real] = value
                continue
            placed = False
            for cid in reversed(ids):
                if key in self._schema_for(job, cid):
                    merged[cid][key] = value
                    placed = True
                    break
            if not placed:
                job.warnings.append(f"opt:unknown:{key}")
                log.warning("job %s: unknown option %r dropped", job.id, key)

    def _plan_job(self, job: Job) -> None:
        """Compute ``planned_outputs`` (SKIP collisions mark the job SKIPPED)."""
        converter = self.registry.get(job.route.last.converter_id)
        ctx = PlanContext(inputs=list(job.inputs), source_format=job.source_format, target=job.target, op=job.op,
                          arity=job.route.arity, policy=job.output_policy, preset_id=job.preset_id,
                          options=job.options.get(converter.id, {}), roots=list(job.input_roots),
                          reserved=self._reserved_outputs(exclude=job.id), job_index=job.seq)
        plan: OutputPlan = converter.output_plan(ctx)
        job.plan = plan
        job.planned_outputs = list(plan.outputs)
        if plan.skipped:
            job.state = JobState.SKIPPED
            job.error = errors.output_exists(plan.primary)
            job.message = job.error.message
            job.finished_at = time.time()
            job.planned_outputs = []

    # ------------------------------------------------------------------ control
    def start(self) -> None:
        """Begin dispatching queued jobs; emits ``batch_started`` (and ``batch_done`` at once when nothing runs)."""
        with self._cv:
            if self._closed:
                return
            self._dispatch_enabled = True
            if not self._batch_active:
                self._batch_active = True
                self._batch_ids = {jid for jid in self._jobs if jid not in self._reported}
            ids = sorted(self._batch_ids)
            self._cv.notify_all()
        self._emit("batch_started", None, {"jobs": ids})
        self._check_batch_done()

    def pause(self) -> None:
        with self._cv:
            self._paused = True

    def resume(self) -> None:
        with self._cv:
            self._paused = False
            self._cv.notify_all()

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def running(self) -> bool:
        with self._lock:
            return any(j.state in ACTIVE_STATES for j in self._jobs.values())

    @property
    def batch_active(self) -> bool:
        return self._batch_active

    def cancel(self, job_id: str | None = None, *, force: bool = False) -> None:
        """Cancel one job (or every queued + running one); ``force`` also kills owned Office processes."""
        with self._lock:
            targets = [self._jobs[job_id]] if job_id else list(self._jobs.values())
            targets = [j for j in targets if job_id is None or j is not None]
        office_lanes: set[str] = set()
        for job in targets:
            with self._lock:
                state = job.state
            if state in PENDING_STATES:
                job.cancel.trip("cancel")
                job.error = errors.cancelled()
                self._set_state(job, JobState.CANCELLED, t("job.cancelled"))
            elif state in ACTIVE_STATES:
                job.cancel.trip("cancel")
                lane = self._lane_for(job.lane)
                if isinstance(lane, StaLane):
                    office_lanes.add(job.lane)
                    with self._lock:
                        job.message = t("job.finishing")
                    self._emit("state", job, {"state": job.state.value, "message": job.message})
        if force:
            for name in office_lanes or [n for n, ln in self.lanes.items() if isinstance(ln, StaLane)]:
                self._lane_for(name).force_kill()
        with self._cv:
            self._cv.notify_all()

    def retry(self, job_id: str) -> JobSnapshot | None:
        """Re-queue a FAILED / CANCELLED job with the same options (jumps the queue)."""
        with self._cv:
            job = self._jobs.get(job_id)
            if job is None or job.state not in (JobState.FAILED, JobState.CANCELLED, JobState.SKIPPED):
                return None
            if job.route is None:
                return None
            job.cancel.reset()
            job.state = JobState.QUEUED
            job.error = None
            job.outputs = []
            job.progress = 0.0
            job.message = ""
            job.attempts = 0
            job.unit_index = 0
            job.step_index = 0
            job.intermediates = []
            job.input_current = list(job.inputs)
            job.started_at = None
            job.finished_at = None
            job.size_out = 0
            job.priority = max((j.priority for j in self._jobs.values()), default=0) + 1
            job.queued_at = time.time()
            if not job.units:
                job.units = self._build_units(job)
            self._plan_job(job)
            if job.state is JobState.SKIPPED:
                snapshot = job.snapshot()
            else:
                self._ready.add(job.id)
                self._reported.discard(job.id)
                if self._batch_active:
                    self._batch_ids.add(job.id)
                snapshot = None
            self._cv.notify_all()
        if snapshot is not None:
            self._emit("state", job, {"state": job.state.value, "message": job.message})
            return snapshot
        self._emit("state", job, {"state": JobState.QUEUED.value, "message": ""})
        if not self._batch_active:
            self.start()
        return job.snapshot()

    def remove(self, job_id: str) -> bool:
        """Remove a job from the queue (a running job is cancelled first and removed when it stops)."""
        with self._cv:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job.state in ACTIVE_STATES:
                job.remove_when_done = True
                job.cancel.trip("cancel")
                return False
            if job.state in PENDING_STATES:
                job.cancel.trip("cancel")
            del self._jobs[job_id]
            self._ready.discard(job_id)
            self._batch_ids.discard(job_id)
            self._cv.notify_all()
        self._emit("removed", job)
        self._check_batch_done()
        return True

    def clear_finished(self) -> int:
        with self._lock:
            finished = [j.id for j in self._jobs.values() if j.state.terminal]
        for jid in finished:
            self.remove(jid)
        return len(finished)

    def set_target(self, job_ids: list[str], target: str, op: str | None) -> list[JobSnapshot]:
        """Re-resolve queued jobs for a new target/op (unroutable ones become SKIPPED with the reason)."""
        target = F.normalize_id(target) or target.lower()
        snapshots: list[JobSnapshot] = []
        for jid in job_ids:
            with self._lock:
                job = self._jobs.get(jid)
                if job is None or job.state not in PENDING_STATES | {JobState.SKIPPED}:
                    continue
                if job.state is JobState.SKIPPED and not job.source_format:
                    continue
                route, err = self._resolve_or_skip(job.source_format, target, op)
                job.target = target
                job.op = op
                old_options = job.options
                if err is not None:
                    job.route = route  # type: ignore[assignment]
                    job.units = []
                    job.planned_outputs = []
                    job.error = err
                    job.state = JobState.SKIPPED
                    job.message = err.message
                    job.finished_at = time.time()
                    self._ready.discard(job.id)
                else:
                    assert route is not None
                    job.route = route
                    job.input_routes = [route] if len(job.inputs) == 1 else [
                        self.registry.resolve(F.by_extension(p).id if F.by_extension(p) else job.source_format,
                                              target, op=op) or route for p in job.inputs]
                    job.units = self._build_units(job)
                    job.lane = job.units[0].step.lane
                    job.error = None
                    job.state = JobState.QUEUED
                    job.message = ""
                    job.finished_at = None
                    job.options = self._build_options(job, None, dict(old_options))
                    self._plan_job(job)
                    if job.state is JobState.QUEUED:
                        self._ready.add(job.id)
            self._emit("state", job, {"state": job.state.value, "message": job.message})
            snapshots.append(job.snapshot())
        with self._cv:
            self._cv.notify_all()
        return snapshots

    def set_options(self, job_ids: list[str], options: dict) -> list[JobSnapshot]:
        """Merge *options* (per converter id or flat) into queued jobs and re-validate."""
        snapshots: list[JobSnapshot] = []
        for jid in job_ids:
            with self._lock:
                job = self._jobs.get(jid)
                if job is None or job.state not in PENDING_STATES:
                    continue
                merged = {cid: dict(v) for cid, v in job.options.items()}
                self._merge_option_values(job, merged, options)
                job.options = self._build_options(job, None, merged)
                self._plan_job(job)
            snapshots.append(job.snapshot())
        return snapshots

    def preflight(self, job_ids: Iterable[str] | None = None) -> dict[str, list[str]]:
        """Warnings (i18n keys) per queued job."""
        with self._lock:
            jobs = [self._jobs[j] for j in (job_ids or self._jobs) if j in self._jobs]
            return {j.id: list(j.warnings) for j in jobs if j.warnings and j.state in PENDING_STATES}

    # ------------------------------------------------------------------ queries
    def jobs(self) -> list[JobSnapshot]:
        with self._lock:
            return [j.snapshot() for j in sorted(self._jobs.values(), key=lambda j: j.seq)]

    def get(self, job_id: str) -> JobSnapshot | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.snapshot() if job else None

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until every job is terminal (or *timeout*); returns ``True`` when idle."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cv:
            while any(not j.state.terminal for j in self._jobs.values()):
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._cv.wait(0.05 if remaining is None else min(0.05, remaining))
            return True

    def batch_progress(self) -> dict[str, Any]:
        """Weighted batch progress and ETA for the status bar."""
        with self._lock:
            jobs = [self._jobs[j] for j in self._batch_ids if j in self._jobs] if self._batch_ids else list(
                self._jobs.values())
            total = 0.0
            done_weight = 0.0
            remaining: dict[str, float] = {}
            counts = {"done": 0, "failed": 0, "cancelled": 0, "skipped": 0, "running": 0, "queued": 0}
            for job in jobs:
                weight = job.estimate or 1.0
                total += weight
                if job.state.terminal:
                    done_weight += weight
                    counts[job.state.value] += 1
                elif job.state in ACTIVE_STATES:
                    fraction = job.progress or 0.0
                    done_weight += weight * fraction
                    remaining[job.lane] = remaining.get(job.lane, 0.0) + weight * (1 - fraction)
                    counts["running"] += 1
                else:
                    remaining[job.lane] = remaining.get(job.lane, 0.0) + weight
                    counts["queued"] += 1
        eta: float | None = 0.0
        for lane, weight in remaining.items():
            rate = self._stats.throughput(lane)
            if rate is None or rate <= 0:
                eta = None
                break
            eta = (eta or 0.0) + weight / rate
        return {"total": len(jobs), "fraction": (done_weight / total) if total > 0 else 0.0, "eta_s": eta, **counts}

    # ------------------------------------------------------------------ scheduler
    def _scheduler_loop(self) -> None:
        while not self._shutdown_event.is_set():
            with self._cv:
                while not self._shutdown_event.is_set() and not self._dispatchable():
                    self._cv.wait(0.25)
                if self._shutdown_event.is_set():
                    return
                dispatched, waiting = self._dispatch_ready()
                if not dispatched and not waiting:
                    self._cv.wait(0.25)
            for job in waiting:
                self._emit("state", job, {"state": job.state.value, "message": job.message})
            if not dispatched:
                with self._cv:
                    self._cv.wait(0.25)

    def _dispatchable(self) -> bool:
        return self._dispatch_enabled and not self._paused and bool(self._ready)

    def _dispatch_ready(self) -> tuple[bool, list[Job]]:
        """Called under the lock; dispatches every ready job whose lane has a free slot.

        Returns ``(dispatched_any, jobs_that_became_WAITING)`` - the caller emits their events outside the lock.
        """
        dispatched = False
        waiting: list[Job] = []
        ready = sorted((self._jobs[j] for j in self._ready if j in self._jobs), key=lambda j: (-j.priority, j.seq))
        for job in ready:
            if job.state not in PENDING_STATES and job.state is not JobState.RUNNING:
                self._ready.discard(job.id)
                continue
            unit = job.units[job.unit_index]
            lane = self._lane_for(unit.step.lane)
            job.lane = unit.step.lane
            if not lane.try_acquire():
                if job.state is JobState.QUEUED:
                    job.state = JobState.WAITING
                    job.message = t("job.waiting_for", lane=self._lane_label(unit.step.lane))
                    waiting.append(job)
                continue
            self._ready.discard(job.id)
            lane.submit(self._run_unit, job, unit)
            dispatched = True
        return dispatched, waiting

    # ------------------------------------------------------------------ running
    def _run_unit(self, job: Job, unit: StepUnit) -> None:
        """Runs on a lane thread: execute one step unit with watchdog, retry policy and commit."""
        cid = unit.step.converter_id
        converter = self.registry.get(cid)
        is_last = job.unit_index == len(job.units) - 1
        lane = self._lane_for(unit.step.lane)
        job_log = applog.job_logger(job.id)
        if job.cancel.is_set():
            job.error = errors.cancelled(job.cancel.reason or "cancel")
            self._cleanup(job)
            self._set_state(job, JobState.CANCELLED, t("job.cancelled"))
            return
        if job.unit_index == 0:
            self._set_state(job, JobState.PREPARING, t("job.preparing"))
            job.tmpdir = self.session_tmp / job.id
            job.tmpdir.mkdir(parents=True, exist_ok=True)
            job.size_in = sum(_size(p) for p in job.inputs)
            job_log.info("route=%s", job.route.describe())
        self._set_state(job, JobState.RUNNING, t("job.running_step", step=job.unit_index + 1, total=len(job.units))
                        if len(job.units) > 1 else t("job.running"))
        inputs = self._unit_inputs(job, unit)
        planned = job.planned_outputs if is_last else [self._intermediate_path(job, unit)]
        timeout = self._timeout_for(unit, lane)
        result: ConvertResult | None = None
        error: ConversionError | None = None
        while True:
            job.attempts += 1
            ctx = ConvertContext(
                job_id=job.id, step_index=job.unit_index, step_count=len(job.units), cancel=job.cancel,
                log=job_log, tmpdir=job.tmpdir or self.session_tmp / job.id, settings=self.settings,
                backends=self.backends, planned_outputs=planned, output_plan=job.plan if is_last else None,
                progress_cb=lambda f, m, _u=job.unit_index: self._on_progress(job, _u, f, m),
                office_provider=lane.hooks.provider, lane=unit.step.lane, timeout_s=timeout,
            )
            self._arm_watchdog(job, timeout, lane)
            try:
                opts = dict(job.options.get(cid, {}))
                result = converter.convert(ctx, inputs, unit.step.target, unit.step.op, opts)
                if job.cancel.is_set() and job.cancel.reason == "timeout":
                    raise Cancelled("timeout")
                error = None
            except Cancelled as exc:
                reason = job.cancel.reason or exc.reason
                if reason == "timeout":
                    error = errors.timeout(self._lane_label(unit.step.lane), timeout or 0,
                                           backend=unit.step.lane if unit.step.capability.is_office else None)
                else:
                    error = errors.cancelled(reason)
            except Exception as exc:
                backend = unit.step.capability.requires[0] if unit.step.capability.requires else None
                error = errors.map_exception(exc, backend)
                if job.cancel.is_set() and job.cancel.reason == "timeout":
                    error = errors.timeout(self._lane_label(unit.step.lane), timeout or 0,
                                           backend=unit.step.lane if unit.step.capability.is_office else None)
                elif job.cancel.is_set():
                    error = errors.cancelled(job.cancel.reason or "cancel")
                job_log.error("%s failed: %s (%s)", cid, error.message, error.detail[-300:] if error.detail else "")
            finally:
                self._disarm_watchdog(job)
            if error is not None and error.retryable and error.kind not in ("cancelled", "timeout") \
                    and job.attempts < MAX_AUTO_ATTEMPTS and not job.cancel.is_set():
                job_log.warning("retrying after: %s", error.message)
                with self._lock:
                    job.message = t("job.retrying")
                self._emit("state", job, {"state": job.state.value, "message": job.message})
                lane.reset_backend()
                continue
            break

        if error is not None:
            job.error = error
            # clean up before announcing the terminal state: no *.offconv-tmp-* of this job may be
            # visible once the sink has seen FAILED / CANCELLED (and therefore batch_done)
            self._cleanup(job)
            if error.kind == "cancelled":
                self._set_state(job, JobState.CANCELLED, t("job.cancelled"))
            else:
                self._set_state(job, JobState.FAILED, error.message)
            self._schedule_idle(lane)
            return

        assert result is not None
        job.warnings.extend(result.warnings)
        if not is_last:
            outputs = [Path(p) for p in result.outputs]
            if not outputs:
                job.error = errors.verify_failed(t("verify.no_output"))
                self._cleanup(job)
                self._set_state(job, JobState.FAILED, job.error.message)
                return
            with self._cv:
                if unit.input_index is None:
                    job.input_current = outputs
                else:
                    job.input_current[unit.input_index] = outputs[0]
                job.intermediates.extend(outputs)
                job.unit_index += 1
                job.step_index = job.unit_index
                job.progress = job.unit_index / len(job.units)
                self._ready.add(job.id)
                self._cv.notify_all()
            self._emit("progress", job, {"fraction": job.progress, "message": ""})
            self._schedule_idle(lane)
            return

        self._finish(job, result, job_log)
        self._schedule_idle(lane)

    def _unit_inputs(self, job: Job, unit: StepUnit) -> list[Path]:
        if unit.input_index is None:
            return list(job.input_current)
        return [job.input_current[unit.input_index]]

    def _intermediate_path(self, job: Job, unit: StepUnit) -> Path:
        ext = F.output_extension(unit.step.target) if F.is_known(unit.step.target) else ""
        tag = f"-{unit.input_index}" if unit.input_index is not None else ""
        base = job.tmpdir or (self.session_tmp / job.id)
        return base / f"step{unit.step_index}{tag}{ext}"

    def _timeout_for(self, unit: StepUnit, lane: Lane) -> float | None:
        cap = unit.step.capability
        if cap.is_office:
            return float(self.settings.office_timeout_s) if self.settings.office_timeout_s > 0 else None
        return float(cap.timeout_s) if cap.timeout_s else None

    def _arm_watchdog(self, job: Job, timeout: float | None, lane: Lane) -> None:
        if timeout is None or timeout <= 0:
            return

        def expire() -> None:
            log.warning("job %s: watchdog expired after %.0fs", job.id, timeout)
            job.cancel.trip("timeout")
            lane.force_kill()

        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        with self._lock:
            self._watchdogs[job.id] = timer
        timer.start()

    def _disarm_watchdog(self, job: Job) -> None:
        with self._lock:
            timer = self._watchdogs.pop(job.id, None)
        if timer is not None:
            timer.cancel()

    def _schedule_idle(self, lane: Lane) -> None:
        if lane.hooks.idle is None:
            return
        idle_s = self.settings.office_idle_quit_s
        if idle_s <= 0:
            return
        with self._lock:
            old = self._idle_timers.pop(lane.name, None)
            if old is not None:
                old.cancel()

            def fire() -> None:
                if lane.active == 0 and not self._closed:
                    lane.call_hook("idle")

            timer = threading.Timer(idle_s, fire)
            timer.daemon = True
            self._idle_timers[lane.name] = timer
            timer.start()

    def _on_progress(self, job: Job, unit_index: int, fraction: float | None, message: str) -> None:
        n = max(1, len(job.units))
        with self._lock:
            if job.state not in ACTIVE_STATES:
                return
            if fraction is None:
                overall: float | None = None
            else:
                overall = (unit_index + max(0.0, min(1.0, fraction))) / n
                if job.progress is not None and overall < job.progress:
                    overall = job.progress
            job.progress = overall
            if message:
                job.message = message
            now = time.monotonic()
            last = self._last_progress_emit.get(job.id, 0.0)
            due = now - last >= PROGRESS_INTERVAL or fraction is None or fraction >= 1.0 or bool(message)
            if not due:
                return
            self._last_progress_emit[job.id] = now
        self._emit("progress", job, {"fraction": overall, "message": message})

    # ------------------------------------------------------------------ commit
    def _finish(self, job: Job, result: ConvertResult, job_log: logging.LoggerAdapter) -> None:
        self._set_state(job, JobState.VERIFYING, t("job.verifying"))
        try:
            outputs = self._commit(job, result)
        except ConversionError as err:
            job.error = err
            job_log.error("commit failed: %s", err.message)
            self._cleanup(job)
            self._set_state(job, JobState.FAILED, err.message)
            return
        except Exception as exc:
            job.error = errors.map_exception(exc)
            job_log.error("commit failed: %s", job.error.detail[-300:] if job.error.detail else exc)
            self._cleanup(job)
            self._set_state(job, JobState.FAILED, job.error.message)
            return
        with self._lock:
            job.outputs = outputs
            job.size_out = sum(_size(p) for p in outputs)
            job.progress = 1.0
        self._cleanup(job, keep_outputs=True)
        job_log.info("done: %s", ", ".join(str(p) for p in outputs))
        self._set_state(job, JobState.DONE, t("job.done"))

    def _commit(self, job: Job, result: ConvertResult) -> list[Path]:
        plan = job.plan
        assert plan is not None
        produced = [Path(p) for p in result.outputs]
        if not produced:
            raise errors.verify_failed(t("verify.no_output"))
        expect = dict(result.info)
        if plan.arity is Arity.ONE_TO_MANY:
            # The per-file checks need the options the converter actually used (the output encoding
            # of a per-sheet CSV, for example); what the converter reports in ``info`` still wins.
            expect = {**job.options.get(job.route.last.converter_id, {}), **result.info}
            final_dir = plan.directory or plan.primary
            temp_dir = naming.temp_dir_sibling(final_dir, job.id)
            Path(paths.fs_path(temp_dir)).mkdir(parents=True, exist_ok=True)
            # (staged path, path relative to temp_dir): an extracted archive keeps its sub-folders,
            # so the relative path - never just the file name - decides where a file lands.
            staged: list[tuple[Path, Path]] = []
            for src in produced:
                plain_src = _plain(src)
                rel = _relative_within(plain_src, temp_dir)
                if rel is not None:
                    staged.append((plain_src, rel))
                    continue
                rel = Path(plain_src.name)          # produced elsewhere: only the name survives
                dest = temp_dir / rel
                Path(paths.fs_path(dest.parent)).mkdir(parents=True, exist_ok=True)
                shutil.move(paths.fs_path(src), paths.fs_path(dest))
                staged.append((dest, rel))
            if job.target != FOLDER:
                for path, _rel in staged:
                    problems = verify_output(path, job.target, expect)
                    if problems:
                        raise errors.verify_failed("; ".join(problems), detail=str(path))
            Path(paths.fs_path(final_dir.parent)).mkdir(parents=True, exist_ok=True)
            if not Path(paths.fs_path(final_dir)).exists():
                Path(paths.fs_path(temp_dir)).replace(paths.fs_path(final_dir))
                return [final_dir / rel for _path, rel in staged]
            outputs: list[Path] = []
            for path, rel in staged:
                dest = final_dir / rel
                Path(paths.fs_path(dest.parent)).mkdir(parents=True, exist_ok=True)
                Path(paths.fs_path(path)).replace(paths.fs_path(dest))
                outputs.append(dest)
            shutil.rmtree(paths.fs_path(temp_dir), ignore_errors=True)
            return outputs
        if len(produced) != 1:
            raise errors.verify_failed(t("verify.output_count", expected=1, found=len(produced)))
        final = plan.primary
        temp = naming.temp_sibling(final, job.id)
        Path(paths.fs_path(temp.parent)).mkdir(parents=True, exist_ok=True)
        if not _same_path(produced[0], temp):
            shutil.move(paths.fs_path(produced[0]), paths.fs_path(temp))
        folders = self._stage_companions(job, result.companions, produced[0], temp, final)
        problems = verify_output(temp, job.target, expect)
        if problems:
            raise errors.verify_failed("; ".join(problems), detail=str(temp))
        committed: list[Path] = []
        try:
            for staged, dest in folders:
                if Path(paths.fs_path(dest)).exists():       # only under the overwrite policy
                    _remove_path(Path(paths.fs_path(dest)))
                Path(paths.fs_path(staged)).replace(paths.fs_path(dest))
                committed.append(dest)
            Path(paths.fs_path(temp)).replace(paths.fs_path(final))
        except OSError:
            for dest in committed:                            # never leave a folder without its page
                shutil.rmtree(paths.fs_path(dest), ignore_errors=True)
            raise
        if committed:
            log.info("%s: committed %s with %s", job.id, final.name, ", ".join(p.name for p in committed))
        return [final]

    def _stage_companions(self, job: Job, companions: list[Path], produced: Path, temp: Path,
                          final: Path) -> list[tuple[Path, Path]]:
        """Move each companion folder to a temp sibling of its final name and fix the references.

        Returns ``(staged, final)`` pairs; the page at *temp* already points at the final names.
        """
        if not companions:
            return []
        policy = job.output_policy
        overwrite = policy is not None and policy.collision is naming.Collision.OVERWRITE
        produced_page = _plain(produced)
        renames: dict[str, str] = {produced_page.name: final.name}
        staged: list[tuple[Path, Path]] = []
        taken: list[Path] = [final]
        for companion in companions:
            source = _plain(Path(companion))
            if not Path(paths.fs_path(source)).is_dir():
                log.debug("%s: companion %s is gone; skipped", job.id, source)
                continue
            dest = final.parent / side.companion_name(source.name, produced_page, final)
            if not overwrite or any(_same_path(dest, p) for p in taken):
                dest = naming.unique_path(dest, taken, exists=lambda p: Path(paths.fs_path(p)).exists())
            taken.append(dest)
            stage = naming.temp_dir_sibling(dest, job.id)
            shutil.move(paths.fs_path(source), paths.fs_path(stage))
            renames[source.name] = dest.name
            staged.append((stage, dest))
        files = [temp] + [f for stage, _dest in staged for f in side.text_files(stage)]
        side.rewrite_references(files, renames)
        return staged

    def _cleanup(self, job: Job, keep_outputs: bool = False) -> None:
        """Delete this job's temp siblings and scratch folder (unless ``settings.keep_temp``)."""
        dirs: set[Path] = set()
        for p in job.planned_outputs:
            dirs.add(p.parent)
        for directory in dirs:
            for entry in naming.find_temp_paths(directory, job.id):
                try:
                    _remove_path(entry)
                except OSError as exc:
                    log.debug("cannot remove %s: %s", entry, exc)
        if job.tmpdir is not None and not self.settings.keep_temp:
            shutil.rmtree(paths.fs_path(job.tmpdir), ignore_errors=True)

    # ------------------------------------------------------------------ batches
    def _check_batch_done(self) -> None:
        payload: dict[str, Any] | None = None
        with self._cv:
            if not self._batch_active:
                return
            jobs = [self._jobs[j] for j in self._batch_ids if j in self._jobs]
            if any(not j.state.terminal for j in jobs):
                return
            counts = {"done": 0, "failed": 0, "cancelled": 0, "skipped": 0}
            outputs: list[str] = []
            for job in jobs:
                counts[job.state.value] = counts.get(job.state.value, 0) + 1
                outputs.extend(str(p) for p in job.outputs)
                self._reported.add(job.id)
            payload = {**counts, "outputs": outputs, "jobs": sorted(self._batch_ids)}
            self._batch_active = False
            self._batch_ids = set()
            self._dispatch_enabled = False
            self._cv.notify_all()
        if payload is not None:
            self._emit("batch_done", None, payload)

    # ------------------------------------------------------------------ shutdown
    def shutdown(self, wait: bool = True) -> None:
        """Cancel everything, stop the scheduler, shut lanes down (quitting owned Office apps), delete temp."""
        if self._closed:
            return
        self._closed = True
        try:
            self.cancel(None, force=False)
        except Exception as exc:
            log.debug("cancel during shutdown failed: %s", exc)
        with self._lock:
            timers = list(self._watchdogs.values()) + list(self._idle_timers.values())
            self._watchdogs.clear()
            self._idle_timers.clear()
        for timer in timers:
            timer.cancel()
        self._shutdown_event.set()
        with self._cv:
            self._cv.notify_all()
        if wait:
            self._scheduler.join(timeout=5.0)
        for lane in self.lanes.values():
            try:
                lane.shutdown(wait=wait)
            except Exception as exc:
                log.debug("lane %s shutdown failed: %s", lane.name, exc)
        applog.remove_dispatcher(self._log_handler)
        if not self.settings.keep_temp:
            shutil.rmtree(paths.fs_path(self.session_tmp), ignore_errors=True)

    def __del__(self) -> None:  # pragma: no cover - best effort
        try:
            if not self._closed:
                self._shutdown_event.set()
        except Exception:
            pass


def _size(path: Path) -> int:
    try:
        return Path(paths.fs_path(path)).stat().st_size
    except OSError:
        return 0


def _plain(path: Path) -> Path:
    return Path(paths.strip_long_prefix(path))


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(_plain(a))) == os.path.normcase(str(_plain(b)))


def _relative_within(path: Path, base: Path) -> Path | None:
    """*path* relative to *base* when it lies inside it (case-insensitively), else ``None``."""
    plain, root = _plain(path), _plain(base)
    parts = [os.path.normcase(part) for part in plain.parts]
    anchor = [os.path.normcase(part) for part in root.parts]
    if len(parts) <= len(anchor) or parts[:len(anchor)] != anchor:
        return None
    return Path(*plain.parts[len(anchor):])


__all__ = ["ConversionEngine", "Converter", "JobSnapshot", "sweep_stale_temps"]
