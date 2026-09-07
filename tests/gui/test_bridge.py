"""The engine bridge: timer draining, progress coalescing and log relaying (Section 6.4)."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui


@pytest.fixture
def bridge(qapp):
    from offconv.gui.bridge import EngineBridge

    instance = EngineBridge(interval_ms=5)
    try:
        yield instance
    finally:
        instance.stop()


def snapshot(job_id: str, progress: float = 0.0, state: str = "running"):
    """A minimal :class:`JobSnapshot` (only the fields the bridge and the model read)."""
    from offconv.core.formats import Category
    from offconv.core.jobs import JobSnapshot, JobState
    from offconv.core.naming import OutputPolicy

    return JobSnapshot(
        id=job_id, inputs=(Path(f"{job_id}.pptx"),), source_format="pptx",
        category=Category.PRESENTATION, target="pdf", op=None, route=None, route_text="",
        options={}, output_policy=OutputPolicy(), preset_id=None, planned_outputs=(),
        state=JobState(state), progress=progress, step_index=0, step_count=1, message="",
        outputs=(), error=None, attempts=0, warnings=(), size_in=0, size_out=0,
        queued_at=0.0, started_at=None, finished_at=None, log_tail=(),
    )


def event(kind: str, job_id: str | None, snap=None, **payload):
    from offconv.core.jobs import JobEvent

    return JobEvent(kind, job_id, snap, payload)


def test_the_sink_only_queues_and_never_emits(bridge):
    seen: list = []
    bridge.jobAdded.connect(seen.append)

    bridge.sink(event("added", "a1", snapshot("a1")))

    assert seen == []                 # nothing until the timer (or drain) runs
    assert bridge.pending_count() == 1
    bridge.drain()
    assert [s.id for s in seen] == ["a1"]


def test_added_changed_and_removed_map_to_their_signals(bridge):
    added, changed, removed = [], [], []
    bridge.jobAdded.connect(added.append)
    bridge.jobChanged.connect(changed.append)
    bridge.jobRemoved.connect(removed.append)

    bridge.sink(event("added", "a1", snapshot("a1")))
    bridge.sink(event("state", "a1", snapshot("a1", state="done"), state="done"))
    bridge.sink(event("removed", "a1", snapshot("a1", state="done")))
    bridge.drain()

    assert [s.id for s in added] == ["a1"]
    assert [s.state.value for s in changed] == ["done"]
    assert removed == ["a1"]


def test_progress_is_coalesced_to_one_signal_per_job(bridge):
    changed: list = []
    bridge.jobChanged.connect(changed.append)

    for fraction in (0.1, 0.2, 0.3, 0.9):
        bridge.sink(event("progress", "a1", snapshot("a1", fraction), fraction=fraction))
    bridge.sink(event("progress", "b2", snapshot("b2", 0.5), fraction=0.5))
    bridge.drain()

    assert len(changed) == 2
    by_id = {s.id: s.progress for s in changed}
    assert by_id == {"a1": 0.9, "b2": 0.5}      # only the newest fraction survives


def test_a_state_event_supersedes_pending_progress(bridge):
    changed: list = []
    bridge.jobChanged.connect(changed.append)

    bridge.sink(event("progress", "a1", snapshot("a1", 0.4), fraction=0.4))
    bridge.sink(event("state", "a1", snapshot("a1", 1.0, "done"), state="done"))
    bridge.drain()

    assert [s.state.value for s in changed] == ["done"]


def test_batch_events_carry_their_payload(bridge):
    started, done = [], []
    bridge.batchStarted.connect(started.append)
    bridge.batchDone.connect(done.append)

    bridge.sink(event("batch_started", None, None, jobs=["a1"]))
    bridge.sink(event("batch_done", None, None, done=2, failed=1))
    bridge.drain()

    assert started == [{"jobs": ["a1"]}]
    assert done == [{"done": 2, "failed": 1}]


def test_engine_log_events_become_log_lines(bridge):
    lines: list = []
    bridge.logLine.connect(lambda job, level, line: lines.append((job, level, line)))

    bridge.sink(event("log", "a1", snapshot("a1"), line="ffmpeg says hi", level="WARNING"))
    bridge.drain()

    assert lines == [("a1", "WARNING", "ffmpeg says hi")]


def test_the_ring_buffer_is_relayed_on_the_gui_thread(bridge):
    from offconv.log import RingBufferHandler

    ring = RingBufferHandler(10)
    lines: list = []
    bridge.logLine.connect(lambda job, level, line: lines.append((job, level, line)))
    bridge.attach_log(ring)

    ring.emit(logging.LogRecord("offconv", logging.WARNING, __file__, 1, "disk almost full",
                                None, None))
    assert lines == []                      # queued, not emitted from the logging thread
    bridge.drain()
    assert lines == [("", "WARNING", "disk almost full")]

    bridge.detach_log()
    ring.emit(logging.LogRecord("offconv", logging.INFO, __file__, 1, "later", None, None))
    bridge.drain()
    assert len(lines) == 1


def test_an_unknown_event_kind_is_ignored(bridge):
    bridge.sink(("unexpected", None))       # not even a JobEvent shape
    bridge.sink(event("something-new", "a1", snapshot("a1")))
    assert bridge.drain() == 2              # both consumed, nothing raised


def test_the_timer_drains_by_itself(bridge, qtbot):
    added: list = []
    bridge.jobAdded.connect(added.append)
    bridge.start()
    assert bridge.running

    bridge.sink(event("added", "a1", snapshot("a1")))
    qtbot.waitUntil(lambda: bool(added), timeout=2000)

    assert [s.id for s in added] == ["a1"]
    bridge.stop()
    assert not bridge.running
