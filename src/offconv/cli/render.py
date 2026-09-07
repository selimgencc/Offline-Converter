"""Command-line rendering: text tables, the progress renderer and the ``--json`` event stream.

Two event sinks are provided for :class:`offconv.core.engine.ConversionEngine`:

* :class:`TextSink` - one line per job, a ``\\r``-updated percentage while it runs and a final
  ``OK name -> output (1.2 s)`` / ``FAIL name: message (hint)`` line;
* :class:`JsonSink` - one JSON object per line mirroring ``JobEvent`` (Section 7).

Neither sink touches the engine; both are safe to call from any thread (they serialize on a lock).
"""
from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import IO, Any

from offconv.core.jobs import JobEvent, JobSnapshot, JobState
from offconv.i18n import t

OK_MARK = "OK"
FAIL_MARK = "FAIL"
SKIP_MARK = "SKIP"


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #

def human_size(size: float) -> str:
    """``1536`` -> ``"1.5 KB"``."""
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def human_duration(seconds: float) -> str:
    """``75`` -> ``"1m 15s"``, ``1.24`` -> ``"1.2 s"``."""
    value = float(seconds or 0)
    if value < 60:
        return f"{value:.1f} s"
    minutes, rest = divmod(int(value), 60)
    if minutes < 60:
        return f"{minutes}m {rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def table(rows: Sequence[Sequence[Any]], headers: Sequence[str] = (), *, gap: str = "  ") -> str:
    """A left-aligned plain-text table (no colours, no unicode box drawing)."""
    raw = [[("" if cell is None else str(cell)) for cell in row] for row in rows]
    head = [str(h) for h in headers]
    if not raw and not head:
        return ""
    width = max(len(head), max((len(r) for r in raw), default=0))
    head += [""] * (width - len(head))
    data = [row + [""] * (width - len(row)) for row in raw]
    widths = [max(len(head[i]), max((len(r[i]) for r in data), default=0)) for i in range(width)]
    lines: list[str] = []
    if any(head):
        lines.append(gap.join(head[i].ljust(widths[i]) for i in range(width)).rstrip())
        lines.append(gap.join("-" * widths[i] for i in range(width)).rstrip())
    lines.extend(gap.join(row[i].ljust(widths[i]) for i in range(width)).rstrip() for row in data)
    return "\n".join(lines)


def markdown_table(rows: Sequence[Sequence[Any]], headers: Sequence[str]) -> str:
    """A GitHub-flavoured markdown table (used by ``offconv formats --markdown``)."""
    head = "| " + " | ".join(str(h) for h in headers) + " |"
    sep = "|" + "|".join("---" for _ in headers) + "|"
    body = ["| " + " | ".join("" if c is None else str(c) for c in row) + " |" for row in rows]
    return "\n".join([head, sep, *body])


def event_to_dict(event: JobEvent) -> dict[str, Any]:
    """One ``--json`` line: the event kind plus the interesting snapshot fields (Section 7)."""
    payload: dict[str, Any] = {"event": event.kind}
    if event.job_id:
        payload["job"] = event.job_id
    snapshot: JobSnapshot | None = event.snapshot
    if snapshot is not None:
        payload["name"] = snapshot.display_name
        payload["state"] = snapshot.state.value
        if snapshot.target:
            payload["target"] = snapshot.target
        if snapshot.op:
            payload["op"] = snapshot.op
        if snapshot.progress is not None:
            payload["fraction"] = round(float(snapshot.progress), 4)
        if snapshot.message:
            payload["message"] = snapshot.message
        if snapshot.outputs:
            payload["outputs"] = [str(p) for p in snapshot.outputs]
        if snapshot.error is not None:
            payload["error"] = snapshot.error.to_dict()
    for key, value in (event.payload or {}).items():
        if key in ("state", "message"):
            continue
        payload[key] = [str(v) for v in value] if isinstance(value, (list, tuple)) else value
    return payload


# --------------------------------------------------------------------------- #
# Sinks
# --------------------------------------------------------------------------- #

class JsonSink:
    """One JSON object per line, mirroring every :class:`~offconv.core.jobs.JobEvent`."""

    def __init__(self, stream: IO[str] | None = None) -> None:
        self.stream = stream if stream is not None else sys.stdout
        self._lock = threading.Lock()
        self.batch: dict[str, Any] = {}

    def __call__(self, event: JobEvent) -> None:
        data = event_to_dict(event)
        if event.kind == "batch_done":
            self.batch = dict(event.payload or {})
        line = json.dumps(data, ensure_ascii=False, default=str)
        with self._lock:
            self.stream.write(line + "\n")
            self.stream.flush()


class TextSink:
    """Human-readable progress: a ``\\r`` percentage line per running job, then a result line."""

    def __init__(self, stream: IO[str] | None = None, *, quiet: bool = False,
                 show_progress: bool | None = None) -> None:
        self.stream = stream if stream is not None else sys.stdout
        self.quiet = quiet
        self.batch: dict[str, Any] = {}
        self.results: list[JobSnapshot] = []
        self._lock = threading.Lock()
        self._started: dict[str, float] = {}
        self._open_line = False
        if show_progress is None:
            show_progress = bool(getattr(self.stream, "isatty", lambda: False)()) and not quiet
        self.show_progress = show_progress

    # ---------------------------------------------------------------- write
    def _write(self, text: str, *, newline: bool = True) -> None:
        if self._open_line:
            self.stream.write("\r" + " " * 78 + "\r")
            self._open_line = False
        self.stream.write(text + ("\n" if newline else ""))
        self._open_line = not newline
        self.stream.flush()

    # --------------------------------------------------------------- events
    def __call__(self, event: JobEvent) -> None:
        with self._lock:
            self._handle(event)

    def _handle(self, event: JobEvent) -> None:
        snapshot = event.snapshot
        if event.kind == "batch_done":
            self.batch = dict(event.payload or {})
            if not self.quiet:
                self._write(self.summary_line(self.batch))
            return
        if snapshot is None:
            return
        if event.kind == "added":
            self._started[snapshot.id] = time.monotonic()
            return
        if event.kind == "progress":
            if self.show_progress and snapshot.progress is not None:
                percent = round(float(snapshot.progress) * 100)
                self._write(f"  {snapshot.display_name}  {percent:3d}%", newline=False)
            return
        if event.kind == "state" and snapshot.state.terminal:
            self.results.append(snapshot)
            if not self.quiet:
                self._write(self.result_line(snapshot))

    # ---------------------------------------------------------------- lines
    def result_line(self, snapshot: JobSnapshot) -> str:
        elapsed = ""
        started = self._started.get(snapshot.id)
        if snapshot.finished_at and snapshot.started_at:
            elapsed = f" ({human_duration(snapshot.finished_at - snapshot.started_at)})"
        elif started:
            elapsed = f" ({human_duration(time.monotonic() - started)})"
        if snapshot.state is JobState.DONE:
            outputs = ", ".join(Path(p).name for p in snapshot.outputs) or "-"
            return f"{OK_MARK}   {snapshot.display_name} -> {outputs}{elapsed}"
        if snapshot.state is JobState.SKIPPED:
            return f"{SKIP_MARK} {snapshot.display_name}: {snapshot.message}"
        if snapshot.state is JobState.CANCELLED:
            return f"{SKIP_MARK} {snapshot.display_name}: {t('job.state.cancelled')}"
        error = snapshot.error
        message = error.message if error else snapshot.message
        hint = f" ({error.hint})" if error and error.hint else ""
        return f"{FAIL_MARK} {snapshot.display_name}: {message}{hint}"

    def summary_line(self, payload: dict[str, Any]) -> str:
        return t("cli.summary", done=int(payload.get("done", 0)), failed=int(payload.get("failed", 0)),
                 cancelled=int(payload.get("cancelled", 0)), skipped=int(payload.get("skipped", 0)))


def print_lines(lines: Iterable[str], stream: IO[str] | None = None) -> None:
    """Write *lines* to *stream* (default ``sys.stdout``) followed by newlines."""
    out = stream if stream is not None else sys.stdout
    for line in lines:
        out.write(str(line) + "\n")
    out.flush()
