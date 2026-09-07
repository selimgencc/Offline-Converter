"""Application settings: dataclass <-> ``settings.json`` with migrations and the legacy import (Section 4.8)."""
from __future__ import annotations

import ctypes
import dataclasses
import json
import locale
import logging
import os
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from offconv import paths
from offconv.core.naming import OutputPolicy

log = logging.getLogger("offconv.settings")

SCHEMA_VERSION = 2
DEFAULT_PINNED = ["lecture-pdf", "handout-6", "avi-mp4", "heic-jpg"]

LEGACY_LIGHT_THEMES = {"flatly", "cosmo", "litera", "minty", "lumen", "sandstone", "yeti", "pulse", "united",
                       "morph", "journal", "simplex", "cerculean", "cerulean", "spacelab", "default"}
LEGACY_DARK_THEMES = {"darkly", "superhero", "cyborg", "solar", "vapor", "slate"}


def detect_ui_language() -> str:
    """``"tr"`` when the Windows UI language is Turkish, else ``"en"``."""
    if os.name == "nt":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
            if lang_id & 0x3FF == 0x1F:  # LANG_TURKISH
                return "tr"
            return "en"
        except Exception:
            pass
    try:
        name = (locale.getlocale()[0] or "").lower()
    except ValueError:
        name = ""
    return "tr" if name.startswith(("tr", "turkish")) else "en"


@dataclass
class AppSettings:
    """Persistent user settings (see Section 4.8 for field semantics)."""

    schema_version: int = SCHEMA_VERSION
    language: str = "tr"
    theme: str = "system"
    output: OutputPolicy = field(default_factory=OutputPolicy)
    open_folder_when_done: bool = False
    sound_when_done: bool = True
    toast_when_done: bool = True
    taskbar_progress: bool = True
    confirm_close_while_running: bool = True
    recurse_folders: bool = True
    clear_done_on_start: bool = False
    remembered_targets: dict[str, str] = field(default_factory=dict)
    pinned_presets: list[str] = field(default_factory=lambda: list(DEFAULT_PINNED))
    cpu_workers: int = 0
    media_workers: int = 2
    office_timeout_s: int = 300
    office_idle_quit_s: int = 60
    minimize_office_windows: bool = True
    ffmpeg_path: str = ""
    soffice_path: str = ""
    hw_encoding: str = "auto"
    log_level: str = "INFO"
    keep_temp: bool = False
    window_geometry: str = ""
    window_state: str = ""
    splitter_sizes: list[int] = field(default_factory=list)
    first_run_done: bool = False
    probe_cache: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------ helpers
    def to_dict(self) -> dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["output"] = self.output.to_dict()
        data["remembered_targets"] = dict(self.remembered_targets)
        data["pinned_presets"] = list(self.pinned_presets)
        data["splitter_sizes"] = list(self.splitter_sizes)
        data["probe_cache"] = dict(self.probe_cache)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppSettings:
        known = {f.name: f for f in fields(cls)}
        kwargs: dict[str, Any] = {}
        for name, value in data.items():
            if name not in known:
                continue
            if name == "output":
                kwargs[name] = OutputPolicy.from_dict(value if isinstance(value, dict) else None)
                continue
            kwargs[name] = _coerce_field(known[name], value)
        settings = cls(**kwargs)
        settings.language = settings.language if settings.language in ("tr", "en") else "en"
        settings.theme = settings.theme if settings.theme in ("system", "light", "dark") else "system"
        settings.schema_version = SCHEMA_VERSION
        return settings

    def remembered_target(self, source_format: str) -> tuple[str, str | None] | None:
        """``(target, op)`` remembered for *source_format*."""
        value = self.remembered_targets.get(source_format)
        if not value:
            return None
        target, _, op = value.partition(":")
        return (target, op or None)

    def remember_target(self, source_format: str, target: str, op: str | None) -> None:
        self.remembered_targets[source_format] = f"{target}:{op}" if op else target


def _coerce_field(f: dataclasses.Field, value: Any) -> Any:
    default = f.default if f.default is not dataclasses.MISSING else (
        f.default_factory() if f.default_factory is not dataclasses.MISSING else None)  # type: ignore[misc]
    try:
        if isinstance(default, bool):
            return bool(value)
        if isinstance(default, int):
            return int(value)
        if isinstance(default, str):
            return str(value) if value is not None else ""
        if isinstance(default, list):
            return list(value) if isinstance(value, (list, tuple)) else list(default)
        if isinstance(default, dict):
            return dict(value) if isinstance(value, dict) else dict(default)
    except (TypeError, ValueError):
        return default
    return value


# --------------------------------------------------------------------------- #
# Load / save
# --------------------------------------------------------------------------- #

def load(path: Path | None = None) -> AppSettings:
    """Read ``settings.json`` (defaults + legacy import on first run; corrupt files are set aside)."""
    path = path or paths.settings_file()
    if not path.is_file():
        settings = AppSettings(language=detect_ui_language())
        legacy = import_legacy(paths.legacy_settings_file())
        if legacy:
            _apply_legacy(settings, legacy)
        return settings
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("settings root is not an object")
    except (OSError, ValueError) as exc:
        bad = path.with_name(f"{path.name}.bad-{int(time.time())}")
        try:
            path.replace(bad)
            log.warning("corrupt settings file moved to %s (%s)", bad, exc)
        except OSError:
            log.exception("corrupt settings file %s could not be moved aside", path)
        return AppSettings(language=detect_ui_language())
    raw = migrate(raw)
    return AppSettings.from_dict(raw)


def save(settings: AppSettings, path: Path | None = None) -> Path:
    """Atomically write ``settings.json`` (temp file + ``os.replace``)."""
    path = path or paths.settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(settings.to_dict(), indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)
    return path


def migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """Apply schema migrations by ``schema_version`` and return the updated dict."""
    version = int(raw.get("schema_version") or 1)
    data = dict(raw)
    if version < 2:
        # v1 (never shipped in this layout) stored the output folder flat.
        if "output_dir" in data and "output" not in data:
            data["output"] = {"mode": "fixed_dir" if data["output_dir"] else "same_dir",
                              "base_dir": data["output_dir"] or None}
        data.pop("output_dir", None)
        if "max_workers" in data and "cpu_workers" not in data:
            data["cpu_workers"] = data.pop("max_workers") or 0
    data["schema_version"] = SCHEMA_VERSION
    return data


def import_legacy(path: Path) -> dict[str, Any] | None:
    """Read the v1 ``~/.converter_settings.json`` (``theme``, ``last_output_dir``, ``max_workers``)."""
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _apply_legacy(settings: AppSettings, legacy: dict[str, Any]) -> None:
    theme = str(legacy.get("theme") or "").lower()
    if theme in LEGACY_DARK_THEMES:
        settings.theme = "dark"
    elif theme in LEGACY_LIGHT_THEMES or theme:
        settings.theme = "light"
    out_dir = legacy.get("last_output_dir")
    if out_dir:
        settings.output = settings.output.with_overrides(base_dir=Path(str(out_dir)))
    workers = legacy.get("max_workers")
    if isinstance(workers, int) and workers > 0:
        settings.cpu_workers = workers
    log.info("imported legacy settings from %s", paths.legacy_settings_file())


def apply_legacy(settings: AppSettings, legacy: dict[str, Any]) -> AppSettings:
    """Public wrapper used by tests and the CLI ``doctor`` command."""
    _apply_legacy(settings, legacy)
    return settings
