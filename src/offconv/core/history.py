"""Conversion history (sqlite, WAL) plus target counts for suggestions (Section 4.8)."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import paths

if TYPE_CHECKING:
    from offconv.core.jobs import JobSnapshot

log = logging.getLogger("offconv.history")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, queued_at REAL, started_at REAL, finished_at REAL, status TEXT,
  inputs TEXT, source_format TEXT, target TEXT, op TEXT, route TEXT, preset TEXT,
  options TEXT, outputs TEXT, size_in INTEGER, size_out INTEGER, duration REAL, error TEXT);
CREATE INDEX IF NOT EXISTS jobs_finished ON jobs(finished_at DESC);
CREATE TABLE IF NOT EXISTS target_counts (source_format TEXT, target TEXT, op TEXT, count INTEGER,
  PRIMARY KEY (source_format, target, op));
CREATE TABLE IF NOT EXISTS output_dirs (path TEXT PRIMARY KEY, last_used REAL);
"""


class History:
    """Thread-safe history store; every method is safe to call from worker threads."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.path = Path(db_path) if db_path is not None else paths.history_db()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._con.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._con.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self._con.executescript(SCHEMA)
            self._con.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._con.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------ writes
    def add(self, snapshot: JobSnapshot) -> None:
        """Record a finished job and bump the target counter / output folder."""
        duration = None
        if snapshot.started_at is not None and snapshot.finished_at is not None:
            duration = max(0.0, snapshot.finished_at - snapshot.started_at)
        row = (
            snapshot.id, snapshot.queued_at, snapshot.started_at, snapshot.finished_at, snapshot.state.value,
            json.dumps([str(p) for p in snapshot.inputs], ensure_ascii=False), snapshot.source_format,
            snapshot.target, snapshot.op or "", snapshot.route_text, snapshot.preset_id or "",
            json.dumps(snapshot.options, ensure_ascii=False, default=str),
            json.dumps([str(p) for p in snapshot.outputs], ensure_ascii=False), snapshot.size_in, snapshot.size_out,
            duration, json.dumps(snapshot.error.to_dict(), ensure_ascii=False) if snapshot.error else "",
        )
        with self._lock:
            self._con.execute(
                "INSERT OR REPLACE INTO jobs (id, queued_at, started_at, finished_at, status, inputs, source_format,"
                " target, op, route, preset, options, outputs, size_in, size_out, duration, error)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            if snapshot.state.value == "done":
                self._con.execute(
                    "INSERT INTO target_counts (source_format, target, op, count) VALUES (?,?,?,1)"
                    " ON CONFLICT(source_format, target, op) DO UPDATE SET count = count + 1",
                    (snapshot.source_format, snapshot.target, snapshot.op or ""))
                for out in snapshot.outputs:
                    self._con.execute(
                        "INSERT INTO output_dirs (path, last_used) VALUES (?, ?)"
                        " ON CONFLICT(path) DO UPDATE SET last_used = excluded.last_used",
                        (str(Path(out).parent), time.time()))
            self._con.commit()

    def record_output_dir(self, path: Path) -> None:
        with self._lock:
            self._con.execute(
                "INSERT INTO output_dirs (path, last_used) VALUES (?, ?)"
                " ON CONFLICT(path) DO UPDATE SET last_used = excluded.last_used", (str(path), time.time()))
            self._con.commit()

    def prune(self, keep: int = 5000) -> int:
        """Keep only the newest *keep* rows; returns the number deleted."""
        with self._lock:
            cur = self._con.execute(
                "DELETE FROM jobs WHERE id NOT IN (SELECT id FROM jobs ORDER BY finished_at DESC LIMIT ?)", (keep,))
            self._con.commit()
            return cur.rowcount if cur.rowcount is not None else 0

    def clear(self) -> None:
        with self._lock:
            self._con.execute("DELETE FROM jobs")
            self._con.execute("DELETE FROM target_counts")
            self._con.commit()

    # ------------------------------------------------------------ reads
    def recent(self, limit: int = 100, query: str | None = None) -> list[dict[str, Any]]:
        """Newest rows first, optionally filtered by a substring of inputs/outputs/target/preset."""
        sql = "SELECT * FROM jobs"
        params: list[Any] = []
        if query:
            like = f"%{query}%"
            sql += " WHERE inputs LIKE ? OR outputs LIKE ? OR target LIKE ? OR preset LIKE ? OR source_format LIKE ?"
            params.extend([like] * 5)
        sql += " ORDER BY finished_at DESC, queued_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._con.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def rerun_payload(self, job_id: str) -> dict[str, Any] | None:
        """What ``engine.submit`` needs to run the job again with the same settings."""
        row = self.get(job_id)
        if row is None:
            return None
        return {
            "inputs": [Path(p) for p in row["inputs"]],
            "target": row["target"],
            "op": row["op"] or None,
            "options": row["options"],
            "preset": row["preset"] or None,
        }

    def top_targets(self, source_format: str, n: int = 3) -> list[tuple[str, str | None, int]]:
        """Most used ``(target, op, count)`` for *source_format*."""
        with self._lock:
            rows = self._con.execute(
                "SELECT target, op, count FROM target_counts WHERE source_format = ? ORDER BY count DESC, target"
                " LIMIT ?", (source_format, int(n))).fetchall()
        return [(r["target"], r["op"] or None, int(r["count"])) for r in rows]

    def target_counts(self, source_format: str) -> dict[tuple[str, str | None], int]:
        with self._lock:
            rows = self._con.execute("SELECT target, op, count FROM target_counts WHERE source_format = ?",
                                     (source_format,)).fetchall()
        return {(r["target"], r["op"] or None): int(r["count"]) for r in rows}

    def output_dirs(self, limit: int = 50) -> list[Path]:
        """Most recently used output folders (for the stale temp sweep and the File menu)."""
        with self._lock:
            rows = self._con.execute("SELECT path FROM output_dirs ORDER BY last_used DESC LIMIT ?",
                                     (int(limit),)).fetchall()
        return [Path(r["path"]) for r in rows]

    def count(self) -> int:
        with self._lock:
            return int(self._con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in ("inputs", "outputs"):
        try:
            data[key] = json.loads(data.get(key) or "[]")
        except ValueError:
            data[key] = []
    try:
        data["options"] = json.loads(data.get("options") or "{}")
    except ValueError:
        data["options"] = {}
    try:
        data["error"] = json.loads(data["error"]) if data.get("error") else None
    except ValueError:
        data["error"] = None
    return data
