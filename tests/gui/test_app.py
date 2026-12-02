"""The QApplication bootstrap: argv, HiDPI policy, style choice and the core/Qt separation."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

FORBIDDEN = ("PySide6", "shiboken6", "PyQt6", "PyQt5")
QT_FREE_PACKAGES = ("offconv.core", "offconv.backends", "offconv.converters", "offconv.cli")


# --------------------------------------------------------------------------- #
# argv
# --------------------------------------------------------------------------- #

def test_parse_args_reads_files_preset_target_and_start():
    from offconv.gui.app import parse_args

    args = parse_args(["a.pptx", "b.docx", "--preset", "lecture-pdf", "--to", "pdf", "--start"])
    assert [p.name for p in args.files] == ["a.pptx", "b.docx"]
    assert args.preset == "lecture-pdf"
    assert args.target == "pdf"
    assert args.start is True
    assert args.single_instance is True


def test_parse_args_defaults_are_empty():
    from offconv.gui.app import parse_args

    args = parse_args([])
    assert args.files == [] and args.preset is None and args.target is None
    assert args.start is False and args.lang is None


def test_parse_args_accepts_the_language_and_the_single_instance_switch():
    from offconv.gui.app import parse_args

    args = parse_args(["--lang", "en", "--no-single-instance"])
    assert args.lang == "en"
    assert args.single_instance is False


def test_unknown_flags_never_kill_the_launch():
    from offconv.gui.app import parse_args

    args = parse_args(["--totally-unknown", "x.pptx"])
    assert [p.name for p in args.files] == ["x.pptx"]


def test_launch_args_payload_matches_the_single_instance_protocol():
    from offconv.gui.app import parse_args
    from offconv.gui.single_instance import decode, encode

    args = parse_args(["C:/tmp/ders.pptx", "--to", "pdf", "--start"])
    payload = args.to_payload()
    assert set(payload) == {"files", "to", "preset", "start"}
    assert decode(encode(payload)[4:]) == payload


# --------------------------------------------------------------------------- #
# Application
# --------------------------------------------------------------------------- #

def test_style_is_fusion_unless_overridden(qapp, monkeypatch):
    from PySide6.QtWidgets import QStyleFactory

    from offconv.gui.app import STYLE_ENV, pick_style

    monkeypatch.delenv(STYLE_ENV, raising=False)
    style = pick_style()
    assert style in QStyleFactory.keys()          # noqa: SIM118 - a static list, not a mapping
    assert style.lower() == "fusion"

    other = next(key for key in QStyleFactory.keys() if key.lower() != "fusion")  # noqa: SIM118
    monkeypatch.setenv(STYLE_ENV, other.lower())
    assert pick_style() == other
    monkeypatch.setenv(STYLE_ENV, "no-such-style")
    assert pick_style().lower() == "fusion"


def test_create_application_sets_the_segoe_font(qapp):
    from offconv.gui import theme
    from offconv.gui.app import create_application

    app = create_application()
    assert app.font().pointSizeF() == theme.FONT_POINT_SIZE
    assert app.font().families()[: len(theme.FONT_FAMILIES)] == list(theme.FONT_FAMILIES)


def test_create_application_reuses_the_running_instance(qapp):
    from PySide6.QtWidgets import QApplication

    from offconv import APP_NAME, __version__
    from offconv.gui.app import create_application

    app = create_application()
    assert app is QApplication.instance() is qapp
    assert app.applicationName() == APP_NAME
    assert app.applicationVersion() == __version__


def test_configure_high_dpi_is_a_noop_once_the_app_exists(qapp):
    from offconv.gui.app import configure_high_dpi

    configure_high_dpi()          # must not raise even though the QApplication is already up


def test_high_dpi_rounding_policy_is_pass_through(qapp):
    """The policy is set before construction; here we only pin the value the app asks for."""
    import inspect

    from PySide6.QtCore import Qt

    from offconv.gui import app as app_module

    source = inspect.getsource(app_module.configure_high_dpi)
    assert "PassThrough" in source
    assert Qt.HighDpiScaleFactorRoundingPolicy.PassThrough is not None


def test_apply_language_prefers_the_command_line(qapp, tmp_path):
    from types import SimpleNamespace

    from offconv import i18n
    from offconv.gui.app import apply_language

    session = SimpleNamespace(settings=SimpleNamespace(language="tr"))
    apply_language(session, "en")
    assert session.settings.language == "en"
    assert i18n.get_language() == "en"
    apply_language(session, None)
    assert i18n.get_language() == "en"
    apply_language(session, "tr")
    assert i18n.get_language() == "tr"


# --------------------------------------------------------------------------- #
# The core stays Qt-free
# --------------------------------------------------------------------------- #

def _imported_modules(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


@pytest.mark.parametrize("package", QT_FREE_PACKAGES)
def test_core_packages_never_import_pyside6(package):
    """The GUI may import the core; the core may never import Qt (Section 3)."""
    spec = importlib.util.find_spec(package)
    assert spec is not None and spec.submodule_search_locations
    root = Path(next(iter(spec.submodule_search_locations)))
    offenders = [f"{file.name}: {module}" for file in root.rglob("*.py")
                 for module in _imported_modules(file)
                 if module.split(".")[0] in FORBIDDEN]
    assert not offenders, offenders


def test_the_gui_reaches_the_core_only_through_session_and_bridge():
    """``offconv.gui.app`` builds the session; nothing in the shell touches the engine directly."""
    import inspect

    from offconv.gui import app as app_module

    source = inspect.getsource(app_module)
    assert "Session.build" in source
    assert "ConversionEngine(" not in source
