"""Engine tests (DESIGN 4.6 / 4.7 / 9.2) driven by the fake converters of ``conftest.py``.

Everything here is deterministic: no test sleeps for a fixed duration waiting for a state, it polls
the engine's own event stream through the ``engine`` harness instead.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from offconv import paths
from offconv.core import naming
from offconv.core.converter import Arity, Fidelity
from offconv.core.engine import sweep_stale_temps
from offconv.core.jobs import JobState
from offconv.core.naming import Collision, OutputMode, OutputPolicy

TEXT = "merhaba dünya\nikinci satır\n"


@pytest.fixture
def make_txt(tmp_path):
    """Create a small UTF-8 text file below ``tmp_path``."""
    def _make(name: str = "a.txt", text: str = TEXT) -> Path:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path
    return _make


@pytest.fixture
def simple(engine, fake_converters):
    """Register the default ``txt -> md`` converter and return the factory."""
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    return fake_converters


def states_of(harness, job_id: str) -> list[str]:
    return [e.payload["state"] for e in harness.events if e.job_id == job_id and e.kind == "state"]


# --------------------------------------------------------------------------- #
# The happy path
# --------------------------------------------------------------------------- #

def test_a_job_runs_commits_and_reports_done(engine, simple, make_txt, tmp_path) -> None:
    src = make_txt()
    (job,) = engine.run([src], "md")
    assert job.state is JobState.DONE
    assert job.outputs == (tmp_path / "a.md",)
    assert (tmp_path / "a.md").read_text(encoding="utf-8") == TEXT
    assert job.progress == 1.0
    assert job.size_in == src.stat().st_size
    assert job.size_out == job.size_in
    assert job.error is None
    assert engine.temp_leftovers(tmp_path) == []


def test_planned_outputs_are_known_before_anything_runs(engine, simple, make_txt, tmp_path) -> None:
    src = make_txt()
    (snapshot,) = engine.engine.submit([src], "md")
    assert snapshot.state is JobState.QUEUED
    assert snapshot.planned_outputs == (tmp_path / "a.md",)
    assert snapshot.route_text.startswith("TXT -> MD")
    assert snapshot.source_format == "txt"
    assert snapshot.target == "md"


def test_event_order_per_job(engine, simple, make_txt) -> None:
    (job,) = engine.run([make_txt()], "md")
    events = [e for e in engine.events_for(job.id) if e.kind in ("added", "state", "progress")]
    assert events[0].kind == "added"
    assert events[-1].kind == "state" and events[-1].payload["state"] == "done"
    assert states_of(engine, job.id) == ["preparing", "running", "verifying", "done"]


def test_batch_events_bracket_the_run(engine, simple, make_txt) -> None:
    engine.run([make_txt()], "md")
    kinds = [e.kind for e in engine.events]
    assert kinds.index("batch_started") < kinds.index("batch_done")
    payload = [e for e in engine.events if e.kind == "batch_done"][-1].payload
    assert payload["done"] == 1
    assert payload["failed"] == 0 and payload["cancelled"] == 0 and payload["skipped"] == 0
    assert len(payload["outputs"]) == 1


def test_progress_is_monotonic_within_zero_and_one(engine, simple, make_txt) -> None:
    (job,) = engine.run([make_txt()], "md", options={"steps": 8})
    fractions = [e.payload["fraction"] for e in engine.events_for(job.id) if e.kind == "progress"]
    fractions = [f for f in fractions if f is not None]
    assert fractions, "no progress was reported"
    assert all(0.0 <= f <= 1.0 for f in fractions)
    assert fractions == sorted(fractions)
    assert job.progress == 1.0


def test_two_jobs_keep_separate_outputs(engine, simple, make_txt, tmp_path) -> None:
    a = make_txt("a.txt", "A\n")
    b = make_txt("b.txt", "B\n")
    jobs = engine.run([a, b], "md")
    assert [j.state for j in jobs] == [JobState.DONE, JobState.DONE]
    assert (tmp_path / "a.md").read_text(encoding="utf-8") == "A\n"
    assert (tmp_path / "b.md").read_text(encoding="utf-8") == "B\n"


# --------------------------------------------------------------------------- #
# Lanes: widths and serialization
# --------------------------------------------------------------------------- #

def test_cpu_lane_runs_jobs_in_parallel_up_to_its_width(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    inputs = [make_txt(f"f{i}.txt") for i in range(4)]
    jobs = engine.run(inputs, "md", options={"sleep": 0.4, "steps": 8})
    assert all(j.state is JobState.DONE for j in jobs)
    assert fake_converters.calls.max_active == engine.engine.lanes["cpu"].width == 2


def test_sta_lane_is_strictly_serial(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "md", lane="office.word"))
    inputs = [make_txt(f"f{i}.txt") for i in range(3)]
    jobs = engine.run(inputs, "md", options={"sleep": 0.15})
    assert all(j.state is JobState.DONE for j in jobs)
    assert fake_converters.calls.max_active == 1
    assert len({c["thread"] for c in fake_converters.calls.calls}) == 1


def test_a_job_waits_when_its_lane_is_full(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "md", lane="office.word"))
    inputs = [make_txt(f"f{i}.txt") for i in range(3)]
    jobs = engine.run(inputs, "md", options={"sleep": 0.2})
    waited = [j for j in jobs if "waiting" in states_of(engine, j.id)]
    assert waited, "no job ever reported WAITING while the STA lane was busy"
    assert all("Word" in j.message or j.state is JobState.DONE for j in waited)


def test_the_job_lane_comes_from_the_capability(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("media_video", ["txt"], "md", lane="media"))
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    assert snapshot.lane == "media"


# --------------------------------------------------------------------------- #
# Cancellation
# --------------------------------------------------------------------------- #

def hanging_behavior(self, ctx, inputs, target, op, opts):
    """Write the temp sibling, then wait for the cancel token (no fixed sleeps)."""
    from offconv.core.converter import ConvertResult

    out = ctx.temp_output(ctx.planned_outputs[0])
    Path(paths.fs_path(out)).write_bytes(b"partial output")
    ctx.progress(0.5, "half way")
    while not ctx.cancel.is_set():
        time.sleep(0.01)
    ctx.check_cancel()
    return ConvertResult([out])


def test_cancelling_one_job_leaves_the_others_alone(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", behavior=hanging_behavior))
    engine.registry.register(fake_converters.make("data_tree", ["json"], "yaml"))
    slow = make_txt("slow.txt")
    fast = tmp_path / "fast.json"
    fast.write_text('{"a": 1}', encoding="utf-8")
    (slow_snap,) = engine.engine.submit([slow], "md")
    (fast_snap,) = engine.engine.submit([fast], "yaml")
    engine.engine.start()
    engine.wait_state(slow_snap.id, JobState.RUNNING, timeout=10)
    engine.engine.cancel(slow_snap.id)
    engine.wait_batch(10)
    assert engine.engine.get(slow_snap.id).state is JobState.CANCELLED
    assert engine.engine.get(fast_snap.id).state is JobState.DONE
    assert not (tmp_path / "slow.md").exists()
    assert engine.temp_leftovers(tmp_path) == []


def test_cancelling_a_queued_job_is_immediate(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    engine.engine.cancel(snapshot.id)
    job = engine.engine.get(snapshot.id)
    assert job.state is JobState.CANCELLED
    assert job.error is not None and job.error.kind == "cancelled"


def test_cancel_all_kills_a_running_child_process_within_two_seconds(engine, fake_converters,
                                                                     make_txt) -> None:
    import psutil

    engine.registry.register(fake_converters.make("media_video", ["txt"], "md"))
    (snapshot,) = engine.engine.submit([make_txt()], "md", options={"spawn_sleep": 30.0})
    engine.engine.start()
    calls = fake_converters.calls
    assert engine.wait_for(lambda: bool(calls.child_pids), 15.0), "the child process never started"
    pid = calls.child_pids[0]
    assert psutil.pid_exists(pid)
    started = time.monotonic()
    engine.engine.cancel(None)
    job = engine.wait_state(snapshot.id, JobState.CANCELLED, timeout=5.0)
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"cancel took {elapsed:.2f}s"
    assert job.error is not None and job.error.kind == "cancelled"
    deadline = time.monotonic() + 2.0
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not psutil.pid_exists(pid), "the spawned child survived cancel"


def test_cancel_leaves_no_temp_file_behind(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", behavior=hanging_behavior))
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    engine.engine.start()
    engine.wait_state(snapshot.id, JobState.RUNNING, timeout=10)
    assert engine.wait_for(lambda: bool(engine.temp_leftovers(tmp_path)), 10.0)
    engine.engine.cancel(None)
    engine.wait_state(snapshot.id, JobState.CANCELLED, timeout=5.0)
    assert engine.temp_leftovers(tmp_path) == []
    assert not (tmp_path / "a.md").exists()


def test_cancel_force_calls_the_office_lane_kill_hook(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "md", lane="office.word",
                                                 behavior=hanging_behavior))
    killed: list[str] = []
    engine.engine.lanes["office.word"].hooks.force_kill = lambda: killed.append("kill")
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    engine.engine.start()
    engine.wait_state(snapshot.id, JobState.RUNNING, timeout=10)
    engine.engine.cancel(None, force=True)
    engine.wait_state(snapshot.id, JobState.CANCELLED, timeout=5.0)
    assert killed == ["kill"]


# --------------------------------------------------------------------------- #
# Pause / resume
# --------------------------------------------------------------------------- #

def test_pause_holds_the_queue_and_resume_releases_it(engine, simple, make_txt) -> None:
    engine.engine.pause()
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    engine.engine.start()
    assert engine.engine.paused is True
    assert engine.wait_for(lambda: engine.engine.get(snapshot.id).state is not JobState.QUEUED, 0.4) is False
    assert engine.engine.get(snapshot.id).state is JobState.QUEUED
    engine.engine.resume()
    engine.wait_batch(10)
    assert engine.engine.get(snapshot.id).state is JobState.DONE


# --------------------------------------------------------------------------- #
# Retry policy and the watchdog
# --------------------------------------------------------------------------- #

def test_a_retryable_error_is_retried_once_and_resets_the_backend(engine, fake_converters,
                                                                  make_txt) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "md", lane="office.word"))
    resets: list[int] = []
    engine.engine.lanes["office.word"].hooks.reset = lambda: resets.append(1)
    (job,) = engine.run([make_txt()], "md", options={"fail_times": 1, "fail_retryable": True})
    assert job.state is JobState.DONE
    assert job.attempts == 2
    assert len(resets) == 1
    assert len(fake_converters.calls.for_converter("office_word")) == 2


def test_a_second_retryable_failure_gives_up(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "md", lane="office.word"))
    resets: list[int] = []
    engine.engine.lanes["office.word"].hooks.reset = lambda: resets.append(1)
    (job,) = engine.run([make_txt()], "md", options={"fail_times": 5, "fail_retryable": True})
    assert job.state is JobState.FAILED
    assert job.attempts == 2
    assert len(resets) == 1


def test_a_non_retryable_error_fails_immediately(engine, simple, make_txt, tmp_path) -> None:
    resets: list[int] = []
    engine.engine.lanes["cpu"].hooks.reset = lambda: resets.append(1)
    (job,) = engine.run([make_txt()], "md", options={"fail_times": 1, "fail_retryable": False})
    assert job.state is JobState.FAILED
    assert job.attempts == 1
    assert resets == []
    assert job.error is not None and job.error.message
    assert engine.temp_leftovers(tmp_path) == []


def test_the_watchdog_fails_an_overdue_step_with_kind_timeout(engine, fake_converters, make_txt,
                                                              tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", timeout_s=1))
    (job,) = engine.run([make_txt()], "md", options={"hang": True}, timeout=15.0)
    assert job.state is JobState.FAILED
    assert job.error is not None and job.error.kind == "timeout"
    assert job.attempts == 1, "a timeout must never be retried automatically"
    assert engine.temp_leftovers(tmp_path) == []


def test_office_steps_use_the_settings_timeout(engine, fake_converters, make_txt) -> None:
    engine.settings.office_timeout_s = 1
    engine.registry.register(fake_converters.make("office_word", ["txt"], "md", lane="office.word",
                                                 timeout_s=600))
    (job,) = engine.run([make_txt()], "md", options={"hang": True}, timeout=15.0)
    assert job.state is JobState.FAILED
    assert job.error.kind == "timeout"


# --------------------------------------------------------------------------- #
# Atomic commit and verification
# --------------------------------------------------------------------------- #

def failing_behavior(self, ctx, inputs, target, op, opts):
    """Write a temp sibling and then blow up (the engine must clean it up)."""
    from offconv.core.errors import ConversionError

    out = ctx.temp_output(ctx.planned_outputs[0])
    Path(paths.fs_path(out)).write_bytes(b"half written")
    raise ConversionError("boom", kind="generic")


def test_failure_leaves_no_temp_file_and_no_final_file(engine, fake_converters, make_txt,
                                                       tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", behavior=failing_behavior))
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.FAILED
    assert engine.temp_leftovers(tmp_path) == []
    assert not (tmp_path / "a.md").exists()


def test_verification_failure_marks_the_job_failed(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("data_tree", ["txt"], "json"))
    (job,) = engine.run([make_txt()], "json", options={"garbage": True})
    assert job.state is JobState.FAILED
    assert job.error is not None and job.error.kind == "verify"
    assert not (tmp_path / "a.json").exists()
    assert engine.temp_leftovers(tmp_path) == []


def test_a_converter_that_produces_nothing_fails_verification(engine, fake_converters, make_txt) -> None:
    def empty(self, ctx, inputs, target, op, opts):
        from offconv.core.converter import ConvertResult

        return ConvertResult([])

    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", behavior=empty))
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.FAILED
    assert job.error.kind == "verify"


def test_the_final_file_is_only_created_by_the_commit(engine, fake_converters, make_txt,
                                                      tmp_path) -> None:
    seen: list[bool] = []

    def peeking(self, ctx, inputs, target, op, opts):
        from offconv.core.converter import ConvertResult

        out = ctx.temp_output(ctx.planned_outputs[0])
        Path(paths.fs_path(out)).write_text(TEXT, encoding="utf-8")
        seen.append((tmp_path / "a.md").exists())
        assert naming.is_temp_path(Path(out))
        return ConvertResult([out])

    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", behavior=peeking))
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.DONE
    assert seen == [False]
    assert (tmp_path / "a.md").exists()


def test_sweep_stale_temps_removes_only_old_leftovers(tmp_path) -> None:
    fresh = tmp_path / f"a{naming.TEMP_MARKER}abcdef12.md"
    stale = tmp_path / f"b{naming.TEMP_MARKER}abcdef12.md"
    keep = tmp_path / "c.md"
    for path in (fresh, stale, keep):
        path.write_text("x", encoding="utf-8")
    import os

    old = time.time() - 3 * 24 * 3600
    os.utime(stale, (old, old))
    assert sweep_stale_temps([tmp_path]) == 1
    assert fresh.exists() and keep.exists() and not stale.exists()


# --------------------------------------------------------------------------- #
# Chains, 1:n and n:1
# --------------------------------------------------------------------------- #

def test_a_chain_runs_both_steps_and_keeps_no_intermediate(engine, fake_converters, make_txt,
                                                           tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "html", hub=True))
    engine.registry.register(fake_converters.make("pdf_from", ["html"], "md"))
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.DONE
    assert job.route.converter_ids == ("text_markup", "pdf_from")
    assert job.step_count == 2
    assert len(fake_converters.calls.for_converter("text_markup")) == 1
    assert len(fake_converters.calls.for_converter("pdf_from")) == 1
    assert (tmp_path / "a.md").read_text(encoding="utf-8") == TEXT
    assert list(tmp_path.glob("*.html")) == []
    assert engine.temp_leftovers(tmp_path) == []


def test_one_to_many_writes_into_one_folder(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("pdf_render", ["txt"], "md", arity=Arity.ONE_TO_MANY))
    (job,) = engine.run([make_txt()], "md", options={"outputs": 3})
    assert job.state is JobState.DONE
    folder = tmp_path / "a_md"
    assert folder.is_dir()
    assert sorted(p.name for p in folder.iterdir()) == ["a_001.md", "a_002.md", "a_003.md"]
    assert len(job.outputs) == 3
    assert engine.temp_leftovers(tmp_path) == []


def test_many_to_one_groups_every_input_into_one_job(engine, fake_converters, make_txt,
                                                     tmp_path) -> None:
    engine.registry.register(fake_converters.make("pdf_from", ["txt"], "md", arity=Arity.MANY_TO_ONE))
    inputs = [make_txt(f"f{i}.txt") for i in range(3)]
    jobs = engine.run(inputs, "md", combine=True)
    assert len(jobs) == 1
    job = jobs[0]
    assert job.state is JobState.DONE
    assert len(job.inputs) == 3
    assert job.outputs == (tmp_path / "f0_merged.md",)
    assert len(fake_converters.calls.calls) == 1


def test_combine_without_a_many_to_one_route_keeps_one_job_per_file(engine, simple, make_txt) -> None:
    inputs = [make_txt(f"f{i}.txt") for i in range(2)]
    jobs = engine.run(inputs, "md", combine=True)
    assert len(jobs) == 2
    assert all(j.state is JobState.DONE for j in jobs)


# --------------------------------------------------------------------------- #
# Input expansion
# --------------------------------------------------------------------------- #

def test_folder_expansion_is_recursive_by_default(engine, simple, make_txt, tmp_path) -> None:
    make_txt("tree/a.txt")
    make_txt("tree/sub/b.txt")
    jobs = engine.run([tmp_path / "tree"], "md")
    assert len(jobs) == 2
    assert {j.inputs[0].name for j in jobs} == {"a.txt", "b.txt"}
    assert all(j.state is JobState.DONE for j in jobs)


def test_folder_expansion_can_stay_shallow(engine, simple, make_txt, tmp_path) -> None:
    make_txt("tree/a.txt")
    make_txt("tree/sub/b.txt")
    jobs = engine.run([tmp_path / "tree"], "md", recurse=False)
    assert [j.inputs[0].name for j in jobs] == ["a.txt"]


def test_duplicate_inputs_are_collapsed(engine, simple, make_txt, tmp_path) -> None:
    src = make_txt("tree/a.txt")
    jobs = engine.run([tmp_path / "tree", src], "md")
    assert len(jobs) == 1


def test_turkish_and_long_paths_run_end_to_end(engine, simple, make_txt, paths_unicode) -> None:
    unicode_path, long_path = paths_unicode(make_txt())
    jobs = engine.run([unicode_path, long_path], "md", timeout=30.0)
    assert [j.state for j in jobs] == [JobState.DONE, JobState.DONE]
    for job in jobs:
        output = job.outputs[0]
        assert output.suffix == ".md"
        assert Path(paths.fs_path(output)).read_text(encoding="utf-8") == TEXT
        assert engine.temp_leftovers(output.parent) == []


def test_temp_leftovers_are_not_picked_up_as_inputs(engine, simple, make_txt, tmp_path) -> None:
    make_txt("tree/a.txt")
    make_txt(f"tree/b{naming.TEMP_MARKER}deadbeef.txt")
    jobs = engine.run([tmp_path / "tree"], "md")
    assert [j.inputs[0].name for j in jobs] == ["a.txt"]


# --------------------------------------------------------------------------- #
# SKIPPED jobs
# --------------------------------------------------------------------------- #

def test_an_unroutable_input_is_skipped_with_a_reason(engine, simple, make_txt) -> None:
    (job,) = engine.run([make_txt()], "png")
    assert job.state is JobState.SKIPPED
    assert job.error is not None and job.error.code == "no_route"
    assert job.message


def test_a_missing_backend_is_reported_on_the_skipped_job(engine, fake_converters, fake_backends,
                                                          make_txt) -> None:
    engine.registry.register(fake_converters.make("media_video", ["txt"], "md", requires=("ffmpeg",)))
    fake_backends.force("ffmpeg", False)
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.SKIPPED
    assert job.error.kind == "backend_missing"
    assert job.route is not None and job.route.missing_backends == ("ffmpeg",)


def test_a_missing_file_is_skipped(engine, simple, tmp_path) -> None:
    (job,) = engine.run([tmp_path / "nope.txt"], "md")
    assert job.state is JobState.SKIPPED
    assert job.error.kind == "input"


def test_skipped_jobs_are_counted_in_the_batch(engine, simple, make_txt) -> None:
    engine.engine.submit([make_txt("good.txt")], "md")
    engine.engine.submit([make_txt("bad.txt")], "png")
    engine.engine.start()
    payload = engine.wait_batch(10)
    assert payload["done"] == 1 and payload["skipped"] == 1


def test_an_existing_output_is_skipped_with_the_skip_policy(engine, simple, make_txt, tmp_path) -> None:
    (tmp_path / "a.md").write_text("already here", encoding="utf-8")
    policy = OutputPolicy(collision=Collision.SKIP)
    (job,) = engine.run([make_txt()], "md", output_policy=policy)
    assert job.state is JobState.SKIPPED
    assert job.error.code == "output_exists"
    assert (tmp_path / "a.md").read_text(encoding="utf-8") == "already here"


def test_rename_collision_within_one_batch(engine, simple, make_txt, tmp_path) -> None:
    a = make_txt("dir_a/x.txt", "A\n")
    b = make_txt("dir_b/x.txt", "B\n")
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=tmp_path / "out", mirror_tree=False)
    jobs = engine.run([a, b], "md", output_policy=policy)
    assert all(j.state is JobState.DONE for j in jobs)
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert names == ["x (1).md", "x.md"]
    assert engine.temp_leftovers(tmp_path / "out") == []


# --------------------------------------------------------------------------- #
# Queue management
# --------------------------------------------------------------------------- #

def test_retry_requeues_a_failed_job(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    (job,) = engine.run([make_txt()], "md", options={"fail_times": 1})
    assert job.state is JobState.FAILED
    engine.engine.retry(job.id)
    again = engine.wait_state(job.id, JobState.DONE, timeout=10)
    assert again.state is JobState.DONE
    assert again.attempts == 1
    assert (tmp_path / "a.md").exists()


def test_retry_ignores_a_running_job(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    assert engine.engine.retry(snapshot.id) is None
    assert engine.engine.retry("nosuchid") is None


def test_remove_drops_a_queued_job(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    assert engine.engine.remove(snapshot.id) is True
    assert engine.engine.get(snapshot.id) is None
    assert engine.engine.remove(snapshot.id) is False
    assert any(e.kind == "removed" for e in engine.events)


def test_clear_finished_keeps_pending_jobs(engine, simple, make_txt) -> None:
    engine.run([make_txt("a.txt")], "md")
    engine.engine.submit([make_txt("b.txt")], "md")
    assert engine.engine.clear_finished() == 1
    assert len(engine.engine.jobs()) == 1


def test_set_target_reresolves_a_queued_job(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    engine.registry.register(fake_converters.make("data_tabular", ["txt"], "csv"))
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    (updated,) = engine.engine.set_target([snapshot.id], "csv", None)
    assert updated.target == "csv"
    assert updated.state is JobState.QUEUED
    assert updated.route.converter_ids == ("data_tabular",)
    assert updated.planned_outputs == (tmp_path / "a.csv",)
    engine.engine.start()
    engine.wait_batch(10)
    assert (tmp_path / "a.csv").exists()
    assert not (tmp_path / "a.md").exists()


def test_set_target_to_an_unroutable_format_skips_the_job(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    (updated,) = engine.engine.set_target([snapshot.id], "png", None)
    assert updated.state is JobState.SKIPPED
    assert updated.error.code == "no_route"
    # ... and back again
    (restored,) = engine.engine.set_target([snapshot.id], "md", None)
    assert restored.state is JobState.QUEUED


def test_set_options_revalidates(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    (updated,) = engine.engine.set_options([snapshot.id], {"quality": 55})
    assert updated.options["text_markup"]["quality"] == 55
    (clamped,) = engine.engine.set_options([snapshot.id], {"quality": 5000})
    assert clamped.options["text_markup"]["quality"] == 80   # invalid value falls back to the default


def test_an_unknown_option_is_dropped_with_a_warning(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md", options={"no_such_option": 1})
    assert any(w.startswith("opt:unknown:") for w in snapshot.warnings)


def test_preflight_reports_queued_warnings(engine, simple, make_txt) -> None:
    (snapshot,) = engine.engine.submit([make_txt()], "md", options={"no_such_option": 1})
    assert snapshot.id in engine.engine.preflight()


def test_batch_progress_reports_counts(engine, simple, make_txt) -> None:
    engine.engine.submit([make_txt("a.txt")], "md")
    engine.engine.submit([make_txt("b.txt")], "md")
    before = engine.engine.batch_progress()
    assert before["total"] == 2 and before["queued"] == 2 and before["fraction"] == 0.0
    engine.engine.start()
    engine.wait_batch(10)
    after = engine.engine.batch_progress()
    assert after["done"] == 2
    assert after["fraction"] == pytest.approx(1.0)


def test_wait_idle_returns_true_once_everything_is_terminal(engine, simple, make_txt) -> None:
    engine.engine.submit([make_txt()], "md")
    engine.engine.start()
    assert engine.engine.wait_idle(10.0) is True
    assert engine.engine.running is False


def test_jobs_are_returned_in_submit_order(engine, simple, make_txt) -> None:
    ids = [engine.engine.submit([make_txt(f"f{i}.txt")], "md")[0].id for i in range(3)]
    assert [j.id for j in engine.engine.jobs()] == ids


def test_submit_requires_a_target(engine, simple, make_txt) -> None:
    with pytest.raises(ValueError):
        engine.engine.submit([make_txt()], None)


def test_submit_after_shutdown_raises(engine, simple, make_txt) -> None:
    engine.engine.shutdown(wait=True)
    with pytest.raises(RuntimeError):
        engine.engine.submit([make_txt()], "md")


def test_shutdown_removes_the_session_temp(engine, simple, make_txt) -> None:
    engine.run([make_txt()], "md")
    engine.engine.shutdown(wait=True)
    assert not engine.session_tmp.exists()


def test_a_broken_sink_never_stops_the_engine(engine, simple, make_txt) -> None:
    original = engine.engine.sink

    def angry(event):
        original(event)
        raise RuntimeError("sink is broken")

    engine.engine.sink = angry
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.DONE


# --------------------------------------------------------------------------- #
# Presets
# --------------------------------------------------------------------------- #

def test_a_preset_supplies_target_and_options(engine, fake_converters, make_txt, tmp_path) -> None:
    from offconv.core.presets import Preset

    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    preset = Preset(id="txt-md", name={"en": "Text to Markdown"}, target="md",
                    options={"text_markup": {"tag": "from-preset"}})
    (snapshot,) = engine.engine.submit([make_txt()], None, preset=preset)
    assert snapshot.target == "md"
    assert snapshot.preset_id == "txt-md"
    assert snapshot.options["text_markup"]["tag"] == "from-preset"
    engine.engine.start()
    engine.wait_batch(10)
    assert (tmp_path / "a.md").exists()


def test_a_preset_output_policy_is_applied(engine, fake_converters, make_txt, tmp_path) -> None:
    from offconv.core.presets import Preset

    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    policy = OutputPolicy(mode=OutputMode.SUBDIR, subdir_name="converted")
    preset = Preset(id="txt-md", name={"en": "Text to Markdown"}, target="md", output=policy)
    (job,) = engine.run([make_txt()], None, preset=preset)
    assert job.state is JobState.DONE
    assert job.outputs == (tmp_path / "converted" / "a.md",)


def test_route_fidelity_is_visible_on_the_snapshot(engine, fake_converters, make_txt) -> None:
    engine.registry.register(fake_converters.make("office_mupdf", ["txt"], "md",
                                                 fidelity=Fidelity.BASIC))
    (snapshot,) = engine.engine.submit([make_txt()], "md")
    assert snapshot.fidelity is Fidelity.BASIC
    assert snapshot.available is True


# --------------------------------------------------------------------------- #
# Real converters: the commit and verification regressions of Section 4.7
# --------------------------------------------------------------------------- #

@pytest.fixture
def real_engine(engine):
    """The harness with the real converter registry instead of the fakes.

    The Office and LibreOffice backends are pinned unavailable: these tests must never start a COM
    server (that is what the ``office`` marker is for), so every route stays inside Python.
    """
    for backend in ("office.word", "office.powerpoint", "office.excel", "libreoffice"):
        engine.backends.force(backend, False)
    engine.registry.load()
    return engine


def into_out(tmp_path: Path) -> OutputPolicy:
    """Write every output into ``tmp_path/out`` so the inputs are never touched."""
    return OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=tmp_path / "out", mirror_tree=False)


def test_a_password_protected_archive_is_not_reported_as_failed(real_engine, make_txt, tmp_path) -> None:
    """VERIFYING cannot list an AES-256 7z without the password; the job is still DONE."""
    py7zr = pytest.importorskip("py7zr")
    (job,) = real_engine.run([make_txt("gizli.txt")], "7z", output_policy=into_out(tmp_path),
                             options={"password": "s3cret"})
    assert job.state is JobState.DONE, job.message
    out = tmp_path / "out" / "gizli_merged.7z"          # archive creation is MANY_TO_ONE
    assert job.outputs == (out,) and out.stat().st_size > 0
    with pytest.raises(py7zr.exceptions.PasswordRequired), py7zr.SevenZipFile(str(out), "r") as archive:
        archive.getnames()
    with py7zr.SevenZipFile(str(out), "r", password="s3cret") as archive:
        assert archive.getnames() == ["gizli.txt"]
    assert real_engine.temp_leftovers(tmp_path / "out") == []


def test_extraction_reproduces_the_archive_tree(real_engine, tmp_path) -> None:
    """A ONE_TO_MANY commit keeps every produced file where the converter put it."""
    import zipfile

    archive = tmp_path / "arsiv.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("okubeni.txt", "kök")
        zf.writestr("belgeler/rapor.txt", "rapor")
        zf.writestr("belgeler/alt/rapor.txt", "derin")      # same base name, different folder
    (job,) = real_engine.run([archive], "folder", op="extract", output_policy=into_out(tmp_path),
                             options={"flatten_root": False})
    assert job.state is JobState.DONE, job.message
    root = tmp_path / "out" / "arsiv"
    tree = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert tree == ["belgeler/alt/rapor.txt", "belgeler/rapor.txt", "okubeni.txt"]
    assert (root / "belgeler" / "alt" / "rapor.txt").read_text(encoding="utf-8") == "derin"
    assert (root / "belgeler" / "rapor.txt").read_text(encoding="utf-8") == "rapor"
    assert sorted(job.outputs) == sorted(root / name for name in tree)
    assert real_engine.temp_leftovers(tmp_path / "out") == []


def test_a_per_sheet_csv_in_cp1254_reaches_done(real_engine, fixture, tmp_path) -> None:
    """ONE_TO_MANY verification uses the options the converter ran with, not an empty expectation."""
    from offconv.core.verify import verify_output

    (job,) = real_engine.run([fixture("sample.xlsx")], "csv", output_policy=into_out(tmp_path),
                             options={"sheet": "all", "output_encoding": "cp1254"})
    assert job.state is JobState.DONE, job.message
    files = sorted(Path(p) for p in job.outputs)
    assert len(files) == 2 and all(p.parent == tmp_path / "out" / "sample_csv" for p in files)
    for path in files:
        raw = path.read_bytes()
        with pytest.raises(UnicodeDecodeError):
            raw.decode("utf-8")                             # really cp1254, not UTF-8
        assert verify_output(path, "csv", {}) != []          # what an empty expectation reported
        assert verify_output(path, "csv", {"output_encoding": "cp1254"}) == []
    assert "şehir" in files[0].read_bytes().decode("cp1254")
    assert real_engine.temp_leftovers(tmp_path / "out") == []


# --------------------------------------------------------------------------- #
# Companion folders (the ``<page>_files`` folder of a Word / Excel HTML export)
# --------------------------------------------------------------------------- #

PNG_BYTES = b"\x89PNG\r\n\x1a\n fake image"


def html_with_side_folder(suffix: str = "_files", *, empty_page: bool = False):
    """Mimic Word's filtered HTML: a scratch page plus ``<scratch stem><suffix>`` pointing back at it."""
    def behavior(self, ctx, inputs, target, op, opts):
        return _write_html_with_side_folder(ctx, suffix, empty_page)
    return behavior


def _write_html_with_side_folder(ctx, suffix: str, empty_page: bool):
    from offconv.core.converter import ConvertResult

    page = ctx.scratch(".html")
    folder = page.parent / (page.stem + suffix)
    Path(paths.fs_path(folder)).mkdir()
    (Path(paths.fs_path(folder)) / "image001.png").write_bytes(PNG_BYTES)
    (Path(paths.fs_path(folder)) / "filelist.xml").write_text(
        f'<xml><o:MainFile HRef="../{page.name}"/><o:File HRef="image001.png"/></xml>', encoding="utf-8")
    body = "" if empty_page else (
        f'<html><head><meta charset="utf-8"><link rel=File-List href="{folder.name}/filelist.xml"></head>'
        f'<body><p>merhaba</p><img src="{folder.name}/image001.png"></body></html>')
    Path(paths.fs_path(page)).write_text(body, encoding="utf-8")
    return ConvertResult([page], companions=[folder])


@pytest.fixture
def html_side(engine, fake_converters):
    engine.registry.register(fake_converters.make("office_word", ["txt"], "html", behavior=html_with_side_folder()))
    return engine


def _referenced_folder(page: Path) -> Path:
    """The folder the page's ``<img src>`` points at, resolved like a browser would."""
    import re
    from urllib.parse import unquote

    src = re.search(r'<img src="([^"]+)"', page.read_text(encoding="utf-8")).group(1)
    return page.parent / Path(unquote(src)).parent


def test_the_side_folder_travels_with_the_page(html_side, make_txt, tmp_path) -> None:
    (job,) = html_side.run([make_txt()], "html")
    assert job.state is JobState.DONE, job.message
    page, folder = tmp_path / "a.html", tmp_path / "a_files"
    assert job.outputs == (page,)
    assert (folder / "image001.png").read_bytes() == PNG_BYTES
    assert _referenced_folder(page) == folder
    assert 'href="a_files/filelist.xml"' in page.read_text(encoding="utf-8")
    assert 'HRef="../a.html"' in (folder / "filelist.xml").read_text(encoding="utf-8")
    assert job.warnings == ()
    assert html_side.temp_leftovers(tmp_path) == []
    assert not (html_side.session_tmp / job.id).exists()


def test_a_dotted_side_folder_keeps_its_suffix(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "html",
                                                  behavior=html_with_side_folder(".files")))
    (job,) = engine.run([make_txt()], "html")
    assert job.state is JobState.DONE, job.message
    assert (tmp_path / "a.files" / "image001.png").is_file()
    assert _referenced_folder(tmp_path / "a.html") == tmp_path / "a.files"


def test_a_renamed_page_renames_its_side_folder(html_side, make_txt, tmp_path) -> None:
    (tmp_path / "a.html").write_text("older page", encoding="utf-8")
    (tmp_path / "a_files").mkdir()
    (tmp_path / "a_files" / "old.png").write_bytes(b"old")
    (job,) = html_side.run([make_txt()], "html")
    assert job.state is JobState.DONE, job.message
    page, folder = tmp_path / "a (1).html", tmp_path / "a (1)_files"
    assert job.outputs == (page,)
    assert (folder / "image001.png").read_bytes() == PNG_BYTES
    assert _referenced_folder(page) == folder
    assert 'src="a%20(1)_files/image001.png"' in page.read_text(encoding="utf-8")
    assert 'HRef="../a%20(1).html"' in (folder / "filelist.xml").read_text(encoding="utf-8")
    # the earlier export is left alone
    assert (tmp_path / "a.html").read_text(encoding="utf-8") == "older page"
    assert sorted(p.name for p in (tmp_path / "a_files").iterdir()) == ["old.png"]
    assert html_side.temp_leftovers(tmp_path) == []


def test_a_taken_folder_name_is_not_overwritten_under_rename(html_side, make_txt, tmp_path) -> None:
    (tmp_path / "a_files").mkdir()                      # a stray folder without its page
    (tmp_path / "a_files" / "keep.txt").write_text("mine", encoding="utf-8")
    (job,) = html_side.run([make_txt()], "html")
    assert job.state is JobState.DONE, job.message
    page = tmp_path / "a.html"
    assert _referenced_folder(page) == tmp_path / "a_files (1)"
    assert (tmp_path / "a_files (1)" / "image001.png").is_file()
    assert sorted(p.name for p in (tmp_path / "a_files").iterdir()) == ["keep.txt"]


def test_overwrite_replaces_the_old_side_folder(html_side, make_txt, tmp_path) -> None:
    (tmp_path / "a.html").write_text("older page", encoding="utf-8")
    (tmp_path / "a_files").mkdir()
    (tmp_path / "a_files" / "stale.png").write_bytes(b"old")
    policy = OutputPolicy(collision=Collision.OVERWRITE)
    (job,) = html_side.run([make_txt()], "html", output_policy=policy)
    assert job.state is JobState.DONE, job.message
    assert sorted(p.name for p in (tmp_path / "a_files").iterdir()) == ["filelist.xml", "image001.png"]
    assert _referenced_folder(tmp_path / "a.html") == tmp_path / "a_files"
    assert html_side.temp_leftovers(tmp_path) == []


def test_a_non_ascii_page_name_is_percent_encoded(html_side, make_txt, tmp_path) -> None:
    (job,) = html_side.run([make_txt("İnsan Etkileşimi.txt")], "html")
    assert job.state is JobState.DONE, job.message
    page = tmp_path / "İnsan Etkileşimi.html"
    folder = tmp_path / "İnsan Etkileşimi_files"
    assert (folder / "image001.png").is_file()
    text = page.read_text(encoding="utf-8")
    assert "%C4%B0nsan%20Etkile%C5%9Fimi_files/image001.png" in text
    assert _referenced_folder(page) == folder


def test_two_pages_in_one_batch_keep_their_own_folders(html_side, make_txt, tmp_path) -> None:
    a = make_txt("dir_a/x.txt", "A\n")
    b = make_txt("dir_b/x.txt", "B\n")
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=tmp_path / "out", mirror_tree=False)
    jobs = html_side.run([a, b], "html", output_policy=policy)
    assert all(j.state is JobState.DONE for j in jobs)
    out = tmp_path / "out"
    assert sorted(p.name for p in out.iterdir()) == ["x (1).html", "x (1)_files", "x.html", "x_files"]
    for job in jobs:
        page = job.outputs[0]
        assert _referenced_folder(page) == out / (page.stem + "_files")
    assert html_side.temp_leftovers(out) == []


def test_a_failed_verification_leaves_no_side_folder(engine, fake_converters, make_txt, tmp_path) -> None:
    engine.registry.register(fake_converters.make("office_word", ["txt"], "html",
                                                  behavior=html_with_side_folder(empty_page=True)))
    (job,) = engine.run([make_txt()], "html")
    assert job.state is JobState.FAILED
    assert job.error.kind == "verify"
    assert not (tmp_path / "a.html").exists() and not (tmp_path / "a_files").exists()
    assert engine.temp_leftovers(tmp_path) == []


# --------------------------------------------------------------------------- #
# Where the output is written: OS failures keep their specific code
# --------------------------------------------------------------------------- #

def _raising(exc: BaseException):
    def behavior(self, ctx, inputs, target, op, opts):
        out = ctx.temp_output(ctx.planned_outputs[0])
        Path(paths.fs_path(out)).write_bytes(b"half written")
        raise exc

    return behavior


def _disk_full() -> OSError:
    import errno

    return OSError(errno.ENOSPC, "No space left on device")


def _sharing_violation() -> OSError:
    exc = OSError(13, "The process cannot access the file because it is being used by another process")
    exc.winerror = 32
    return exc


@pytest.mark.parametrize("make_exc, code, kind", [
    (_disk_full, "disk_full", "output"),
    (_sharing_violation, "output_locked", "output"),
    (lambda: PermissionError(13, "Access is denied"), "output_locked", "output"),
    (MemoryError, "out_of_memory", "generic"),
])
def test_os_failures_during_a_step_keep_their_code(engine, fake_converters, make_txt, tmp_path,
                                                   make_exc, code, kind) -> None:
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md", behavior=_raising(make_exc())))
    (job,) = engine.run([make_txt()], "md")
    assert job.state is JobState.FAILED
    assert job.error is not None and job.error.code == code and job.error.kind == kind
    assert engine.temp_leftovers(tmp_path) == []
