"""EngineBridge: the only thread boundary between the engine and the widgets (Section 6.4).

The engine calls :meth:`EngineBridge.sink` from scheduler and lane threads.  The sink only puts the
event on a :class:`queue.Queue`; a 50 ms :class:`QTimer` living in the GUI thread drains it and
re-emits Qt signals, so no widget is ever touched from a worker thread.

Progress events are coalesced per job: a burst of ffmpeg updates between two ticks collapses into
one ``jobChanged`` carrying the newest snapshot, and a state event supersedes any progress that was
waiting for the same job.
"""
from __future__ import annotations

import logging
import queue
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from offconv import log as applog
from offconv.core.jobs import JobEvent, JobSnapshot

log = logging.getLogger("offconv.gui.bridge")

TICK_MS = 50
MAX_EVENTS_PER_TICK = 500


class EngineBridge(QObject):
    """Drains engine events on a timer and re-emits them as Qt signals."""

    jobAdded = Signal(object)        # JobSnapshot
    jobChanged = Signal(object)      # JobSnapshot (state or coalesced progress)
    jobRemoved = Signal(str)         # job id
    batchStarted = Signal(dict)      # payload of the engine's batch_started event
    batchDone = Signal(dict)         # payload of the engine's batch_done event
    logLine = Signal(str, str, str)  # job id ("" for global lines), level name, formatted line

    def __init__(self, parent: QObject | None = None, *, interval_ms: int = TICK_MS) -> None:
        super().__init__(parent)
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.drain)
        self._ring_cb: Callable[[int, str], None] | None = None
        self._ring: Any | None = None
        self._started = False

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Begin draining (idempotent)."""
        if not self._started:
            self._timer.start()
            self._started = True

    def stop(self) -> None:
        """Stop draining and unsubscribe from the log ring buffer."""
        self._timer.stop()
        self._started = False
        self.detach_log()

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def attach_log(self, ring: Any | None = None) -> None:
        """Mirror the in-memory log ring buffer into :attr:`logLine` (GUI thread)."""
        if self._ring_cb is not None:
            return
        buffer = ring if ring is not None else applog.ring_buffer()

        def on_line(level: int, line: str) -> None:
            self._queue.put(("ring", (level, line)))

        self._ring_cb = on_line
        self._ring = buffer
        buffer.subscribe(on_line)

    def detach_log(self) -> None:
        if self._ring_cb is None:
            return
        try:
            self._ring.unsubscribe(self._ring_cb)
        except Exception as exc:  # pragma: no cover - defensive
            log.debug("ring buffer unsubscribe failed: %s", exc)
        self._ring_cb = None

    # ------------------------------------------------------------------ sink
    def sink(self, event: JobEvent) -> None:
        """Thread-safe engine sink; must stay cheap (it runs on lane threads)."""
        self._queue.put(("event", event))

    # ----------------------------------------------------------------- drain
    def drain(self) -> int:
        """Process everything queued so far; returns the number of raw items handled."""
        pending: dict[str, JobSnapshot] = {}
        order: list[str] = []
        handled = 0
        while handled < MAX_EVENTS_PER_TICK:
            try:
                kind, item = self._queue.get_nowait()
            except queue.Empty:
                break
            handled += 1
            if kind == "ring":
                level, line = item
                self.logLine.emit("", logging.getLevelName(int(level)), str(line))
                continue
            try:
                self._handle(item, pending, order)
            except Exception:  # one malformed event must never stop the GUI's pump
                log.exception("dropping unusable engine event %r", item)
        for job_id in order:
            snapshot = pending.get(job_id)
            if snapshot is not None:
                self.jobChanged.emit(snapshot)
        return handled

    def _handle(self, event: JobEvent, pending: dict[str, JobSnapshot], order: list[str]) -> None:
        kind = event.kind
        job_id = event.job_id or ""
        if kind == "progress":
            if event.snapshot is not None:
                if job_id not in pending:
                    order.append(job_id)
                pending[job_id] = event.snapshot
            return
        # Anything else about this job is newer than the progress we were holding back.
        pending.pop(job_id, None)
        if kind == "added":
            if event.snapshot is not None:
                self.jobAdded.emit(event.snapshot)
        elif kind == "state":
            if event.snapshot is not None:
                self.jobChanged.emit(event.snapshot)
        elif kind == "removed":
            self.jobRemoved.emit(job_id)
        elif kind == "log":
            self.logLine.emit(job_id, str(event.payload.get("level", "INFO")),
                              str(event.payload.get("line", "")))
        elif kind == "batch_started":
            self.batchStarted.emit(dict(event.payload))
        elif kind == "batch_done":
            self.batchDone.emit(dict(event.payload))
        else:  # pragma: no cover - a new engine event kind must not crash the GUI
            log.debug("unhandled engine event %r", kind)

    def pending_count(self) -> int:
        """Items still waiting in the queue (tests)."""
        return self._queue.qsize()
