"""Settings tests (DESIGN 4.8 / 9.2): defaults, atomic write, recovery, legacy import, Store Python.

Every test runs with the app directories redirected into ``tmp_path`` by the ``settings_path``
fixture, so nothing here ever touches the real ``%APPDATA%`` / ``%LOCALAPPDATA%``.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from offconv import paths
from offconv.core import settings as settings_mod
from offconv.core.naming import Collision, OutputMode, OutputPolicy
from offconv.core.settings import SCHEMA_VERSION, AppSettings

LEGACY_SAMPLE = {"theme": "flatly", "last_output_dir": "%USERPROFILE%/Desktop", "max_workers": 8}


def write_json(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# The test harness itself must not touch the user profile
# --------------------------------------------------------------------------- #

def test_every_app_directory_lives_under_tmp_path(settings_path, tmp_path) -> None:
    for directory in (paths.config_dir(), paths.logs_dir(), paths.cache_dir(), paths.temp_dir(),
                      paths.presets_dir()):
        assert tmp_path in directory.parents or directory == tmp_path, directory
    assert settings_path == paths.settings_file()
    assert paths.history_db().parent == paths.config_dir()
    assert paths.legacy_settings_file() == tmp_path / ".converter_settings.json"
    assert paths.override_root() is not None


def test_the_override_is_released_after_the_fixture(tmp_path) -> None:
    assert paths.override_root() is None


# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #

def test_defaults_match_the_design_table() -> None:
    s = AppSettings()
    assert s.schema_version == SCHEMA_VERSION == 2
    assert s.language == "tr"
    assert s.theme == "system"
    assert s.output == OutputPolicy()
    assert (s.open_folder_when_done, s.sound_when_done, s.toast_when_done) == (False, True, True)
    assert (s.taskbar_progress, s.confirm_close_while_running, s.recurse_folders) == (True, True, True)
    assert s.clear_done_on_start is False
    assert s.remembered_targets == {}
    assert s.pinned_presets == ["lecture-pdf", "handout-6", "avi-mp4", "heic-jpg"]
    assert (s.cpu_workers, s.media_workers) == (0, 2)
    assert (s.office_timeout_s, s.office_idle_quit_s) == (300, 60)
    assert s.minimize_office_windows is True
    assert (s.ffmpeg_path, s.soffice_path) == ("", "")
    assert s.hw_encoding == "auto"
    assert s.log_level == "INFO"
    assert s.keep_temp is False
    assert s.first_run_done is False
    assert s.probe_cache == {}


def test_default_output_policy() -> None:
    policy = AppSettings().output
    assert policy.mode is OutputMode.SAME_DIR
    assert policy.collision is Collision.RENAME
    assert policy.template == "{stem}"
    assert policy.mirror_tree is True


def test_mutable_defaults_are_not_shared() -> None:
    a, b = AppSettings(), AppSettings()
    a.pinned_presets.append("x")
    a.remembered_targets["png"] = "jpg"
    assert b.pinned_presets == ["lecture-pdf", "handout-6", "avi-mp4", "heic-jpg"]
    assert b.remembered_targets == {}


def test_detect_ui_language_is_supported() -> None:
    assert settings_mod.detect_ui_language() in ("tr", "en")


# --------------------------------------------------------------------------- #
# Load / save
# --------------------------------------------------------------------------- #

def test_load_without_a_file_returns_defaults(settings_path) -> None:
    loaded = settings_mod.load(settings_path)
    assert loaded.schema_version == SCHEMA_VERSION
    assert loaded.language in ("tr", "en")
    assert not settings_path.exists(), "load() must not create the file"


def test_save_is_atomic_and_leaves_no_temp_file(settings_path) -> None:
    settings = AppSettings(language="en", theme="dark")
    written = settings_mod.save(settings, settings_path)
    assert written == settings_path
    assert settings_path.is_file()
    assert list(settings_path.parent.glob("*.tmp-*")) == []
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    assert data["language"] == "en" and data["theme"] == "dark"
    assert data["schema_version"] == SCHEMA_VERSION
    assert isinstance(data["output"], dict)


def test_save_creates_missing_directories(tmp_path) -> None:
    target = tmp_path / "deep" / "nested" / "settings.json"
    settings_mod.save(AppSettings(), target)
    assert target.is_file()


def test_save_overwrites_in_place(settings_path) -> None:
    settings_mod.save(AppSettings(language="en"), settings_path)
    settings_mod.save(AppSettings(language="tr"), settings_path)
    assert json.loads(settings_path.read_text(encoding="utf-8"))["language"] == "tr"
    assert list(settings_path.parent.glob("*.tmp-*")) == []


def test_round_trip_preserves_every_field(settings_path, tmp_path) -> None:
    original = AppSettings(
        language="en",
        theme="dark",
        output=OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=tmp_path / "çıktı",
                            subdir_name="dönüştürülen", template="{stem}_{target}",
                            collision=Collision.OVERWRITE, mirror_tree=False),
        open_folder_when_done=True,
        remembered_targets={"pdf": "png", "docx": "pdf:compress"},
        pinned_presets=["web-image"],
        cpu_workers=4,
        media_workers=1,
        office_timeout_s=120,
        ffmpeg_path=str(tmp_path / "ffmpeg.exe"),
        splitter_sizes=[240, 800],
        first_run_done=True,
        probe_cache={"ffmpeg:1.2": {"hw": ["qsv"]}},
    )
    settings_mod.save(original, settings_path)
    loaded = settings_mod.load(settings_path)
    assert loaded.to_dict() == original.to_dict()
    assert loaded.output.base_dir == tmp_path / "çıktı"
    assert loaded.remembered_target("docx") == ("pdf", "compress")
    assert loaded.remembered_target("pdf") == ("png", None)
    assert loaded.remembered_target("xlsx") is None


def test_remember_target_round_trip() -> None:
    settings = AppSettings()
    settings.remember_target("pptx", "pdf", None)
    settings.remember_target("mkv", "mp4", "remux")
    assert settings.remembered_targets == {"pptx": "pdf", "mkv": "mp4:remux"}
    assert settings.remembered_target("mkv") == ("mp4", "remux")


# --------------------------------------------------------------------------- #
# Corrupt files
# --------------------------------------------------------------------------- #

def test_a_corrupt_settings_file_is_set_aside(settings_path) -> None:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("{ this is not json", encoding="utf-8")
    loaded = settings_mod.load(settings_path)
    assert loaded.theme == "system" and loaded.schema_version == SCHEMA_VERSION
    assert not settings_path.exists()
    bad = list(settings_path.parent.glob("settings.json.bad-*"))
    assert len(bad) == 1
    assert bad[0].read_text(encoding="utf-8") == "{ this is not json"


def test_a_settings_file_that_is_not_an_object_is_set_aside(settings_path) -> None:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("[1, 2, 3]", encoding="utf-8")
    settings_mod.load(settings_path)
    assert len(list(settings_path.parent.glob("settings.json.bad-*"))) == 1


def test_unknown_and_badly_typed_keys_are_ignored(settings_path) -> None:
    write_json(settings_path, {"schema_version": 2, "language": "de", "theme": "neon",
                               "cpu_workers": "not a number", "pinned_presets": "nope",
                               "who_is_this": True})
    loaded = settings_mod.load(settings_path)
    assert loaded.language == "en"          # unsupported language falls back
    assert loaded.theme == "system"         # unsupported theme falls back
    assert loaded.cpu_workers == 0          # uncoercible value falls back to the default
    assert loaded.pinned_presets == list(settings_mod.DEFAULT_PINNED)
    assert not hasattr(loaded, "who_is_this")


def test_a_partial_settings_file_keeps_the_other_defaults(settings_path) -> None:
    write_json(settings_path, {"theme": "light"})
    loaded = settings_mod.load(settings_path)
    assert loaded.theme == "light"
    assert loaded.media_workers == 2
    assert loaded.output == OutputPolicy()


# --------------------------------------------------------------------------- #
# Migrations
# --------------------------------------------------------------------------- #

def test_migrate_lifts_a_v1_file(settings_path) -> None:
    raw = settings_mod.migrate({"schema_version": 1, "output_dir": "D:/out", "max_workers": 6})
    assert raw["schema_version"] == SCHEMA_VERSION
    assert raw["output"] == {"mode": "fixed_dir", "base_dir": "D:/out"}
    assert raw["cpu_workers"] == 6
    assert "output_dir" not in raw and "max_workers" not in raw


def test_migrate_of_a_v1_file_without_an_output_dir(settings_path) -> None:
    raw = settings_mod.migrate({"schema_version": 1, "output_dir": "", "max_workers": 0})
    assert raw["output"] == {"mode": "same_dir", "base_dir": None}
    assert raw["cpu_workers"] == 0


def test_migration_runs_on_load(settings_path) -> None:
    write_json(settings_path, {"schema_version": 1, "output_dir": "D:/out", "max_workers": 6})
    loaded = settings_mod.load(settings_path)
    assert loaded.schema_version == SCHEMA_VERSION
    assert loaded.output.mode is OutputMode.FIXED_DIR
    assert loaded.output.base_dir == Path("D:/out")
    assert loaded.cpu_workers == 6


def test_a_current_file_is_not_migrated(settings_path) -> None:
    raw = {"schema_version": 2, "cpu_workers": 3, "max_workers": 99}
    assert settings_mod.migrate(raw)["cpu_workers"] == 3


# --------------------------------------------------------------------------- #
# Legacy ~/.converter_settings.json
# --------------------------------------------------------------------------- #

def test_legacy_settings_are_imported_on_first_run(settings_path, tmp_path) -> None:
    write_json(paths.legacy_settings_file(), LEGACY_SAMPLE)
    loaded = settings_mod.load(settings_path)
    assert loaded.theme == "light"                                   # flatly -> light
    assert loaded.output.base_dir == Path("%USERPROFILE%/Desktop")   # last_output_dir
    assert loaded.output.mode is OutputMode.SAME_DIR                 # ... but the mode stays same_dir
    assert loaded.cpu_workers == 8                                   # max_workers


@pytest.mark.parametrize(("legacy_theme", "expected"), [
    ("flatly", "light"), ("cosmo", "light"), ("litera", "light"), ("minty", "light"),
    ("darkly", "dark"), ("superhero", "dark"), ("cyborg", "dark"), ("solar", "dark"), ("vapor", "dark"),
    ("some-unknown-theme", "light"), ("", "system"),
])
def test_legacy_theme_mapping(settings_path, legacy_theme: str, expected: str) -> None:
    write_json(paths.legacy_settings_file(), {"theme": legacy_theme})
    assert settings_mod.load(settings_path).theme == expected


def test_legacy_import_is_skipped_when_settings_exist(settings_path) -> None:
    write_json(paths.legacy_settings_file(), LEGACY_SAMPLE)
    settings_mod.save(AppSettings(language="en", theme="dark"), settings_path)
    loaded = settings_mod.load(settings_path)
    assert loaded.theme == "dark"
    assert loaded.cpu_workers == 0


def test_a_corrupt_legacy_file_is_ignored(settings_path) -> None:
    legacy = paths.legacy_settings_file()
    legacy.write_text("<<not json>>", encoding="utf-8")
    assert settings_mod.import_legacy(legacy) is None
    assert settings_mod.load(settings_path).theme == "system"


def test_import_legacy_of_a_missing_file(tmp_path) -> None:
    assert settings_mod.import_legacy(tmp_path / "nothing.json") is None


def test_apply_legacy_is_public(tmp_path) -> None:
    settings = settings_mod.apply_legacy(AppSettings(), {"theme": "darkly", "max_workers": 3})
    assert settings.theme == "dark" and settings.cpu_workers == 3
    # a negative worker count is ignored
    assert settings_mod.apply_legacy(AppSettings(), {"max_workers": -1}).cpu_workers == 0


# --------------------------------------------------------------------------- #
# Store Python detection
# --------------------------------------------------------------------------- #

STORE_EXE = r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.11_3.11.9_x64__qbz5n2kfra8p0\python.exe"


def test_store_python_is_detected_from_the_executable(monkeypatch) -> None:
    monkeypatch.setattr(sys, "executable", STORE_EXE)
    assert paths.is_store_python() is True
    assert paths.is_store_python(STORE_EXE) is True


def test_a_normal_interpreter_is_not_store_python(monkeypatch, tmp_path) -> None:
    exe = tmp_path / "Python311" / "python.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert paths.is_store_python() is False


def test_a_venv_on_top_of_store_python_is_detected(monkeypatch, tmp_path) -> None:
    venv = tmp_path / ".venv"
    (venv / "Scripts").mkdir(parents=True)
    exe = venv / "Scripts" / "python.exe"
    exe.write_bytes(b"")
    (venv / "pyvenv.cfg").write_text(
        f"home = {Path(STORE_EXE).parent}\ninclude-system-site-packages = false\nversion = 3.11.9\n",
        encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert paths.is_store_python() is True


def test_a_venv_on_top_of_a_normal_python_is_not_detected(monkeypatch, tmp_path) -> None:
    venv = tmp_path / ".venv"
    (venv / "Scripts").mkdir(parents=True)
    exe = venv / "Scripts" / "python.exe"
    exe.write_bytes(b"")
    (venv / "pyvenv.cfg").write_text("home = C:\\Python311\nversion = 3.11.9\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert paths.is_store_python() is False


def test_the_repo_interpreter_answers_without_raising() -> None:
    assert paths.is_store_python() in (True, False)


# --------------------------------------------------------------------------- #
# Directory layout
# --------------------------------------------------------------------------- #

def test_ensure_dirs_creates_everything(settings_path) -> None:
    paths.ensure_dirs()
    for directory in (paths.config_dir(), paths.logs_dir(), paths.cache_dir(), paths.temp_dir(),
                      paths.presets_dir()):
        assert directory.is_dir()


def test_session_temp_is_created_and_swept(settings_path) -> None:
    session = paths.new_session_temp()
    try:
        assert session.is_dir()
        assert session.name.startswith(paths.SESSION_PREFIX)
        assert str(os.getpid()) in session.name
        # our own session is never swept
        paths.sweep_stale_sessions()
        assert session.is_dir()
    finally:
        if session.is_dir():
            for child in session.iterdir():
                child.unlink()
            session.rmdir()


def test_a_stale_session_folder_is_swept(settings_path) -> None:
    stale = paths.temp_dir() / f"{paths.SESSION_PREFIX}999999-abcdef"
    stale.mkdir(parents=True)
    (stale / "leftover.tmp").write_text("x", encoding="utf-8")
    assert paths.sweep_stale_sessions() >= 1
    assert not stale.exists()
