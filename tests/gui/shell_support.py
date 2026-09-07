"""Helpers shared by the GUI-shell tests (loaded by path, like ``tests/fixtures/make_fixtures.py``).

Everything here builds a *fake* stack: fake converters on real format ids, forced-available backends
and an engine whose lanes are small thread pools.  No Office process, no ffmpeg, no real conversion.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

# Sample routes covering three categories, so the queue model has something to group.
ROUTES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("fake.slides", ("pptx", "ppt"), "pdf"),
    ("fake.words", ("docx", "doc"), "pdf"),
    ("fake.images", ("png", "heic"), "jpg"),
    ("fake.images_pdf", ("png", "jpg", "heic"), "pdf"),
    ("fake.jpeg", ("jpg",), "png"),
    ("fake.video", ("mp4", "avi"), "mp3"),
    ("fake.text", ("txt",), "md"),
)


def build_registry(factory: Any, backends: Any) -> Any:
    """A :class:`ConverterRegistry` holding only the fake converters of :data:`ROUTES`."""
    from offconv.core.registry import ConverterRegistry

    registry = ConverterRegistry(backends)
    for converter_id, sources, target in ROUTES:
        registry.register(factory.make(converter_id, list(sources), target))
    return registry


def build_engine(registry: Any, backends: Any, settings: Any, sink: Any, session_tmp: Path) -> Any:
    """An engine with tiny pool lanes and no Office lane (nothing can start EXCEL.EXE)."""
    from offconv.core.engine import ConversionEngine
    from offconv.core.lanes import PoolLane

    lanes = {"cpu": PoolLane("cpu", 2), "media": PoolLane("media", 1), "io": PoolLane("io", 1)}
    return ConversionEngine(registry, backends, settings, sink, lanes=lanes, session_tmp=session_tmp)


def build_session(factory: Any, backends: Any, settings: Any, sink: Any, tmp_path: Path,
                  settings_path: Path) -> Any:
    """A :class:`offconv.core.session.Session` wired to the fake stack."""
    from offconv.core.history import History
    from offconv.core.presets import PresetStore
    from offconv.core.session import Session

    registry = build_registry(factory, backends)
    engine = build_engine(registry, backends, settings, sink, tmp_path / "session")
    history = History(tmp_path / "history.db")
    presets = PresetStore(None, tmp_path / "presets")
    return Session(settings, backends, registry, presets, history, engine, settings_path)


def close_session(session: Any) -> None:
    """Shut the engine down and close the history database (never writes settings)."""
    try:
        session.engine.shutdown(wait=True)
    finally:
        session.history.close()


def make_files(directory: Path, names: list[str], size: int = 64) -> list[Path]:
    """Create dummy input files; the engine falls back to extension detection for them."""
    directory.mkdir(parents=True, exist_ok=True)
    created = []
    for name in names:
        path = directory / name
        path.write_bytes(b"\x00" * size)
        created.append(path)
    return created


def drain(bridge: Any, times: int = 3) -> None:
    """Drain the bridge queue synchronously (tests do not spin the 50 ms timer)."""
    for _ in range(times):
        bridge.drain()
