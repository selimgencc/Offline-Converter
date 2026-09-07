"""History tests (DESIGN 4.8 / 9.2): insert, query, prune, target counts, output folders."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from offconv import paths
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.history import History
from offconv.core.jobs import Job, JobState, new_job_id
from offconv.core.naming import OutputPolicy


def snapshot(*, source: str = "pptx", target: str = "pdf", op: str | None = None,
             state: JobState = JobState.DONE, inputs=("sample.pptx",), outputs=(r"D:/out/sample.pdf",),
             preset: str | None = None, finished_at: float = 2.0, error=None, job_id: str | None = None,
             options=None):
    job = Job(id=job_id or new_job_id(), inputs=[Path(p) for p in inputs], source_format=source,
              category=F.category_of(source), target=target, op=op, route=None,  # type: ignore[arg-type]
              options=options or {"office_powerpoint": {"layout": "slides"}},
              output_policy=OutputPolicy(), preset_id=preset, planned_outputs=[Path(p) for p in outputs])
    job.state = state
    job.outputs = [Path(p) for p in outputs]
    job.queued_at = 1.0
    job.started_at = 1.0
    job.finished_at = finished_at
    job.size_in = 1024
    job.size_out = 512
    job.error = error
    return job.snapshot()


@pytest.fixture
def history(settings_path):
    """A ``History`` on the redirected config directory (never the real profile)."""
    store = History(paths.history_db())
    try:
        yield store
    finally:
        store.close()


# --------------------------------------------------------------------------- #
# The database file
# --------------------------------------------------------------------------- #

def test_the_database_is_created_under_the_config_directory(history, tmp_path) -> None:
    assert history.path == paths.history_db()
    assert history.path.is_file()
    assert tmp_path in history.path.parents


def test_the_parent_directory_is_created(tmp_path) -> None:
    store = History(tmp_path / "deep" / "nested" / "history.db")
    try:
        assert store.path.is_file()
    finally:
        store.close()


def test_the_schema_has_the_three_tables(history) -> None:
    con = sqlite3.connect(str(history.path))
    try:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        con.close()
    assert {"jobs", "target_counts", "output_dirs"} <= names
    assert "jobs_finished" in indexes


def test_opening_an_existing_database_twice_is_fine(tmp_path) -> None:
    path = tmp_path / "history.db"
    first = History(path)
    first.add(snapshot())
    first.close()
    second = History(path)
    try:
        assert second.count() == 1
    finally:
        second.close()


def test_close_is_idempotent(tmp_path) -> None:
    store = History(tmp_path / "history.db")
    store.close()
    store.close()


# --------------------------------------------------------------------------- #
# Inserting
# --------------------------------------------------------------------------- #

def test_a_finished_job_is_recorded(history) -> None:
    snap = snapshot()
    history.add(snap)
    assert history.count() == 1
    row = history.get(snap.id)
    assert row is not None
    assert row["status"] == "done"
    assert row["source_format"] == "pptx" and row["target"] == "pdf"
    assert row["inputs"] == ["sample.pptx"]
    assert row["outputs"] == [str(Path(r"D:/out/sample.pdf"))]
    assert row["options"] == {"office_powerpoint": {"layout": "slides"}}
    assert row["size_in"] == 1024 and row["size_out"] == 512
    assert row["duration"] == pytest.approx(1.0)
    assert row["error"] is None


def test_a_failed_job_keeps_its_error(history) -> None:
    error = errors.backend_missing("ffmpeg")
    snap = snapshot(state=JobState.FAILED, outputs=(), error=error)
    history.add(snap)
    row = history.get(snap.id)
    assert row["status"] == "failed"
    assert row["error"]["kind"] == "backend_missing"
    assert row["error"]["message"] == error.message
    assert row["outputs"] == []


def test_the_same_id_is_replaced_not_duplicated(history) -> None:
    first = snapshot(job_id="abcdefgh", state=JobState.FAILED, outputs=())
    history.add(first)
    history.add(snapshot(job_id="abcdefgh", state=JobState.DONE))
    assert history.count() == 1
    assert history.get("abcdefgh")["status"] == "done"


def test_get_of_an_unknown_id(history) -> None:
    assert history.get("nosuchid") is None
    assert history.rerun_payload("nosuchid") is None


def test_rerun_payload_is_ready_for_submit(history) -> None:
    snap = snapshot(op="handouts", preset="handout-6")
    history.add(snap)
    payload = history.rerun_payload(snap.id)
    assert payload == {
        "inputs": [Path("sample.pptx")],
        "target": "pdf",
        "op": "handouts",
        "options": {"office_powerpoint": {"layout": "slides"}},
        "preset": "handout-6",
    }


# --------------------------------------------------------------------------- #
# Querying
# --------------------------------------------------------------------------- #

def test_recent_returns_the_newest_first(history) -> None:
    old = snapshot(inputs=("old.pptx",), finished_at=10.0)
    new = snapshot(inputs=("new.pptx",), finished_at=20.0)
    history.add(old)
    history.add(new)
    assert [r["id"] for r in history.recent(10)] == [new.id, old.id]


def test_recent_honours_the_limit(history) -> None:
    for i in range(5):
        history.add(snapshot(inputs=(f"f{i}.pptx",), finished_at=float(i)))
    assert len(history.recent(2)) == 2


def test_recent_can_be_filtered(history) -> None:
    a = snapshot(inputs=("ders-1.pptx",), outputs=(r"D:/out/ders-1.pdf",))
    b = snapshot(inputs=("bütçe.xlsx",), source="xlsx", target="csv", outputs=(r"D:/out/bütçe.csv",),
                 preset="csv-xlsx")
    history.add(a)
    history.add(b)
    assert [r["id"] for r in history.recent(10, "ders")] == [a.id]
    assert [r["id"] for r in history.recent(10, "bütçe")] == [b.id]
    assert [r["id"] for r in history.recent(10, "csv-xlsx")] == [b.id]
    assert [r["id"] for r in history.recent(10, "xlsx")] == [b.id]
    assert history.recent(10, "nothing-matches-this") == []


# --------------------------------------------------------------------------- #
# Target counts (the input of registry.suggest)
# --------------------------------------------------------------------------- #

def test_target_counts_are_bumped_for_done_jobs_only(history) -> None:
    history.add(snapshot(source="jpg", target="png"))
    history.add(snapshot(source="jpg", target="png"))
    history.add(snapshot(source="jpg", target="webp", state=JobState.FAILED, outputs=()))
    history.add(snapshot(source="jpg", target="pdf", state=JobState.CANCELLED, outputs=()))
    assert history.target_counts("jpg") == {("png", None): 2}
    assert history.top_targets("jpg") == [("png", None, 2)]


def test_top_targets_is_ordered_by_count(history) -> None:
    for _ in range(3):
        history.add(snapshot(source="pdf", target="png"))
    for _ in range(5):
        history.add(snapshot(source="pdf", target="docx"))
    history.add(snapshot(source="pdf", target="pdf", op="compress"))
    assert history.top_targets("pdf", 3) == [("docx", None, 5), ("png", None, 3), ("pdf", "compress", 1)]
    assert history.top_targets("pdf", 1) == [("docx", None, 5)]
    assert history.top_targets("nothing", 3) == []


def test_the_op_is_part_of_the_target_key(history) -> None:
    history.add(snapshot(source="pdf", target="pdf", op="compress"))
    history.add(snapshot(source="pdf", target="pdf", op="merge"))
    assert history.target_counts("pdf") == {("pdf", "compress"): 1, ("pdf", "merge"): 1}


# --------------------------------------------------------------------------- #
# Output folders (used by the stale temp sweep and the File menu)
# --------------------------------------------------------------------------- #

def test_output_folders_are_recorded(history) -> None:
    history.add(snapshot(outputs=(r"D:/out/a.pdf", r"D:/out/sub/b.pdf")))
    dirs = [str(p) for p in history.output_dirs(10)]
    assert set(dirs) == {str(Path(r"D:/out")), str(Path(r"D:/out/sub"))}


def test_record_output_dir_is_deduplicated(history, tmp_path) -> None:
    history.record_output_dir(tmp_path / "out")
    history.record_output_dir(tmp_path / "out")
    assert history.output_dirs(10) == [tmp_path / "out"]


def test_output_dirs_honours_the_limit(history, tmp_path) -> None:
    for i in range(5):
        history.record_output_dir(tmp_path / f"out{i}")
    assert len(history.output_dirs(2)) == 2


# --------------------------------------------------------------------------- #
# Prune / clear
# --------------------------------------------------------------------------- #

def test_prune_keeps_the_newest_rows(history) -> None:
    for i in range(10):
        history.add(snapshot(inputs=(f"f{i}.pptx",), finished_at=float(i)))
    assert history.prune(keep=4) == 6
    remaining = history.recent(10)
    assert len(remaining) == 4
    assert [r["inputs"][0] for r in remaining] == ["f9.pptx", "f8.pptx", "f7.pptx", "f6.pptx"]


def test_prune_of_a_small_database_deletes_nothing(history) -> None:
    history.add(snapshot())
    assert history.prune(keep=5000) == 0
    assert history.count() == 1


def test_clear_empties_jobs_and_counts(history) -> None:
    history.add(snapshot(source="jpg", target="png"))
    history.clear()
    assert history.count() == 0
    assert history.top_targets("jpg") == []
    assert history.recent(10) == []


# --------------------------------------------------------------------------- #
# Threading
# --------------------------------------------------------------------------- #

def test_writes_from_several_threads_are_serialized(history) -> None:
    errors_seen: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            for i in range(10):
                history.add(snapshot(inputs=(f"t{index}-{i}.pptx",), finished_at=float(i)))
        except BaseException as exc:
            errors_seen.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors_seen == []
    assert history.count() == 40
    assert history.top_targets("pptx") == [("pdf", None, 40)]


def test_the_engine_writes_finished_jobs_to_the_history(engine, fake_converters, tmp_path,
                                                       settings_path) -> None:
    """End-to-end: the engine's history hook records what actually ran."""
    store = History(paths.history_db())
    engine.engine.history = store
    engine.registry.register(fake_converters.make("text_markup", ["txt"], "md"))
    src = tmp_path / "a.txt"
    src.write_text("merhaba\n", encoding="utf-8")
    try:
        (job,) = engine.run([src], "md")
        assert job.state is JobState.DONE
        row = store.get(job.id)
        assert row is not None and row["status"] == "done"
        assert row["outputs"] == [str(tmp_path / "a.md")]
        assert store.top_targets("txt") == [("md", None, 1)]
        assert store.output_dirs(5) == [tmp_path]
    finally:
        store.close()
