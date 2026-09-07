"""Jobs, snapshots, events and the cancel token (Section 4.6)."""
from __future__ import annotations

import base64
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal, NamedTuple

from offconv.core.errors import Cancelled, ConversionError
from offconv.core.formats import Category
from offconv.core.naming import OutputPlan, OutputPolicy
from offconv.core.routes import Route, Step

EventKind = Literal["added", "state", "progress", "log", "removed", "batch_started", "batch_done"]


@dataclass(frozen=True)
class StepUnit:
    """One schedulable piece of work: step *step_index* of *route* for one input (or for all inputs)."""

    input_index: int | None      # None = the job's current inputs (normal jobs, final MANY_TO_ONE step)
    route: Route
    step_index: int

    @property
    def step(self) -> Step:
        return self.route.steps[self.step_index]


class JobState(str, Enum):
    QUEUED = "queued"
    WAITING = "waiting"
    PREPARING = "preparing"
    RUNNING = "running"
    VERIFYING = "verifying"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"

    @property
    def terminal(self) -> bool:
        return self in TERMINAL_STATES

    @property
    def active(self) -> bool:
        return self in ACTIVE_STATES

    @property
    def label_key(self) -> str:
        return f"job.state.{self.value}"


TERMINAL_STATES = frozenset({JobState.DONE, JobState.FAILED, JobState.CANCELLED, JobState.SKIPPED})
ACTIVE_STATES = frozenset({JobState.PREPARING, JobState.RUNNING, JobState.VERIFYING})
PENDING_STATES = frozenset({JobState.QUEUED, JobState.WAITING})


def new_job_id() -> str:
    """8-character lowercase base32 id."""
    raw = os.urandom(5)
    return base64.b32encode(raw).decode("ascii").lower()[:8]


class CancelToken:
    """Cooperative cancellation flag with kill hooks for subprocesses / COM."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._hooks: list[Callable[[], None]] = []
        self.reason: str | None = None

    def trip(self, reason: str = "cancel") -> None:
        """Set the flag (first reason wins) and run every registered hook once."""
        with self._lock:
            if self._event.is_set():
                return
            self.reason = reason
            self._event.set()
            hooks = list(self._hooks)
            self._hooks.clear()
        for hook in hooks:
            try:
                hook()
            except Exception:
                pass

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def check(self) -> None:
        """Raise :class:`Cancelled` when tripped."""
        if self._event.is_set():
            raise Cancelled(self.reason or "cancel")

    def on_trip(self, cb: Callable[[], None]) -> None:
        """Register *cb*; runs immediately when the token is already tripped."""
        with self._lock:
            if not self._event.is_set():
                self._hooks.append(cb)
                return
        try:
            cb()
        except Exception:
            pass

    def remove_hook(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self._hooks:
                self._hooks.remove(cb)

    def reset(self) -> None:
        """Clear the flag (used when a job is retried)."""
        with self._lock:
            self._event.clear()
            self.reason = None
            self._hooks.clear()


@dataclass(frozen=True)
class JobSnapshot:
    """Immutable copy of a :class:`Job` handed to the GUI / CLI."""

    id: str
    inputs: tuple[Path, ...]
    source_format: str
    category: Category
    target: str
    op: str | None
    route: Route | None
    route_text: str
    options: dict[str, dict[str, Any]]
    output_policy: OutputPolicy
    preset_id: str | None
    planned_outputs: tuple[Path, ...]
    state: JobState
    progress: float | None
    step_index: int
    step_count: int
    message: str
    outputs: tuple[Path, ...]
    error: ConversionError | None
    attempts: int
    warnings: tuple[str, ...]
    size_in: int
    size_out: int
    queued_at: float
    started_at: float | None
    finished_at: float | None
    log_tail: tuple[str, ...]
    priority: int = 0
    lane: str = ""

    @property
    def display_name(self) -> str:
        if not self.inputs:
            return self.id
        if len(self.inputs) == 1:
            return self.inputs[0].name
        return f"{self.inputs[0].name} (+{len(self.inputs) - 1})"

    @property
    def elapsed(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.started_at)

    @property
    def fidelity(self):  # -> Fidelity | None
        return self.route.fidelity if self.route is not None else None

    @property
    def available(self) -> bool:
        return self.route.available if self.route is not None else False

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly form (history rows, ``--json`` stream)."""
        return {
            "id": self.id,
            "inputs": [str(p) for p in self.inputs],
            "source_format": self.source_format,
            "category": self.category.value,
            "target": self.target,
            "op": self.op,
            "route": self.route_text,
            "options": self.options,
            "preset": self.preset_id,
            "planned_outputs": [str(p) for p in self.planned_outputs],
            "state": self.state.value,
            "progress": self.progress,
            "step_index": self.step_index,
            "step_count": self.step_count,
            "message": self.message,
            "outputs": [str(p) for p in self.outputs],
            "error": self.error.to_dict() if self.error else None,
            "attempts": self.attempts,
            "warnings": list(self.warnings),
            "size_in": self.size_in,
            "size_out": self.size_out,
            "queued_at": self.queued_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass
class Job:
    """Engine-owned mutable job; GUI/CLI only see :class:`JobSnapshot` copies."""

    id: str
    inputs: list[Path]
    source_format: str
    category: Category
    target: str
    op: str | None
    route: Route
    options: dict[str, dict[str, Any]]
    output_policy: OutputPolicy
    preset_id: str | None
    planned_outputs: list[Path]
    state: JobState = JobState.QUEUED
    progress: float | None = 0.0
    step_index: int = 0
    message: str = ""
    outputs: list[Path] = field(default_factory=list)
    error: ConversionError | None = None
    attempts: int = 0
    warnings: list[str] = field(default_factory=list)
    size_in: int = 0
    size_out: int = 0
    queued_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    log_lines: deque[str] = field(default_factory=lambda: deque(maxlen=400))
    # --- engine internals -------------------------------------------------
    cancel: CancelToken = field(default_factory=CancelToken)
    priority: int = 0
    seq: int = 0
    plan: OutputPlan | None = None
    input_routes: list[Route] = field(default_factory=list)   # per input (combined jobs)
    input_roots: list[Path | None] = field(default_factory=list)   # dropped folder per input (mirror_tree)
    input_current: list[Path] = field(default_factory=list)   # current path per input (after pre-steps)
    units: list[StepUnit] = field(default_factory=list)
    unit_index: int = 0
    intermediates: list[Path] = field(default_factory=list)
    tmpdir: Path | None = None
    lane: str = ""
    remove_when_done: bool = False
    estimate: float = 0.0

    @property
    def step_count(self) -> int:
        if self.units:
            return len(self.units)
        return len(self.route.steps) if self.route else 1

    def snapshot(self) -> JobSnapshot:
        """Frozen copy including ``route.describe()``."""
        return JobSnapshot(
            id=self.id,
            inputs=tuple(self.inputs),
            source_format=self.source_format,
            category=self.category,
            target=self.target,
            op=self.op,
            route=self.route,
            route_text=self.route.describe() if self.route else "",
            options={k: dict(v) for k, v in self.options.items()},
            output_policy=self.output_policy,
            preset_id=self.preset_id,
            planned_outputs=tuple(self.planned_outputs),
            state=self.state,
            progress=self.progress,
            step_index=self.step_index,
            step_count=self.step_count,
            message=self.message,
            outputs=tuple(self.outputs),
            error=self.error,
            attempts=self.attempts,
            warnings=tuple(self.warnings),
            size_in=self.size_in,
            size_out=self.size_out,
            queued_at=self.queued_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            log_tail=tuple(self.log_lines),
            priority=self.priority,
            lane=self.lane,
        )


class JobEvent(NamedTuple):
    """Event delivered to the sink passed to :class:`ConversionEngine`."""

    kind: EventKind
    job_id: str | None
    snapshot: JobSnapshot | None
    payload: dict

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"event": self.kind, "job": self.job_id}
        data.update(self.payload)
        if self.snapshot is not None and self.kind in ("added", "state"):
            data["state"] = self.snapshot.state.value
            data["name"] = self.snapshot.display_name
        return data
