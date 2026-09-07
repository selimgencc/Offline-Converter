"""Execution lanes: thread pools and single-threaded COM apartments (Section 4.6)."""
from __future__ import annotations

import logging
import os
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("offconv.lanes")

COINIT_APARTMENTTHREADED = 0x2


@dataclass
class LaneHooks:
    """Backend lifecycle hooks a backend module attaches to a lane (all optional).

    * ``provider(app_id)`` - returns the live ``OfficeApp`` for ``ConvertContext.office()``
    * ``reset()`` - quit + fresh instance before an automatic retry (runs on the lane thread)
    * ``force_kill()`` - ``cancel(force=True)``: kill owned processes (any thread)
    * ``shutdown()`` - quit owned instances at engine shutdown (runs on the lane thread)
    * ``idle()`` - called by the engine when the lane has been idle for ``office_idle_quit_s``
    """

    provider: Callable[[str], Any] | None = None
    reset: Callable[[], None] | None = None
    force_kill: Callable[[], None] | None = None
    shutdown: Callable[[], None] | None = None
    idle: Callable[[], None] | None = None


class Lane:
    """Common capacity bookkeeping; subclasses run the callables."""

    def __init__(self, name: str, width: int) -> None:
        self.name = name
        self.width = max(1, int(width))
        self.hooks = LaneHooks()
        self._active = 0
        self._lock = threading.Lock()
        self._closed = False

    # ------------------------------------------------------------ capacity
    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    def slots_free(self) -> int:
        with self._lock:
            return max(0, self.width - self._active)

    def try_acquire(self) -> bool:
        """Reserve one slot; the matching :meth:`submit` releases it when the callable returns."""
        with self._lock:
            if self._closed or self._active >= self.width:
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    # ------------------------------------------------------------ running
    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        """Run *fn* on the lane (a slot must have been acquired with :meth:`try_acquire`)."""

        def wrapped() -> Any:
            try:
                return fn(*args, **kwargs)
            finally:
                self.release()

        return self._run(wrapped)

    def run_now(self, fn: Callable[[], Any], timeout: float | None = 30.0) -> Any:
        """Run *fn* on the lane thread(s) outside the capacity accounting and wait for it."""
        future = self._run(fn)
        return future.result(timeout)

    def _run(self, fn: Callable[[], Any]) -> Future:
        raise NotImplementedError

    # ------------------------------------------------------------ hooks
    def call_hook(self, name: str, *, on_thread: bool = True, timeout: float | None = 30.0) -> bool:
        """Invoke ``hooks.<name>`` (on the lane thread when *on_thread* and the lane has thread affinity).

        Returns whether a hook was registered.  Pool lanes have no thread affinity, so their hooks run
        inline; a STA lane runs the hook on its own thread unless it is already the calling thread.
        """
        hook = getattr(self.hooks, name, None)
        if hook is None:
            return False
        try:
            if on_thread and self._needs_thread_hop():
                self.run_now(hook, timeout)
            else:
                hook()
        except Exception as exc:
            log.warning("lane %s: %s hook failed: %s", self.name, name, exc)
        return True

    def _needs_thread_hop(self) -> bool:
        return False

    def reset_backend(self) -> bool:
        return self.call_hook("reset")

    def force_kill(self) -> bool:
        return self.call_hook("force_kill", on_thread=False)

    def shutdown(self, wait: bool = True) -> None:
        raise NotImplementedError

    @property
    def closed(self) -> bool:
        return self._closed


class PoolLane(Lane):
    """``ThreadPoolExecutor``-backed lane (cpu / media / io)."""

    def __init__(self, name: str, width: int) -> None:
        super().__init__(name, width)
        self._pool = ThreadPoolExecutor(max_workers=self.width, thread_name_prefix=f"lane-{name}")

    def _run(self, fn: Callable[[], Any]) -> Future:
        return self._pool.submit(fn)

    def shutdown(self, wait: bool = True) -> None:
        self.call_hook("shutdown", on_thread=False)
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=wait, cancel_futures=True)


class StaLane(Lane):
    """One dedicated thread with a single-threaded COM apartment; strictly FIFO.

    ``comtypes.CoInitializeEx(COINIT_APARTMENTTHREADED)`` runs at thread start and
    ``CoUninitialize`` at exit.  Works without comtypes (plain ``ctypes`` fallback) and when
    the callables never touch COM.
    """

    def __init__(self, name: str) -> None:
        super().__init__(name, 1)
        self._queue: queue.Queue[tuple[Callable[[], Any], Future] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name=f"lane-{name}", daemon=True)
        self._started = threading.Event()
        self.com_initialized = False
        self.thread_ident: int | None = None
        self._thread.start()
        self._started.wait(5.0)

    # ------------------------------------------------------------ thread
    def _loop(self) -> None:
        self.thread_ident = threading.get_ident()
        self.com_initialized = _co_initialize()
        self._started.set()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                fn, future = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(fn())
                except BaseException as exc:
                    future.set_exception(exc)
        finally:
            if self.com_initialized:
                _co_uninitialize()

    def _run(self, fn: Callable[[], Any]) -> Future:
        future: Future = Future()
        if self._closed:
            future.set_exception(RuntimeError(f"lane {self.name} is closed"))
            return future
        self._queue.put((fn, future))
        return future

    def on_lane_thread(self) -> bool:
        return threading.get_ident() == self.thread_ident

    def _needs_thread_hop(self) -> bool:
        return not self.on_lane_thread() and self._thread.is_alive() and not self._closed

    def shutdown(self, wait: bool = True) -> None:
        if self._closed:
            return
        self.call_hook("shutdown", timeout=15.0)
        with self._lock:
            self._closed = True
        self._queue.put(None)
        if wait:
            self._thread.join(timeout=15.0)


def _co_initialize() -> bool:
    try:
        import comtypes

        comtypes.CoInitializeEx(getattr(comtypes, "COINIT_APARTMENTTHREADED", COINIT_APARTMENTTHREADED))
        return True
    except ImportError:
        pass
    except OSError as exc:  # already initialised with another model on this thread
        log.debug("CoInitializeEx via comtypes failed: %s", exc)
        return False
    if os.name != "nt":
        return False
    try:
        import ctypes

        hr = ctypes.windll.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        return hr in (0, 1)  # S_OK / S_FALSE
    except Exception as exc:  # pragma: no cover
        log.debug("CoInitializeEx via ctypes failed: %s", exc)
        return False


def _co_uninitialize() -> None:
    try:
        import comtypes

        comtypes.CoUninitialize()
        return
    except ImportError:
        pass
    except Exception as exc:  # pragma: no cover
        log.debug("CoUninitialize failed: %s", exc)
        return
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.ole32.CoUninitialize()
        except Exception:  # pragma: no cover
            pass


def default_cpu_workers() -> int:
    """``min(8, max(2, os.cpu_count() // 2))``."""
    return min(8, max(2, (os.cpu_count() or 2) // 2))


def build_lanes(cpu_workers: int = 0, media_workers: int = 2, io_workers: int = 2) -> dict[str, Lane]:
    """The standard lane set: cpu / media / io pools and one STA lane per Office application."""
    cpu = cpu_workers if cpu_workers > 0 else default_cpu_workers()
    lanes: dict[str, Lane] = {
        "cpu": PoolLane("cpu", cpu),
        "media": PoolLane("media", max(1, media_workers)),
        "io": PoolLane("io", max(1, io_workers)),
    }
    for app in ("word", "powerpoint", "excel"):
        lanes[f"office.{app}"] = StaLane(f"office.{app}")
    return lanes
