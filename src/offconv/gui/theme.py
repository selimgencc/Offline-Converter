"""Theme tokens, forced colour scheme, palettes and monochrome icon tinting (Section 6.9).

Three modes are supported: ``"system"``, ``"light"`` and ``"dark"``.

* Qt >= 6.8 exposes ``QStyleHints.setColorScheme()``; forcing light/dark is a one-liner and the
  ``windows11`` style follows it (title bar included).  ``"system"`` unsets the override and keeps
  listening to ``colorSchemeChanged`` so the tokens follow the OS live.
* The Fusion fallback (and every Qt without the API) gets explicit light/dark :class:`QPalette`
  objects instead, plus ``DwmSetWindowAttribute(hwnd, 20, 1)`` for the dark title bar.

Icons are monochrome SVGs tinted with a token colour through
``QPainter.CompositionMode_SourceIn`` and cached per (name, colour, size, device pixel ratio).
"""
from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

log = logging.getLogger("offconv.gui.theme")

MODES: tuple[str, ...] = ("system", "light", "dark")
_TOKEN_RE = re.compile(r"\{(\w+)\}")


@dataclass(frozen=True)
class Tokens:
    """The colour vocabulary every custom widget paints with."""

    bg: str
    surface: str
    surface2: str
    border: str
    text: str
    muted: str
    accent: str
    accent_text: str
    success: str
    warning: str
    danger: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


LIGHT = Tokens(
    bg="#f3f3f3", surface="#ffffff", surface2="#f7f7f7", border="#d6d6d6",
    text="#1b1b1b", muted="#5c5c5c", accent="#0f6cbd", accent_text="#ffffff",
    success="#107c41", warning="#9a6700", danger="#c42b1c",
)
DARK = Tokens(
    bg="#1f1f1f", surface="#272727", surface2="#2f2f2f", border="#3d3d3d",
    text="#f0f0f0", muted="#a5a5a5", accent="#4cc2ff", accent_text="#0b1a24",
    success="#6ccb5f", warning="#f2c94c", danger="#ff6b6b",
)

# Monochrome 24x24 icons.  They live in the module (not on disk) so that both GUI agents can use
# ``theme.icon("add")`` without a shared resource file; ``resources/icons/<name>.svg`` still wins
# when it exists, which is how a designed icon set can be dropped in later.
BUILTIN_ICONS: dict[str, str] = {
    "add": "M11 4h2v7h7v2h-7v7h-2v-7H4v-2h7z",
    "folder": "M3 5h6l2 2h10v12H3z",
    "settings": "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zm9 4-2-1 1-2-2-2-2 1-1-2h-4l-1 2-2-1-2 2 1 2-2 1v4l2 1-1 2 2 2 "
                "2-1 1 2h4l1-2 2 1 2-2-1-2 2-1z",
    "theme": "M12 3a9 9 0 1 0 0 18V3z",
    "help": "M11 18h2v-2h-2zm1-15a5 5 0 0 0-5 5h2a3 3 0 1 1 4 2.8c-1 .6-2 1.5-2 3.2h2c0-1 .6-1.6 1.6-2.2A5 5 0 0 0 "
            "12 3z",
    "start": "M8 5v14l11-7z",
    "cancel": "M6 6h12v12H6z",
    "pause": "M7 5h4v14H7zm6 0h4v14h-4z",
    "log": "M4 4h16v3H4zm0 5h16v2H4zm0 4h11v2H4zm0 4h16v2H4z",
    "remove": "M6 7h12l-1 13H7zM9 4h6v2H9z",
    "retry": "M12 5V2L7 6l5 4V7a5 5 0 1 1-5 5H5a7 7 0 1 0 7-7z",
    "open": "M5 5h6v2H7v10h10v-4h2v6H5zm8 0h6v6h-2V8.4L11.4 14 10 12.6 15.6 7H13z",
    "error": "M12 2 1 21h22zM11 9h2v6h-2zm0 8h2v2h-2z",
    "warning": "M12 2 1 21h22zM11 9h2v6h-2zm0 8h2v2h-2z",
    "done": "M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z",
    "file": "M6 2h8l4 4v16H6zm8 1.5V7h3.5z",
    "app": "M4 4h16v16H4zm3 3v10h10V7z",
}


def icons_dir() -> Path:
    """``resources/icons`` (an on-disk SVG overrides the builtin of the same name)."""
    return Path(__file__).resolve().parent.parent / "resources" / "icons"


def styles_dir() -> Path:
    """``resources/styles`` (holds ``app.qss``)."""
    return Path(__file__).resolve().parent.parent / "resources" / "styles"


def _svg_source(name: str) -> bytes | None:
    file = icons_dir() / f"{name}.svg"
    if file.is_file():
        try:
            return file.read_bytes()
        except OSError as exc:
            log.debug("icon %s unreadable: %s", file, exc)
    path = BUILTIN_ICONS.get(name)
    if path is None:
        return None
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path fill="#000000" d="{path}"/></svg>'
    ).encode()


def make_light_palette() -> QPalette:
    """Explicit light palette for the Fusion fallback."""
    return _palette(LIGHT)


def make_dark_palette() -> QPalette:
    """Explicit dark palette for the Fusion fallback."""
    return _palette(DARK)


def _palette(tokens: Tokens) -> QPalette:
    p = QPalette()
    bg, surface, text, muted = QColor(tokens.bg), QColor(tokens.surface), QColor(tokens.text), QColor(tokens.muted)
    accent = QColor(tokens.accent)
    p.setColor(QPalette.ColorRole.Window, bg)
    p.setColor(QPalette.ColorRole.WindowText, text)
    p.setColor(QPalette.ColorRole.Base, surface)
    p.setColor(QPalette.ColorRole.AlternateBase, QColor(tokens.surface2))
    p.setColor(QPalette.ColorRole.Text, text)
    p.setColor(QPalette.ColorRole.Button, QColor(tokens.surface2))
    p.setColor(QPalette.ColorRole.ButtonText, text)
    p.setColor(QPalette.ColorRole.ToolTipBase, surface)
    p.setColor(QPalette.ColorRole.ToolTipText, text)
    p.setColor(QPalette.ColorRole.PlaceholderText, muted)
    p.setColor(QPalette.ColorRole.Highlight, accent)
    p.setColor(QPalette.ColorRole.HighlightedText, QColor(tokens.accent_text))
    p.setColor(QPalette.ColorRole.Link, accent)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, muted)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, muted)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, muted)
    return p


def system_is_dark() -> bool:
    """True when the platform reports a dark colour scheme."""
    hints = QGuiApplication.styleHints()
    scheme = getattr(hints, "colorScheme", None)
    if scheme is None:
        return False
    return scheme() == Qt.ColorScheme.Dark


def dark_title_bar(widget: object) -> bool:
    """Ask DWM for the dark title bar (``DWMWA_USE_IMMERSIVE_DARK_MODE`` = 20); no-op off Windows."""
    win_id = getattr(widget, "winId", None)
    if win_id is None:
        return False
    try:
        import ctypes

        hwnd = int(win_id())
        value = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(  # type: ignore[attr-defined]
            ctypes.c_void_p(hwnd), 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception as exc:  # every non-Windows / old-Windows path lands here
        log.debug("dark title bar not applied: %s", exc)
        return False
    return True


class ThemeManager(QObject):
    """Owns the active mode, applies it to the application and hands out tinted icons."""

    changed = Signal()

    def __init__(self, app: QGuiApplication | None = None, mode: str = "system",
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app = app if app is not None else QGuiApplication.instance()
        self._mode = mode if mode in MODES else "system"
        self._dark = False
        self._icon_cache: dict[tuple[str, str, int, float], QIcon] = {}
        self._qss_template: str | None = None
        self._forced_scheme: Qt.ColorScheme = Qt.ColorScheme.Unknown
        hints = QGuiApplication.styleHints() if self._app is not None else None
        if hints is not None and hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_system_scheme_changed)

    # ----------------------------------------------------------------- state
    @property
    def mode(self) -> str:
        return self._mode

    @property
    def dark(self) -> bool:
        """True when the *effective* scheme is dark."""
        return self._dark

    def tokens(self) -> Tokens:
        return DARK if self._dark else LIGHT

    def forced_scheme(self) -> Qt.ColorScheme:
        """The scheme last pushed to ``QStyleHints`` (``Unknown`` = follow the system).

        The platform may ignore it - the offscreen plugin does - so this is what the application
        *asked* for, which is the part the theme owns.
        """
        return self._forced_scheme

    def color(self, token: str) -> QColor:
        """A token as a :class:`QColor` (unknown names fall back to the text colour)."""
        return QColor(self.tokens().as_dict().get(token, self.tokens().text))

    # ---------------------------------------------------------------- apply
    def set_mode(self, mode: str) -> None:
        """Switch mode and re-apply; unknown values fall back to ``"system"``."""
        self._mode = mode if mode in MODES else "system"
        self.apply()

    def next_mode(self) -> str:
        """The next mode of the toolbar's system -> light -> dark cycle."""
        return MODES[(MODES.index(self._mode) + 1) % len(MODES)]

    def apply(self) -> None:
        """Force the colour scheme, refresh the palette/stylesheet and emit :attr:`changed`."""
        hints = QGuiApplication.styleHints()
        wanted = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(
            self._mode, Qt.ColorScheme.Unknown)
        forced = False
        if hasattr(hints, "setColorScheme"):
            try:
                if self._mode == "system" and hasattr(hints, "unsetColorScheme"):
                    hints.unsetColorScheme()
                else:
                    hints.setColorScheme(wanted)
                self._forced_scheme = wanted
                forced = True
            except (AttributeError, TypeError) as exc:  # pragma: no cover - very old Qt
                log.debug("setColorScheme unavailable: %s", exc)
        self._dark = (self._mode == "dark") or (self._mode == "system" and system_is_dark())
        self._icon_cache.clear()
        app = self._app
        if app is not None and not forced and hasattr(app, "setPalette"):
            app.setPalette(make_dark_palette() if self._dark else make_light_palette())
        if app is not None and hasattr(app, "setStyleSheet"):
            app.setStyleSheet(self.stylesheet())
        self.changed.emit()

    def _on_system_scheme_changed(self, *_args: object) -> None:
        if self._mode != "system":
            return
        self._dark = system_is_dark()
        self._icon_cache.clear()
        app = self._app
        if app is not None and hasattr(app, "setStyleSheet"):
            app.setStyleSheet(self.stylesheet())
        self.changed.emit()

    # ------------------------------------------------------------------ qss
    def qss_template(self) -> str:
        """``resources/styles/app.qss`` (read once; an empty string when it is missing)."""
        if self._qss_template is None:
            file = styles_dir() / "app.qss"
            try:
                self._qss_template = file.read_text(encoding="utf-8")
            except OSError as exc:
                log.debug("no stylesheet at %s: %s", file, exc)
                self._qss_template = ""
        return self._qss_template

    def stylesheet(self) -> str:
        """The template with every ``{token}`` replaced by the active colour."""
        values = self.tokens().as_dict()
        return _TOKEN_RE.sub(lambda m: values.get(m.group(1), m.group(0)), self.qss_template())

    # ---------------------------------------------------------------- icons
    def icon(self, name: str, token: str = "text", size: int = 16) -> QIcon:
        """A monochrome SVG tinted with *token*, cached per theme."""
        ratio = 1.0
        app = self._app
        if app is not None and hasattr(app, "devicePixelRatio"):
            try:
                ratio = float(app.devicePixelRatio()) or 1.0
            except (TypeError, ValueError):  # pragma: no cover - defensive
                ratio = 1.0
        key = (name, token, size, ratio)
        cached = self._icon_cache.get(key)
        if cached is not None:
            return cached
        icon = QIcon(self.pixmap(name, token, size, ratio))
        self._icon_cache[key] = icon
        return icon

    def pixmap(self, name: str, token: str = "text", size: int = 16, ratio: float = 1.0) -> QPixmap:
        """Render + tint one icon (an unknown name yields a transparent pixmap)."""
        px = QPixmap(max(1, int(size * ratio)), max(1, int(size * ratio)))
        px.setDevicePixelRatio(ratio)
        px.fill(Qt.GlobalColor.transparent)
        source = _svg_source(name)
        if source is None:
            log.debug("unknown icon %r", name)
            return px
        renderer = QSvgRenderer(QByteArray(source))
        painter = QPainter(px)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            renderer.render(painter, QRectF(0, 0, px.width(), px.height()))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(px.rect(), self.color(token))
        finally:
            painter.end()
        return px

    def cache_size(self) -> int:
        """Number of cached icons (the per-theme cache is cleared on every switch)."""
        return len(self._icon_cache)


_manager: ThemeManager | None = None


def manager() -> ThemeManager:
    """The process-wide theme manager (created on demand)."""
    global _manager
    if _manager is None:
        _manager = ThemeManager()
    return _manager


def set_manager(theme: ThemeManager | None) -> None:
    """Install (or drop) the process-wide manager; tests use this to isolate."""
    global _manager
    _manager = theme


def icon(name: str, token: str = "text", size: int = 16) -> QIcon:
    """Shortcut for ``manager().icon(...)`` so widgets need no manager reference."""
    return manager().icon(name, token, size)


def tokens() -> Tokens:
    """Shortcut for ``manager().tokens()``."""
    return manager().tokens()
