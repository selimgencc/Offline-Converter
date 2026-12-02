"""QApplication bootstrap: HiDPI policy, style, theme, language, single instance, argv (Section 6.9).

``main(argv)`` is the entry point of ``offconv gui``, of ``python -m offconv`` and of the
``offconv-gui`` console script.  The order matters:

1. the HiDPI rounding policy must be set *before* the ``QApplication`` exists;
2. the AppUserModelID must be set before the first window, so taskbar grouping works;
3. the single-instance check happens before the (expensive) ``Session.build``, so a second launch
   forwards its argv and exits without loading converters.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QStyleFactory

from offconv import APP_NAME, __version__, i18n
from offconv import log as applog
from offconv.core.session import Session
from offconv.gui import integration, theme
from offconv.gui.bridge import EngineBridge
from offconv.gui.single_instance import SingleInstance

log = logging.getLogger("offconv.gui.app")

#: Fusion + the token-driven stylesheet is the look (UI_REFRESH section 4).  ``OFFCONV_STYLE=windows11``
#: (or any other ``QStyleFactory`` key) selects a native style instead, for debugging.
PREFERRED_STYLES: tuple[str, ...] = ("Fusion",)
STYLE_ENV = "OFFCONV_STYLE"


@dataclass
class LaunchArgs:
    """The parsed command line of a GUI launch."""

    files: list[Path] = field(default_factory=list)
    preset: str | None = None
    target: str | None = None
    start: bool = False
    lang: str | None = None
    single_instance: bool = True

    def to_payload(self) -> dict[str, Any]:
        """The JSON message a secondary instance forwards to the running one."""
        return {"files": [str(f) for f in self.files], "to": self.target,
                "preset": self.preset, "start": self.start}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="offconv-gui", description=f"{APP_NAME} {__version__}",
                                     add_help=False)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--preset", metavar="ID")
    parser.add_argument("--to", dest="target", metavar="FORMAT")
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--lang", choices=i18n.LANGUAGES)
    parser.add_argument("--no-single-instance", dest="single_instance", action="store_false")
    parser.add_argument("-h", "--help", action="help")
    return parser


def parse_args(argv: list[str] | None = None) -> LaunchArgs:
    """Parse a GUI command line; unknown flags are ignored rather than fatal."""
    values = list(argv) if argv is not None else sys.argv[1:]
    namespace, unknown = build_parser().parse_known_args(values)
    if unknown:
        log.debug("ignoring unknown arguments: %s", unknown)
    return LaunchArgs(files=[Path(f) for f in namespace.files], preset=namespace.preset,
                      target=namespace.target, start=bool(namespace.start), lang=namespace.lang,
                      single_instance=bool(namespace.single_instance))


def configure_high_dpi() -> None:
    """``PassThrough`` rounding - must run before the ``QApplication`` is constructed."""
    if QApplication.instance() is not None:
        return
    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    except (AttributeError, RuntimeError) as exc:  # pragma: no cover - very old Qt
        log.debug("HiDPI rounding policy not applied: %s", exc)


def pick_style() -> str:
    """``Fusion`` (the stylesheet is written for it), unless ``OFFCONV_STYLE`` names another style."""
    # QStyleFactory.keys() is a static method returning a list, not a mapping (SIM118 misfires).
    available = {key.lower(): key for key in QStyleFactory.keys()}  # noqa: SIM118
    override = os.environ.get(STYLE_ENV, "").strip().lower()
    if override and override in available:
        return available[override]
    for name in PREFERRED_STYLES:
        if name.lower() in available:
            return available[name.lower()]
    return next(iter(QStyleFactory.keys()), "Fusion")


def create_application(argv: list[str] | None = None) -> QApplication:
    """Return the (possibly already existing) ``QApplication`` with style and metadata applied."""
    configure_high_dpi()
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv) if argv is not None else sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("SelimGencc")
    app.setDesktopFileName("OfflineConverter")
    style = pick_style()
    if style:
        app.setStyle(style)
    app.setFont(theme.app_font())
    return app


def build_session(bridge: EngineBridge, *, settings_path: Path | None = None) -> Session:
    """Build the core session with the bridge as the engine sink."""
    return Session.build(bridge.sink, settings_path=settings_path)


def build_window(session: Session, bridge: EngineBridge, theme_manager: theme.ThemeManager,
                 instance: SingleInstance | None = None) -> Any:
    """Create the main window (imported here so ``app`` stays importable without the widgets)."""
    from offconv.gui.main_window import MainWindow

    window = MainWindow(session, bridge, theme_manager, instance)
    if instance is not None:
        instance.messageReceived.connect(window.on_instance_message)
    return window


def apply_language(session: Session, lang: str | None) -> None:
    """``--lang`` wins for this run and is remembered like a settings change."""
    if lang and lang in i18n.LANGUAGES:
        session.settings.language = lang
    i18n.set_language(session.settings.language)


def main(argv: list[str] | None = None) -> int:
    """Start the GUI and return the process exit code."""
    args = parse_args(argv)
    app = create_application()
    integration.set_app_user_model_id()
    applog.install_excepthook()

    instance: SingleInstance | None = None
    if args.single_instance:
        instance = SingleInstance()
        if not instance.listen():
            if instance.send(args.to_payload()):
                log.info("forwarded %d file(s) to the running instance", len(args.files))
                return 0
            log.warning("no running instance answered; continuing without single instance")
            instance = None

    bridge = EngineBridge()
    session = build_session(bridge)
    apply_language(session, args.lang)
    theme_manager = theme.ThemeManager(app, session.settings.theme)
    theme.set_manager(theme_manager)
    theme_manager.apply()

    window = build_window(session, bridge, theme_manager, instance)
    bridge.attach_log()
    bridge.start()
    window.show()
    theme.dark_title_bar(window)
    window.apply_launch(args.files, target=args.target, preset=args.preset, start=args.start)
    if not session.settings.first_run_done:
        # Posted into the main loop instead of run here: a modal dialog before ``app.exec()``
        # would own the only event loop, and the window behind it would never paint.  The window
        # keeps the chosen language and installs the chosen shortcuts (Section 6.10).
        session.settings.first_run_done = True
        QTimer.singleShot(0, window.run_first_run)
    try:
        return int(app.exec())
    finally:
        bridge.stop()
        if instance is not None:
            instance.close()
        session.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
