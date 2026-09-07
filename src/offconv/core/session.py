"""Session facade wiring settings, backends, registry, presets, history and the engine (Section 4.12)."""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from offconv import i18n, paths
from offconv import log as applog
from offconv.core import settings as settings_mod
from offconv.core.backends import BackendRegistry
from offconv.core.engine import ConversionEngine
from offconv.core.history import History
from offconv.core.jobs import JobEvent
from offconv.core.presets import PresetStore
from offconv.core.registry import ConverterRegistry
from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.session")


@dataclass
class Session:
    """Everything the GUI / CLI need, built once per process."""

    settings: AppSettings
    backends: BackendRegistry
    registry: ConverterRegistry
    presets: PresetStore
    history: History
    engine: ConversionEngine
    settings_path: Path

    @classmethod
    def build(cls, sink: Callable[[JobEvent], None], *, settings_path: Path | None = None) -> Session:
        """Load settings, configure logging / language, probe nothing yet, load converters, start the engine."""
        paths.ensure_dirs()
        settings_file = settings_path or paths.settings_file()
        settings = settings_mod.load(settings_file)
        applog.setup_logging(settings.log_level, paths.logs_dir())
        i18n.set_language(settings.language)
        try:
            paths.sweep_stale_sessions()
        except Exception as exc:
            log.debug("session sweep failed: %s", exc)
        backends = BackendRegistry(settings)
        registry = ConverterRegistry(backends)
        registry.load()
        history = History(paths.history_db())
        presets = PresetStore(registry, paths.presets_dir())
        for warning in presets.warnings:
            log.warning("preset: %s", warning)
        engine = ConversionEngine(registry, backends, settings, sink, history=history)
        return cls(settings, backends, registry, presets, history, engine, settings_file)

    def save_settings(self) -> None:
        settings_mod.save(self.settings, self.settings_path)

    def close(self) -> None:
        """Shut the engine down, persist settings and close the history database."""
        try:
            self.engine.shutdown(wait=True)
        finally:
            try:
                self.save_settings()
            except OSError as exc:
                log.warning("cannot save settings: %s", exc)
            self.history.close()
