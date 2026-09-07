"""Cancel-aware subprocess runner with process-tree kill and a stdout line hook (Section 4.11)."""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from offconv.core.errors import Cancelled, ProcessError, ProcessTimeout

log = logging.getLogger("offconv.procs")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
LineHook = Callable[[str], None]


def kill_tree(pid: int, *, include_parent: bool = True, timeout: float = 3.0) -> None:
    """Kill *pid* and all of its descendants (best effort, ignores vanished processes)."""
    try:
        import psutil
    except ImportError:  # pragma: no cover
        psutil = None
    if psutil is None:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
        return
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs: list[Any] = []
    try:
        procs = parent.children(recursive=True)
    except psutil.Error:
        pass
    if include_parent:
        procs.append(parent)
    for proc in procs:
        try:
            proc.kill()
        except psutil.Error:
            pass
    try:
        psutil.wait_procs(procs, timeout=timeout)
    except psutil.Error:
        pass


def run(args: Sequence[str | os.PathLike[str]], *, cancel: Any | None = None, progress: LineHook | None = None,
        timeout: float | None = None, stderr_tail: int = 200, cwd: Path | None = None,
        env: dict[str, str] | None = None, check: bool = True,
        log: logging.LoggerAdapter | logging.Logger | None = None,
        stdout_tail: int | None = None) -> subprocess.CompletedProcess:
    """Run a hidden subprocess; stream stdout lines to *progress*; kill the tree on cancel / timeout.

    Returns a ``CompletedProcess`` whose ``stdout`` holds the captured lines (all of them, or the last
    *stdout_tail*) and ``stderr`` the last *stderr_tail* lines.  Raises :class:`Cancelled` when the token
    tripped, :class:`ProcessTimeout` on timeout and :class:`ProcessError` for a non-zero exit when *check*.
    """
    argv = [os.fspath(a) for a in args]
    logger = log or logging.getLogger("offconv.procs")
    if cancel is not None:
        cancel.check()
    logger.debug("run: %s", " ".join(_quote(a) for a in argv))
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": str(cwd) if cwd else None,
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.Popen(argv, **popen_kwargs)
    stderr_lines: deque[str] = deque(maxlen=stderr_tail)
    stdout_lines: deque[str] = deque(maxlen=stdout_tail) if stdout_tail else deque()
    killed = {"cancel": False, "timeout": False}

    def kill_on_cancel() -> None:
        killed["cancel"] = True
        kill_tree(proc.pid)

    def kill_on_timeout() -> None:
        killed["timeout"] = True
        kill_tree(proc.pid)

    if cancel is not None:
        cancel.on_trip(kill_on_cancel)
    timer: threading.Timer | None = None
    if timeout is not None and timeout > 0:
        timer = threading.Timer(timeout, kill_on_timeout)
        timer.daemon = True
        timer.start()

    def drain_stderr() -> None:
        assert proc.stderr is not None
        try:
            for line in proc.stderr:
                stderr_lines.append(line.rstrip("\r\n"))
        except (OSError, ValueError):
            pass

    drainer = threading.Thread(target=drain_stderr, name=f"stderr-{proc.pid}", daemon=True)
    drainer.start()
    started = time.monotonic()
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            stdout_lines.append(line)
            if progress is not None:
                try:
                    progress(line)
                except Exception as exc:  # a broken parser must not kill the job
                    logger.debug("progress hook failed: %s", exc)
        proc.wait()
    finally:
        if timer is not None:
            timer.cancel()
        if cancel is not None:
            cancel.remove_hook(kill_on_cancel)
        drainer.join(timeout=2.0)
        try:
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
        except OSError:
            pass
    elapsed = time.monotonic() - started
    stderr_text = "\n".join(stderr_lines)
    completed = subprocess.CompletedProcess(argv, proc.returncode, "\n".join(stdout_lines), stderr_text)
    if killed["cancel"] or (cancel is not None and cancel.is_set()):
        raise Cancelled(getattr(cancel, "reason", None) or "cancel")
    if killed["timeout"]:
        raise ProcessTimeout(argv, timeout or 0.0)
    logger.debug("exit %s after %.1fs: %s", proc.returncode, elapsed, argv[0])
    if check and proc.returncode != 0:
        raise ProcessError(argv, proc.returncode, stderr_text)
    return completed


def _quote(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg
