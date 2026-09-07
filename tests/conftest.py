"""Shared pytest fixtures for the offconv test-suite.

Two layers:

* the offline sample-file generator (``tests/fixtures/make_fixtures.py``) exposed as ``fixture(name)``;
* application fixtures for the core: marker skip logic (office / ffmpeg / bsdtar / gui), ``settings_path``
  (redirects every app directory into ``tmp_path``), ``fake_backends``, ``fake_converters`` and an
  ``engine`` harness with an in-memory event sink.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES_SCRIPT = TESTS_DIR / "fixtures" / "make_fixtures.py"
BSDTAR_EXE = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32" / "tar.exe"


# --------------------------------------------------------------------------- #
# Sample files
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def _load_fixture_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("make_fixtures", FIXTURES_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def fixture_module() -> ModuleType:
    """The imported ``make_fixtures`` module (exposes ``generate``, the registry, ...)."""
    return _load_fixture_module()


@pytest.fixture(scope="session")
def fixture_paths(fixture_module) -> dict[str, Path]:
    """``{file name: Path}`` for every sample file that could be generated here."""
    return fixture_module.generate()


@pytest.fixture(scope="session")
def fixtures_dir(fixture_module, fixture_paths) -> Path:
    """Directory holding the generated sample files (generation is idempotent)."""
    return Path(fixture_module.DEFAULT_OUT_DIR)


@pytest.fixture
def fixture(fixture_paths) -> Callable[[str], Path]:
    """Return the Path of a sample file by name, or skip the test if it is unavailable.

    Usage::

        def test_something(fixture):
            pdf = fixture("sample.pdf")
    """
    def _get(name: str) -> Path:
        path = fixture_paths.get(name)
        if path is None or not path.is_file() or path.stat().st_size == 0:
            pytest.skip(f"fixture {name!r} could not be generated on this machine")
        return path
    return _get


# --------------------------------------------------------------------------- #
# External tool detection and marker skip logic
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def ffmpeg_available() -> bool:
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return False
    packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
    return any(packages.glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe"))


@lru_cache(maxsize=1)
def bsdtar_available() -> bool:
    if not BSDTAR_EXE.is_file():
        return False
    try:
        kwargs: dict[str, Any] = {}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        out = subprocess.run([str(BSDTAR_EXE), "--version"], capture_output=True, text=True, timeout=10,
                             check=False, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return False
    return "bsdtar" in (out.stdout + out.stderr)


@lru_cache(maxsize=1)
def office_progids_registered() -> bool:
    """All three ProgIDs exist in HKCR (no COM object is created)."""
    if os.name != "nt":
        return False
    import winreg

    for app in ("Word", "PowerPoint", "Excel"):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{app}.Application\CurVer"):
                pass
        except OSError:
            return False
    return True


def office_tests_enabled() -> bool:
    return os.environ.get("OFFCONV_TEST_OFFICE") == "1" and office_progids_registered()


@lru_cache(maxsize=1)
def pytestqt_available() -> bool:
    return importlib.util.find_spec("pytestqt") is not None and importlib.util.find_spec("PySide6") is not None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_office = pytest.mark.skip(reason="Office COM tests need all three ProgIDs and OFFCONV_TEST_OFFICE=1")
    skip_ffmpeg = pytest.mark.skip(reason="ffmpeg/ffprobe not found")
    skip_bsdtar = pytest.mark.skip(reason="C:/Windows/System32/tar.exe (bsdtar) not found")
    skip_gui = pytest.mark.skip(reason="pytest-qt / PySide6 not installed")
    office_timeout = pytest.mark.timeout(300)
    for item in items:
        if "office" in item.keywords:
            if office_tests_enabled():
                item.add_marker(office_timeout)
            else:
                item.add_marker(skip_office)
        if "ffmpeg" in item.keywords and not ffmpeg_available():
            item.add_marker(skip_ffmpeg)
        if "bsdtar" in item.keywords and not bsdtar_available():
            item.add_marker(skip_bsdtar)
        if "gui" in item.keywords and not pytestqt_available():
            item.add_marker(skip_gui)


@pytest.fixture(autouse=True)
def _quiet_com_teardown(request: pytest.FixtureRequest):
    """Silence faulthandler for Office tests only.

    Releasing the last automation reference makes COM tear down the RPC channel to the server,
    and the RPC runtime raises *handled* structured exceptions while doing so
    (``0x800706BE`` RPC_S_CALL_FAILED, ``0x800706BA`` RPC_S_SERVER_UNAVAILABLE,
    ``0x80010108`` RPC_E_DISCONNECTED).  They are first-chance exceptions that Python cannot
    catch and that never reach the application - but pytest enables ``faulthandler``, which
    prints an alarming "Windows fatal exception" stack dump for each one.  Only the Office tests
    are affected, so faulthandler is disabled just for them and restored afterwards.
    """
    if "office" not in request.keywords:
        yield
        return
    import faulthandler

    was_enabled = faulthandler.is_enabled()
    faulthandler.disable()
    try:
        yield
    finally:
        if was_enabled:
            faulthandler.enable()


# --------------------------------------------------------------------------- #
# Application directories
# --------------------------------------------------------------------------- #

@pytest.fixture
def settings_path(tmp_path, monkeypatch) -> Path:
    """Point every app directory (config/logs/cache/tmp) at ``tmp_path`` and return the settings.json path."""
    from offconv import paths

    root = tmp_path / "appdata"
    paths.set_override_root(root)
    monkeypatch.setattr(paths, "legacy_settings_file", lambda: tmp_path / ".converter_settings.json")
    paths.ensure_dirs()
    try:
        yield paths.settings_file()
    finally:
        paths.set_override_root(None)


@pytest.fixture
def app_settings(settings_path):
    """A default ``AppSettings`` whose directories live under tmp_path."""
    from offconv.core.settings import AppSettings

    settings = AppSettings(language="en")
    settings.cpu_workers = 2
    settings.media_workers = 1
    return settings


@pytest.fixture
def paths_unicode(tmp_path):
    """Copy sample files into a Turkish folder name with spaces/parentheses and into a > 260-char path.

    Returns ``paths_unicode(source) -> (unicode_path, long_path)`` where ``long_path`` uses the ``\\\\?\\``
    prefix so it can be created even when LongPathsEnabled is off.
    """
    from offconv import paths

    def _make(source: Path) -> tuple[Path, Path]:
        source = Path(source)
        unicode_dir = tmp_path / "İnsan-Bilgisayar Etkileşimi"
        unicode_dir.mkdir(parents=True, exist_ok=True)
        unicode_path = unicode_dir / f"ders 1 (kopya){source.suffix}"
        shutil.copyfile(source, unicode_path)
        deep = tmp_path / ("ç" * 60 + "-uzun-klasör-adı") / ("ğ" * 80) / ("ü" * 80)
        long_dir = Path(paths.long_path(deep))
        long_dir.mkdir(parents=True, exist_ok=True)
        long_path = long_dir / ("çok-uzun-dosya-adı-" + "ş" * 40 + source.suffix)
        assert len(str(paths.strip_long_prefix(long_path))) > 260
        shutil.copyfile(source, long_path)
        return unicode_path, long_path

    return _make


# --------------------------------------------------------------------------- #
# Fake backends / converters / engine
# --------------------------------------------------------------------------- #

@pytest.fixture
def fake_backends(app_settings):
    """A ``BackendRegistry`` with every builtin backend forced available; flip with ``.force(id, False)``."""
    from offconv.core.backends import BUILTIN_BACKENDS, BackendRegistry, ProbeResult

    registry = BackendRegistry(app_settings)
    for backend in BUILTIN_BACKENDS:
        registry.force(backend.id, ProbeResult(True, version="fake"))
    return registry


class FakeCalls:
    """Shared, thread-safe record of fake converter invocations."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.active = 0
        self.max_active = 0
        self.attempts: dict[tuple[str, str], int] = {}
        self.child_pids: list[int] = []

    def begin(self, converter_id: str, job_id: str) -> dict[str, Any]:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            key = (converter_id, job_id)
            self.attempts[key] = self.attempts.get(key, 0) + 1
            record = {"converter": converter_id, "job": job_id, "thread": threading.get_ident(),
                      "start": time.monotonic(), "end": None, "attempt": self.attempts[key]}
            self.calls.append(record)
        return record

    def end(self, record: dict[str, Any]) -> None:
        with self.lock:
            self.active -= 1
            record["end"] = time.monotonic()

    def for_converter(self, converter_id: str) -> list[dict[str, Any]]:
        with self.lock:
            return [c for c in self.calls if c["converter"] == converter_id]


def _fake_schema():
    from offconv.core.options import OptionSpec, OptionsSchema

    return OptionsSchema([
        OptionSpec("sleep", "float", 0.0, "opt.quality", min=0, max=60),
        OptionSpec("steps", "int", 4, "opt.quality", min=1, max=100),
        OptionSpec("fail_times", "int", 0, "opt.quality", min=0, max=10),
        OptionSpec("fail_retryable", "bool", False, "opt.quality"),
        OptionSpec("spawn_sleep", "float", 0.0, "opt.quality", min=0, max=120),
        OptionSpec("garbage", "bool", False, "opt.quality"),
        OptionSpec("outputs", "int", 3, "opt.quality", min=1, max=50),
        OptionSpec("ignore_cancel", "bool", False, "opt.quality"),
        OptionSpec("hang", "bool", False, "opt.quality"),
        OptionSpec("quality", "int", 80, "opt.quality", min=1, max=100),
        OptionSpec("tag", "str", "", "opt.quality", group="advanced"),
    ])


def _make_fake_converter(calls: FakeCalls, converter_id: str, capabilities, *, behavior=None, options=None,
                         chain_options=None):
    from offconv import paths
    from offconv.core.converter import Arity, Converter, ConvertResult
    from offconv.core.errors import ConversionError

    def default_behavior(self, ctx, inputs, target, op, opts):
        record = calls.begin(converter_id, ctx.job_id)
        try:
            steps = max(1, int(opts.get("steps", 4)))
            total_sleep = float(opts.get("sleep", 0.0))
            for i in range(steps):
                if not opts.get("ignore_cancel"):
                    ctx.check_cancel()
                if total_sleep:
                    time.sleep(total_sleep / steps)
                ctx.progress((i + 1) / steps, f"step {i + 1}/{steps}")
            if opts.get("hang"):
                # cooperative hang: wait until cancelled (watchdog / cancel tests)
                while not ctx.cancel.is_set():
                    time.sleep(0.02)
                ctx.check_cancel()
            if opts.get("spawn_sleep"):
                def parse(line: str):
                    if line.strip().isdigit():
                        with calls.lock:
                            calls.child_pids.append(int(line.strip()))
                    return

                code = f"import os,sys,time; print(os.getpid(), flush=True); time.sleep({float(opts['spawn_sleep'])})"
                ctx.run([sys.executable, "-c", code], progress=parse)
            attempt = record["attempt"]
            if attempt <= int(opts.get("fail_times", 0)):
                raise ConversionError(f"fake failure #{attempt}", retryable=bool(opts.get("fail_retryable")),
                                      kind="generic", code="fake")
            data = b"\x00garbage\x00" if opts.get("garbage") else Path(paths.fs_path(inputs[0])).read_bytes()
            cap = next((c for c in self.capabilities if c.target == target and c.op == op), self.capabilities[0])
            if cap.arity is Arity.ONE_TO_MANY and ctx.output_plan is not None:
                outs = []
                for i in range(int(opts.get("outputs", 3))):
                    p = ctx.multi_output(i + 1, page=i + 1)
                    Path(paths.fs_path(p)).write_bytes(data)
                    outs.append(p)
                return ConvertResult(outs, info={"pages": len(outs)})
            out = ctx.temp_output(ctx.planned_outputs[0])
            Path(paths.fs_path(out)).write_bytes(data)
            return ConvertResult([out], info={"tag": opts.get("tag", "")})
        finally:
            calls.end(record)

    attrs = {
        "id": converter_id,
        "name": f"fake.{converter_id}",
        "capabilities": tuple(capabilities),
        "options": options if options is not None else _fake_schema(),
        "chain_options": chain_options if chain_options is not None else __import__(
            "offconv.core.options", fromlist=["OptionsSchema"]).OptionsSchema(()),
        "convert": behavior if behavior is not None else default_behavior,
    }
    return type(f"Fake_{converter_id}", (Converter,), attrs)


class FakeConverterFactory:
    """Builds controllable ``Converter`` classes; ``calls`` records what ran where."""

    def __init__(self) -> None:
        self.calls = FakeCalls()

    def make(self, converter_id: str, sources, target: str, *, op: str | None = None, lane: str = "cpu",
             requires=(), arity=None, hub: bool = False, fidelity=None, priority: int = 0,
             timeout_s: int | None = 600, behavior=None, options=None, chain_options=None,
             extra_capabilities=()):
        from offconv.core.converter import Arity, Capability, Fidelity

        cap = Capability(frozenset(sources), target, op=op, requires=tuple(requires),
                         arity=arity or Arity.ONE_TO_ONE, fidelity=fidelity or Fidelity.NATIVE,
                         priority=priority, lane=lane, hub=hub, timeout_s=timeout_s)
        return _make_fake_converter(self.calls, converter_id, (cap, *extra_capabilities), behavior=behavior,
                                    options=options, chain_options=chain_options)

    def capability(self, sources, target: str, **kw):
        from offconv.core.converter import Capability

        return Capability(frozenset(sources), target, **kw)


@pytest.fixture
def fake_converters() -> FakeConverterFactory:
    return FakeConverterFactory()


class EngineHarness:
    """Engine + registry + in-memory sink for tests."""

    def __init__(self, engine, registry, backends, settings, session_tmp: Path) -> None:
        self.engine = engine
        self.registry = registry
        self.backends = backends
        self.settings = settings
        self.session_tmp = session_tmp
        self.events: list = []
        self._cv = threading.Condition()

    def sink(self, event) -> None:
        with self._cv:
            self.events.append(event)
            self._cv.notify_all()

    def wait_for(self, predicate, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cv:
            while not predicate():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cv.wait(min(0.05, remaining))
            return True

    def wait_batch(self, timeout: float = 10.0) -> dict:
        ok = self.wait_for(lambda: any(e.kind == "batch_done" for e in self.events), timeout)
        assert ok, f"batch did not finish within {timeout}s; states={[j.state.value for j in self.engine.jobs()]}"
        return [e for e in self.events if e.kind == "batch_done"][-1].payload

    def wait_state(self, job_id: str, *states, timeout: float = 10.0):
        wanted = {s.value if hasattr(s, "value") else s for s in states}
        ok = self.wait_for(lambda: (self.engine.get(job_id) is not None and
                                    self.engine.get(job_id).state.value in wanted), timeout)
        assert ok, f"job {job_id} did not reach {wanted}; now {self.engine.get(job_id)}"
        return self.engine.get(job_id)

    def events_for(self, job_id: str) -> list:
        return [e for e in self.events if e.job_id == job_id]

    def states(self, job_id: str) -> list[str]:
        return [e.payload["state"] for e in self.events if e.job_id == job_id and e.kind == "state"]

    def temp_leftovers(self, directory: Path) -> list[Path]:
        """Every ``*.offconv-tmp-*`` entry left in *directory* (must be empty after every job)."""
        from offconv.core import naming

        return naming.find_temp_paths(Path(directory))

    def run(self, inputs, target, **kw) -> list:
        """Submit, start and wait for the batch; returns the final snapshots in submit order."""
        timeout = kw.pop("timeout", 20.0)
        snaps = self.engine.submit([Path(p) for p in inputs], target, **kw)
        self.engine.start()
        self.wait_batch(timeout)
        return [self.engine.get(s.id) for s in snaps]


@pytest.fixture
def engine(app_settings, fake_backends, tmp_path):
    """Engine harness with small lanes (cpu=2, media=1, io=1, one STA lane per Office app)."""
    from offconv.core.engine import ConversionEngine
    from offconv.core.lanes import PoolLane, StaLane
    from offconv.core.registry import ConverterRegistry

    registry = ConverterRegistry(fake_backends)
    lanes = {"cpu": PoolLane("cpu", 2), "media": PoolLane("media", 1), "io": PoolLane("io", 1)}
    for app in ("word", "powerpoint", "excel"):
        lanes[f"office.{app}"] = StaLane(f"office.{app}")
    session_tmp = tmp_path / "session"
    harness: EngineHarness | None = None

    def sink(event):
        assert harness is not None
        harness.sink(event)

    eng = ConversionEngine(registry, fake_backends, app_settings, sink, lanes=lanes, session_tmp=session_tmp)
    harness = EngineHarness(eng, registry, fake_backends, app_settings, session_tmp)
    try:
        yield harness
    finally:
        eng.shutdown(wait=True)
