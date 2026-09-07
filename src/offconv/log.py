"""Logging: rotating file log, in-memory ring buffer and per-job capture.

* ``RotatingFileHandler(logs/offconv.log, 2 MB x 5)`` for post-mortem analysis
* :class:`RingBufferHandler` (2000 lines) feeding the GUI log panel
* :func:`job_logger` returns a ``LoggerAdapter`` tagged with the job id; a
  :class:`JobLogDispatcher` routes those records to the engine so each job
  keeps its own tail (``Job.log_lines``).
"""
from __future__ import annotations

import logging
import sys
import threading
import traceback
from collections import deque
from collections.abc import Callable, Iterable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

ROOT_LOGGER = "offconv"
LOG_FILE_NAME = "offconv.log"
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s%(jobtag)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_ring: RingBufferHandler | None = None
_file_handler: RotatingFileHandler | None = None
_configured = False
_lock = threading.Lock()


class _JobTagFilter(logging.Filter):
    """Adds ``jobtag`` (``" [ab12cd34]"`` or ``""``) to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        job = getattr(record, "job", None)
        record.jobtag = f" [{job}]" if job else ""
        return True


class RingBufferHandler(logging.Handler):
    """Keeps the last *capacity* formatted lines in memory for the log panel."""

    def __init__(self, capacity: int = 2000) -> None:
        super().__init__()
        self.capacity = capacity
        self._lines: deque[tuple[int, str]] = deque(maxlen=capacity)
        self._listeners: list[Callable[[int, str], None]] = []
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:  # pragma: no cover - formatting problems must not kill the app
            line = record.getMessage()
        with self._lock:
            self._lines.append((record.levelno, line))
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(record.levelno, line)
            except Exception:  # pragma: no cover
                pass

    def lines(self, min_level: int = logging.NOTSET) -> list[str]:
        """Snapshot of the buffered lines at or above *min_level*."""
        with self._lock:
            return [line for level, line in self._lines if level >= min_level]

    def subscribe(self, cb: Callable[[int, str], None]) -> None:
        """Call *cb(level, line)* for every new line (GUI live view)."""
        with self._lock:
            self._listeners.append(cb)

    def unsubscribe(self, cb: Callable[[int, str], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()


class JobLogDispatcher(logging.Handler):
    """Routes records carrying a ``job`` extra to *callback(job_id, level, line)*."""

    def __init__(self, callback: Callable[[str, int, str], None]) -> None:
        super().__init__()
        self._callback = callback

    def emit(self, record: logging.LogRecord) -> None:
        job = getattr(record, "job", None)
        if not job:
            return
        try:
            line = self.format(record)
        except Exception:  # pragma: no cover
            line = record.getMessage()
        try:
            self._callback(str(job), record.levelno, line)
        except Exception:  # pragma: no cover
            pass


def _make_formatter() -> logging.Formatter:
    return logging.Formatter(LOG_FORMAT, DATE_FORMAT)


def setup_logging(level: str | int = "INFO", log_dir: Path | None = None, *, ring_size: int = 2000,
                  to_stderr: bool = False) -> logging.Logger:
    """Configure the ``offconv`` logger (idempotent; re-calls only update the level and file location)."""
    global _ring, _file_handler, _configured
    logger = logging.getLogger(ROOT_LOGGER)
    numeric = logging.getLevelName(level.upper()) if isinstance(level, str) else int(level)
    if not isinstance(numeric, int):
        numeric = logging.INFO
    with _lock:
        logger.setLevel(numeric)
        if not any(isinstance(f, _JobTagFilter) for f in logger.filters):
            logger.addFilter(_JobTagFilter())
        if _ring is None:
            _ring = RingBufferHandler(ring_size)
            _ring.setFormatter(_make_formatter())
            _ring.addFilter(_JobTagFilter())
            logger.addHandler(_ring)
        if log_dir is not None:
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
                target = log_dir / LOG_FILE_NAME
                if _file_handler is None or Path(_file_handler.baseFilename) != target:
                    if _file_handler is not None:
                        logger.removeHandler(_file_handler)
                        _file_handler.close()
                    _file_handler = RotatingFileHandler(target, maxBytes=2 * 1024 * 1024, backupCount=5,
                                                        encoding="utf-8")
                    _file_handler.setFormatter(_make_formatter())
                    _file_handler.addFilter(_JobTagFilter())
                    logger.addHandler(_file_handler)
            except OSError as exc:  # read-only location: keep going with the ring buffer only
                logger.warning("cannot open log file in %s: %s", log_dir, exc)
        if to_stderr and not any(getattr(h, "_offconv_stderr", False) for h in logger.handlers):
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(_make_formatter())
            handler.addFilter(_JobTagFilter())
            handler._offconv_stderr = True  # type: ignore[attr-defined]
            logger.addHandler(handler)
        _configured = True
    return logger


def ring_buffer() -> RingBufferHandler:
    """The shared ring buffer (created on demand)."""
    if _ring is None:
        setup_logging()
    assert _ring is not None
    return _ring


def log_file_path() -> Path | None:
    """Path of the active log file, when a file handler is installed."""
    return Path(_file_handler.baseFilename) if _file_handler is not None else None


def get_logger(name: str = "") -> logging.Logger:
    """``offconv`` child logger."""
    return logging.getLogger(f"{ROOT_LOGGER}.{name}" if name else ROOT_LOGGER)


class JobLoggerAdapter(logging.LoggerAdapter):
    """LoggerAdapter that stamps the job id on every record."""

    def process(self, msg: Any, kwargs: Any) -> tuple[Any, Any]:
        extra = dict(self.extra or {})
        extra.update(kwargs.get("extra") or {})
        kwargs["extra"] = extra
        return msg, kwargs


def job_logger(job_id: str, name: str = "job") -> JobLoggerAdapter:
    """Logger adapter tagged with *job_id* (records carry ``extra={"job": id}``)."""
    return JobLoggerAdapter(get_logger(name), {"job": job_id})


def install_dispatcher(callback: Callable[[str, int, str], None]) -> JobLogDispatcher:
    """Attach a :class:`JobLogDispatcher` to the root logger and return it (caller removes it)."""
    handler = JobLogDispatcher(callback)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", DATE_FORMAT))
    logging.getLogger(ROOT_LOGGER).addHandler(handler)
    return handler


def remove_dispatcher(handler: JobLogDispatcher) -> None:
    logging.getLogger(ROOT_LOGGER).removeHandler(handler)


def install_excepthook() -> None:
    """Log uncaught exceptions (main thread and worker threads) to the log file."""
    logger = get_logger("uncaught")

    def hook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        logger.critical("uncaught exception: %s", "".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        logger.critical("uncaught exception in thread %s: %s", args.thread.name if args.thread else "?",
                        "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    sys.excepthook = hook
    threading.excepthook = thread_hook


def format_lines(lines: Iterable[str], limit: int = 40) -> str:
    """Join the last *limit* lines for diagnostics dialogs."""
    tail = list(lines)[-limit:]
    return "\n".join(tail)
