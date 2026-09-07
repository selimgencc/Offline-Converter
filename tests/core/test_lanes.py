"""Lane tests (DESIGN 4.6): capacity accounting, pool parallelism, STA thread affinity, hooks."""
from __future__ import annotations

import threading
import time

import pytest

from offconv.core.lanes import (
    Lane,
    LaneHooks,
    PoolLane,
    StaLane,
    build_lanes,
    default_cpu_workers,
)

TIMEOUT = 5.0


class Recorder:
    """Thread-safe record of overlapping calls."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.order: list[str] = []
        self.threads: set[int] = set()
        self.active = 0
        self.max_active = 0

    def run(self, tag: str, hold: float = 0.0) -> str:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.order.append(tag)
            self.threads.add(threading.get_ident())
        try:
            if hold:
                time.sleep(hold)
        finally:
            with self.lock:
                self.active -= 1
        return tag


@pytest.fixture
def pool():
    lane = PoolLane("cpu", 3)
    try:
        yield lane
    finally:
        lane.shutdown(wait=True)


@pytest.fixture
def sta():
    lane = StaLane("office.word")
    try:
        yield lane
    finally:
        lane.shutdown(wait=True)


# --------------------------------------------------------------------------- #
# Widths and construction
# --------------------------------------------------------------------------- #

def test_default_cpu_workers_is_clamped() -> None:
    assert 2 <= default_cpu_workers() <= 8


def test_build_lanes_has_every_lane_of_the_design_table() -> None:
    lanes = build_lanes(cpu_workers=4, media_workers=2, io_workers=2)
    try:
        assert set(lanes) == {"cpu", "media", "io", "office.word", "office.powerpoint", "office.excel"}
        assert lanes["cpu"].width == 4
        assert lanes["media"].width == 2
        assert lanes["io"].width == 2
        for name in ("office.word", "office.powerpoint", "office.excel"):
            assert isinstance(lanes[name], StaLane)
            assert lanes[name].width == 1
        assert isinstance(lanes["cpu"], PoolLane)
    finally:
        for lane in lanes.values():
            lane.shutdown(wait=True)


def test_build_lanes_auto_cpu_width() -> None:
    lanes = build_lanes(cpu_workers=0)
    try:
        assert lanes["cpu"].width == default_cpu_workers()
    finally:
        for lane in lanes.values():
            lane.shutdown(wait=True)


def test_width_is_at_least_one() -> None:
    lane = PoolLane("io", 0)
    try:
        assert lane.width == 1
    finally:
        lane.shutdown(wait=True)


# --------------------------------------------------------------------------- #
# Capacity accounting
# --------------------------------------------------------------------------- #

def test_try_acquire_respects_the_width(pool) -> None:
    assert pool.slots_free() == 3
    assert [pool.try_acquire() for _ in range(4)] == [True, True, True, False]
    assert pool.active == 3
    assert pool.slots_free() == 0
    pool.release()
    assert pool.slots_free() == 1
    assert pool.try_acquire() is True


def test_submit_releases_the_slot(pool) -> None:
    assert pool.try_acquire() is True
    future = pool.submit(lambda: 42)
    assert future.result(TIMEOUT) == 42
    deadline = time.monotonic() + TIMEOUT
    while pool.active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert pool.active == 0


def test_submit_releases_the_slot_when_the_callable_raises(pool) -> None:
    assert pool.try_acquire() is True
    future = pool.submit(lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        future.result(TIMEOUT)
    deadline = time.monotonic() + TIMEOUT
    while pool.active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert pool.active == 0


def test_closed_lane_refuses_new_slots() -> None:
    lane = PoolLane("cpu", 2)
    lane.shutdown(wait=True)
    assert lane.closed is True
    assert lane.try_acquire() is False


# --------------------------------------------------------------------------- #
# Pool lane: real parallelism
# --------------------------------------------------------------------------- #

def test_pool_lane_runs_tasks_in_parallel(pool) -> None:
    barrier = threading.Barrier(3, timeout=TIMEOUT)
    recorder = Recorder()

    def task(tag: str) -> str:
        barrier.wait()
        return recorder.run(tag, hold=0.02)

    futures = []
    for i in range(3):
        assert pool.try_acquire() is True
        futures.append(pool.submit(task, f"t{i}"))
    assert sorted(f.result(TIMEOUT) for f in futures) == ["t0", "t1", "t2"]
    assert recorder.max_active == 3
    assert len(recorder.threads) == 3


def test_pool_lane_hooks_run_inline(pool) -> None:
    seen: list[int] = []
    pool.hooks.reset = lambda: seen.append(threading.get_ident())
    assert pool.reset_backend() is True
    assert seen == [threading.get_ident()]


def test_missing_hook_reports_false(pool) -> None:
    assert pool.reset_backend() is False
    assert pool.force_kill() is False


def test_a_failing_hook_is_swallowed(pool) -> None:
    def boom() -> None:
        raise RuntimeError("hook exploded")

    pool.hooks.reset = boom
    assert pool.reset_backend() is True  # reported as registered, the failure only logs


def test_shutdown_calls_the_shutdown_hook() -> None:
    lane = PoolLane("io", 1)
    called: list[str] = []
    lane.hooks.shutdown = lambda: called.append("shutdown")
    lane.shutdown(wait=True)
    assert called == ["shutdown"]


# --------------------------------------------------------------------------- #
# STA lane: one dedicated thread, strictly serial, FIFO
# --------------------------------------------------------------------------- #

def test_sta_lane_width_is_one(sta) -> None:
    assert sta.width == 1
    assert sta.try_acquire() is True
    assert sta.try_acquire() is False


def test_sta_lane_uses_one_dedicated_thread(sta) -> None:
    idents = {sta.run_now(threading.get_ident, TIMEOUT) for _ in range(4)}
    assert len(idents) == 1
    assert idents != {threading.get_ident()}
    assert sta.thread_ident == next(iter(idents))
    assert sta.on_lane_thread() is False
    assert sta.run_now(sta.on_lane_thread, TIMEOUT) is True


def test_sta_lane_is_strictly_serial_and_fifo(sta) -> None:
    recorder = Recorder()
    # The capacity bookkeeping is exercised separately; here we queue straight onto the lane
    # so that the FIFO order is produced by a single producer thread.
    futures = [sta.submit(recorder.run, f"t{i}", 0.01) for i in range(6)]
    assert [f.result(TIMEOUT) for f in futures] == [f"t{i}" for i in range(6)]
    assert recorder.order == [f"t{i}" for i in range(6)]
    assert recorder.max_active == 1
    assert len(recorder.threads) == 1


def test_sta_lane_runs_hooks_on_its_own_thread(sta) -> None:
    seen: list[int] = []
    sta.hooks.reset = lambda: seen.append(threading.get_ident())
    assert sta.reset_backend() is True
    assert seen == [sta.thread_ident]


def test_sta_lane_force_kill_runs_on_the_calling_thread(sta) -> None:
    """``force_kill`` must not queue behind a hung COM call (Section 4.6 cancellation)."""
    seen: list[int] = []
    sta.hooks.force_kill = lambda: seen.append(threading.get_ident())
    gate = threading.Event()
    busy = sta.submit(lambda: gate.wait(TIMEOUT))
    assert sta.force_kill() is True
    assert seen == [threading.get_ident()]
    gate.set()
    busy.result(TIMEOUT)


def test_sta_lane_propagates_exceptions_through_the_future(sta) -> None:
    future = sta.submit(lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        future.result(TIMEOUT)
    # the lane thread survives
    assert sta.run_now(lambda: "alive", TIMEOUT) == "alive"


def test_sta_lane_after_shutdown_rejects_work() -> None:
    lane = StaLane("office.excel")
    lane.shutdown(wait=True)
    assert lane.closed is True
    future = lane.submit(lambda: 1)
    with pytest.raises(RuntimeError):
        future.result(TIMEOUT)
    assert lane.shutdown(wait=True) is None  # idempotent


def test_sta_lane_shutdown_hook_runs_before_the_thread_stops() -> None:
    lane = StaLane("office.powerpoint")
    seen: list[int] = []
    lane.hooks.shutdown = lambda: seen.append(threading.get_ident())
    lane.shutdown(wait=True)
    assert seen == [lane.thread_ident]


def test_lane_base_class_is_abstract() -> None:
    lane = Lane("x", 1)
    with pytest.raises(NotImplementedError):
        lane.submit(lambda: None)
    with pytest.raises(NotImplementedError):
        lane.shutdown()
    assert isinstance(lane.hooks, LaneHooks)
