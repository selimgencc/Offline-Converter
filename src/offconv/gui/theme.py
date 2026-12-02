"""Theme tokens, colour scheme, palettes, stylesheet, icons and file badges (DESIGN 6.9, UI_REFRESH 2-4).

Three modes are supported: ``"system"``, ``"light"`` and ``"dark"``.

* The application runs on **Fusion** with a full token-driven stylesheet
  (``resources/styles/app.qss``) and an explicit light/dark :class:`QPalette`, so every standard
  control looks the same on every Windows build.  Qt >= 6.8's ``QStyleHints.setColorScheme()`` is
  still pushed so the platform (title bar, native dialogs) agrees, and ``"system"`` keeps listening
  to ``colorSchemeChanged`` so the tokens follow the OS live.
* Icons are the line set of :mod:`offconv.gui.icon_set`, rendered from SVG and tinted with a token
  colour through ``QPainter.CompositionMode_SourceIn``; cached per (name, colour, size, device pixel
  ratio).  Use :func:`set_icon` instead of ``setIcon(theme.icon(...))`` and the icon re-tints itself
  on every theme change.
* File badges (:func:`file_badge`) are rounded squares in the file type's colour
  (:data:`CATEGORY_COLORS`) with the short extension in white; they are the same in both themes.
"""
from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QObject, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer

from offconv.core import formats
from offconv.core.formats import Category
from offconv.gui import icon_set

log = logging.getLogger("offconv.gui.theme")

MODES: tuple[str, ...] = ("system", "light", "dark")
_TOKEN_RE = re.compile(r"\{(\w+)\}")
# ``{icon:chevron-down:muted}`` or ``{icon:check:accent_text:12}`` -> path of a tinted PNG.
_ICON_RE = re.compile(r"\{icon:([\w-]+):(\w+|#[0-9a-fA-F]{6})(?::(\d+))?\}")

#: The app-wide font: Segoe UI Variable (Windows 11), falling back to Segoe UI.
FONT_FAMILIES: tuple[str, ...] = ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI")
FONT_POINT_SIZE = 10.0

#: Dynamic property :func:`set_icon` stores ``"name|token|size"`` in.
ICON_PROPERTY = "themeIcon"


@dataclass(frozen=True)
class Tokens:
    """The colour vocabulary every widget and the stylesheet paint with (UI_REFRESH section 2)."""

    bg: str
    surface: str
    surface2: str
    hover: str
    border: str
    border_strong: str
    text: str
    muted: str
    faint: str
    accent: str
    accent_hover: str
    accent_soft: str
    accent_text: str
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    danger: str
    danger_soft: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


LIGHT = Tokens(
    bg="#f4f6fb", surface="#ffffff", surface2="#f8f9fc", hover="#f1f3f9",
    border="#e3e7ef", border_strong="#cdd3df",
    text="#18202e", muted="#5b6577", faint="#8a93a5",
    accent="#4c6ef5", accent_hover="#3b5bdb", accent_soft="#edf2ff", accent_text="#ffffff",
    success="#2f9e44", success_soft="#ebfbee",
    warning="#e67700", warning_soft="#fff4e6",
    danger="#e03131", danger_soft="#fff5f5",
)
DARK = Tokens(
    bg="#12151c", surface="#1a1e27", surface2="#20252f", hover="#262c38",
    border="#2b3140", border_strong="#3a4254",
    text="#e8ebf2", muted="#a0a9ba", faint="#717a8c",
    accent="#7b93ff", accent_hover="#91a7ff", accent_soft="#232b47", accent_text="#0e1222",
    success="#51cf66", success_soft="#1c2e22",
    warning="#ffa94d", warning_soft="#33291b",
    danger="#ff6b6b", danger_soft="#341e22",
)

# --------------------------------------------------------------------------- #
# File-type colours
# --------------------------------------------------------------------------- #

#: One colour per :class:`Category`, identical in both themes.
CATEGORY_COLORS: dict[Category, str] = {
    Category.PDF: "#e03131",
    Category.DOCUMENT: "#1c7ed6",
    Category.PRESENTATION: "#f76707",
    Category.SPREADSHEET: "#2f9e44",
    Category.EBOOK: "#5c7cfa",
    Category.IMAGE: "#d6336c",
    Category.AUDIO: "#7048e8",
    Category.VIDEO: "#ae3ec9",
    Category.SUBTITLE: "#1098ad",
    Category.DATA: "#f59f00",
    Category.ARCHIVE: "#9c6644",
    Category.FONT: "#0ca678",
}
#: Folders (archive extraction output) and anything unknown.
NEUTRAL_COLOR = "#868e96"

#: The glyph drawn on a *category* badge (format badges show the extension instead).
CATEGORY_GLYPHS: dict[Category, str] = {
    Category.PDF: "file-text",
    Category.DOCUMENT: "file-text",
    Category.PRESENTATION: "presentation",
    Category.SPREADSHEET: "sheet",
    Category.EBOOK: "book",
    Category.IMAGE: "image",
    Category.AUDIO: "music",
    Category.VIDEO: "video",
    Category.SUBTITLE: "captions",
    Category.DATA: "braces",
    Category.ARCHIVE: "archive",
    Category.FONT: "type",
}

SOFT_ALPHA = 0.12


def category_of(value: Category | str | None) -> Category | None:
    """The :class:`Category` of a category, a category value, a format id or an extension."""
    if isinstance(value, Category):
        return value
    if not value:
        return None
    text = str(value).strip().lower()
    if text == formats.FOLDER:
        return None
    if formats.is_known(text):
        return formats.category_of(text)
    try:
        return Category(text)
    except ValueError:
        pass
    normalized = formats.normalize_id(text)
    return formats.category_of(normalized) if normalized else None


def category_color(value: Category | str | None) -> QColor:
    """The file-type colour of a category or format id (neutral grey for folders/unknown)."""
    category = category_of(value)
    return QColor(CATEGORY_COLORS.get(category, NEUTRAL_COLOR) if category else NEUTRAL_COLOR)


def mix(base: QColor | str, over: QColor | str, amount: float) -> QColor:
    """*over* laid on *base* at *amount* opacity, as an opaque colour."""
    a, b = QColor(base), QColor(over)
    t = max(0.0, min(1.0, amount))
    return QColor(round(a.red() + (b.red() - a.red()) * t),
                  round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t))


def with_alpha(color: QColor | str, alpha: float) -> QColor:
    """*color* with an alpha of *alpha* (0..1)."""
    result = QColor(color)
    result.setAlphaF(max(0.0, min(1.0, alpha)))
    return result


def soft(color: QColor | str, amount: float = SOFT_ALPHA, on: str = "surface") -> QColor:
    """*color* at *amount* on the active theme's *on* token: the "soft" chip/pill background."""
    return mix(manager().color(on), color, amount)


def category_soft(value: Category | str | None) -> QColor:
    """The soft (12 % on surface) variant of :func:`category_color` for the active theme."""
    return soft(category_color(value))


#: Below this size (px) a badge shows at most 3 characters ("DOC", "PPT"): 4 would be unreadable.
SMALL_BADGE = 20


def badge_text(format_id: str, limit: int = 4) -> str:
    """The upper-cased short extension shown on a badge (``"DOCX"``, ``"MP4"``, at most *limit* chars)."""
    text = (format_id or "").strip().lower()
    if formats.is_known(text):
        ext = formats.output_extension(text).lstrip(".")
        text = ext.split(".")[-1] if ext else text
    return text.lstrip(".").upper()[:limit]


_badge_cache: dict[tuple[str, int, float], QPixmap] = {}


def _device_ratio() -> float:
    app = QGuiApplication.instance()
    if app is None:
        return 1.0
    try:
        return float(app.devicePixelRatio()) or 1.0
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return 1.0


def file_badge(value: Category | str, size: int = 24, ratio: float | None = None) -> QPixmap:
    """A rounded square in the file type's colour (cached per value, size and pixel ratio).

    A format id shows its short extension in white semibold, auto-fitted; a :class:`Category`
    shows its glyph; ``"folder"`` shows a folder.
    """
    ratio = ratio or _device_ratio()
    size = max(8, int(size))
    is_category = isinstance(value, Category)
    key_value = f"cat:{value.value}" if is_category else str(value).lower()
    key = (key_value, size, ratio)
    cached = _badge_cache.get(key)
    if cached is not None:
        return cached
    px = QPixmap(max(1, round(size * ratio)), max(1, round(size * ratio)))
    px.setDevicePixelRatio(ratio)
    px.fill(Qt.GlobalColor.transparent)
    painter = QPainter(px)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(0, 0, size, size)
        path = QPainterPath()
        path.addRoundedRect(rect, size / 5, size / 5)
        painter.fillPath(path, category_color(value))
        glyph = None
        if is_category:
            glyph = CATEGORY_GLYPHS.get(value, "file")
        elif key_value == formats.FOLDER:
            glyph = "folder"
        if glyph is not None:
            source = icon_set.svg(glyph, "#ffffff", 2.4)
            if source is not None:
                inset = size * 0.2
                QSvgRenderer(QByteArray(source)).render(painter, rect.adjusted(inset, inset, -inset, -inset))
        else:
            _draw_badge_text(painter, rect, badge_text(key_value, 3 if size < SMALL_BADGE else 4))
    finally:
        painter.end()
    _badge_cache[key] = px
    return px


def _draw_badge_text(painter: QPainter, rect: QRectF, text: str) -> None:
    if not text:
        return
    font = app_font()
    font.setWeight(QFont.Weight.DemiBold)
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 96)
    size = rect.height()
    pixel = size * (0.42 if len(text) <= 3 else 0.36)
    room = size * 0.86
    while pixel > 4:
        font.setPixelSize(max(1, round(pixel)))
        if QFontMetricsF(font).horizontalAdvance(text) <= room:
            break
        pixel -= 0.5
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)


def file_badge_icon(value: Category | str, size: int = 16) -> QIcon:
    """:func:`file_badge` as a :class:`QIcon` (for item views, combo boxes and buttons)."""
    return QIcon(file_badge(value, size))


def badge_cache_size() -> int:
    return len(_badge_cache)


# --------------------------------------------------------------------------- #
# Fonts, paths, palettes
# --------------------------------------------------------------------------- #

def app_font(point_size: float = FONT_POINT_SIZE) -> QFont:
    """Segoe UI Variable (fallback Segoe UI) at *point_size*."""
    font = QFont()
    font.setFamilies(list(FONT_FAMILIES))
    font.setPointSizeF(point_size)
    return font


def icons_dir() -> Path:
    """``resources/icons`` (an on-disk SVG overrides the bundled icon of the same name)."""
    return Path(__file__).resolve().parent.parent / "resources" / "icons"


def styles_dir() -> Path:
    """``resources/styles`` (holds ``app.qss``)."""
    return Path(__file__).resolve().parent.parent / "resources" / "styles"


def qss_assets_dir() -> Path:
    """Where the tinted PNGs the stylesheet references (arrows, check marks) are written."""
    return Path(tempfile.gettempdir()) / "offconv-qss"


def _svg_source(name: str) -> bytes | None:
    canonical = icon_set.resolve(name)
    for candidate in dict.fromkeys((name, canonical)):
        file = icons_dir() / f"{candidate}.svg"
        if file.is_file():
            try:
                return file.read_bytes()
            except OSError as exc:
                log.debug("icon %s unreadable: %s", file, exc)
    return icon_set.svg(canonical)


#: Kept for code that imported the v2.0 name: the bundled icon markup by name.
BUILTIN_ICONS = icon_set.ICONS


def make_light_palette() -> QPalette:
    """Explicit light palette (Fusion paints whatever the stylesheet does not cover with it)."""
    return _palette(LIGHT)


def make_dark_palette() -> QPalette:
    """Explicit dark palette."""
    return _palette(DARK)


def _palette(tokens: Tokens) -> QPalette:
    p = QPalette()
    bg, surface, text = QColor(tokens.bg), QColor(tokens.surface), QColor(tokens.text)
    accent = QColor(tokens.accent)
    roles = QPalette.ColorRole
    p.setColor(roles.Window, bg)
    p.setColor(roles.WindowText, text)
    p.setColor(roles.Base, surface)
    p.setColor(roles.AlternateBase, QColor(tokens.surface2))
    p.setColor(roles.Text, text)
    p.setColor(roles.Button, surface)
    p.setColor(roles.ButtonText, text)
    p.setColor(roles.BrightText, QColor(tokens.accent_text))
    p.setColor(roles.ToolTipBase, surface)
    p.setColor(roles.ToolTipText, text)
    p.setColor(roles.PlaceholderText, QColor(tokens.faint))
    p.setColor(roles.Highlight, accent)
    p.setColor(roles.HighlightedText, QColor(tokens.accent_text))
    p.setColor(roles.Link, accent)
    p.setColor(roles.LinkVisited, QColor(tokens.accent_hover))
    p.setColor(roles.Light, surface)
    p.setColor(roles.Midlight, QColor(tokens.border))
    p.setColor(roles.Mid, QColor(tokens.border_strong))
    p.setColor(roles.Dark, QColor(tokens.faint))
    p.setColor(roles.Shadow, QColor(tokens.border_strong))
    if hasattr(roles, "Accent"):
        p.setColor(roles.Accent, accent)
    disabled = QPalette.ColorGroup.Disabled
    for role in (roles.Text, roles.WindowText, roles.ButtonText):
        p.setColor(disabled, role, QColor(tokens.faint))
    p.setColor(disabled, roles.Base, QColor(tokens.surface2))
    p.setColor(disabled, roles.Button, QColor(tokens.surface2))
    return p


def system_is_dark() -> bool:
    """True when the platform reports a dark colour scheme."""
    hints = QGuiApplication.styleHints()
    scheme = getattr(hints, "colorScheme", None)
    if scheme is None:
        return False
    return scheme() == Qt.ColorScheme.Dark


def dark_title_bar(widget: object, dark: bool = True) -> bool:
    """Ask DWM for the dark (or light) title bar (``DWMWA_USE_IMMERSIVE_DARK_MODE`` = 20)."""
    win_id = getattr(widget, "winId", None)
    if win_id is None:
        return False
    try:
        import ctypes

        hwnd = int(win_id())
        value = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(  # type: ignore[attr-defined]
            ctypes.c_void_p(hwnd), 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception as exc:  # every non-Windows / old-Windows path lands here
        log.debug("dark title bar not applied: %s", exc)
        return False
    return True


# --------------------------------------------------------------------------- #
# The manager
# --------------------------------------------------------------------------- #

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
        """A token (or a literal ``#rrggbb``) as a :class:`QColor`; unknown names give the text colour."""
        if token.startswith("#"):
            return QColor(token)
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
        """Force the colour scheme, refresh palette/stylesheet/icons and emit :attr:`changed`."""
        hints = QGuiApplication.styleHints()
        wanted = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(
            self._mode, Qt.ColorScheme.Unknown)
        if hasattr(hints, "setColorScheme"):
            try:
                if self._mode == "system" and hasattr(hints, "unsetColorScheme"):
                    hints.unsetColorScheme()
                else:
                    hints.setColorScheme(wanted)
                self._forced_scheme = wanted
            except (AttributeError, TypeError) as exc:  # pragma: no cover - very old Qt
                log.debug("setColorScheme unavailable: %s", exc)
        self._dark = (self._mode == "dark") or (self._mode == "system" and system_is_dark())
        self._restyle()

    def _on_system_scheme_changed(self, *_args: object) -> None:
        if self._mode != "system":
            return
        self._dark = system_is_dark()
        self._restyle()

    def _restyle(self) -> None:
        self._icon_cache.clear()
        app = self._app
        if app is not None and hasattr(app, "setPalette"):
            app.setPalette(make_dark_palette() if self._dark else make_light_palette())
        if app is not None and hasattr(app, "setStyleSheet"):
            app.setStyleSheet(self.stylesheet())
        self.refresh_icons()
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
        """The template with ``{token}`` and ``{icon:name:token[:size]}`` expanded, plus category rules."""
        values = self.tokens().as_dict()
        css = _ICON_RE.sub(lambda m: self.qss_icon(m.group(1), m.group(2), int(m.group(3) or 12)),
                           self.qss_template())
        css = _TOKEN_RE.sub(lambda m: values.get(m.group(1), m.group(0)), css)
        return css + self.category_rules()

    def category_rules(self) -> str:
        """Generated rules for ``QLabel[chip="category"][category="<value>"]``."""
        rules = ["\n/* generated: file-type chips */"]
        for category, color in CATEGORY_COLORS.items():
            rules.append(
                f'QLabel[chip="category"][category="{category.value}"] {{ color: {color};'
                f' background: {mix(self.color("surface"), color, SOFT_ALPHA).name()}; }}')
        return "\n".join(rules) + "\n"

    def qss_icon(self, name: str, token: str, size: int = 12) -> str:
        """Write *name* tinted with *token* as ``.png`` + ``@2x.png`` and return its QSS path."""
        color = self.color(token).name()
        folder = qss_assets_dir()
        digest = hashlib.sha1(f"{name}|{color}|{size}".encode()).hexdigest()[:10]
        target = folder / f"{icon_set.resolve(name)}-{digest}.png"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for suffix, ratio in (("", 1.0), ("@2x", 2.0)):
                file = target.with_name(f"{target.stem}{suffix}.png")
                if not file.is_file():
                    self.pixmap(name, token, size, ratio).toImage().save(str(file), "PNG")
        except OSError as exc:  # pragma: no cover - read-only temp
            log.debug("qss icon %s not written: %s", target, exc)
        return target.as_posix()

    # ---------------------------------------------------------------- icons
    def icon(self, name: str, token: str = "text", size: int = 16) -> QIcon:
        """A monochrome SVG tinted with *token*, cached per theme."""
        ratio = _device_ratio() if self._app is not None else 1.0
        key = (name, token, size, ratio)
        cached = self._icon_cache.get(key)
        if cached is not None:
            return cached
        icon = QIcon(self.pixmap(name, token, size, ratio))
        self._icon_cache[key] = icon
        return icon

    def pixmap(self, name: str, token: str = "text", size: int = 16, ratio: float = 1.0) -> QPixmap:
        """Render + tint one icon (an unknown name yields a transparent pixmap)."""
        px = QPixmap(max(1, round(size * ratio)), max(1, round(size * ratio)))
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
            renderer.render(painter, QRectF(0, 0, size, size))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(QRectF(0, 0, size, size), self.color(token))
        finally:
            painter.end()
        return px

    def cache_size(self) -> int:
        """Number of cached icons (the per-theme cache is cleared on every switch)."""
        return len(self._icon_cache)

    def refresh_icons(self) -> int:
        """Re-tint every widget/action icon installed with :func:`set_icon`; returns the count."""
        try:
            from PySide6.QtGui import QAction
            from PySide6.QtWidgets import QApplication
        except ImportError:  # pragma: no cover - QtWidgets is always there in this app
            return 0
        if not isinstance(self._app, QApplication):
            return 0
        seen: set[int] = set()
        count = 0
        for widget in QApplication.allWidgets():
            candidates: list[QObject] = [widget, *widget.actions(),
                                         *widget.findChildren(QAction, "", Qt.FindChildOption.FindDirectChildrenOnly)]
            for obj in candidates:
                if id(obj) in seen or not obj.property(ICON_PROPERTY):
                    continue
                seen.add(id(obj))
                if _apply_icon(obj, self):
                    count += 1
        return count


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


def color(token: str) -> QColor:
    """Shortcut for ``manager().color(...)``."""
    return manager().color(token)


def set_icon(target: Any, name: str, token: str = "text", size: int = 16) -> None:
    """Give *target* (QAction, button, or QLabel) a themed icon that re-tints on every theme change.

    An empty *name* removes the icon.
    """
    if not name:
        target.setProperty(ICON_PROPERTY, None)
        if hasattr(target, "setIcon"):
            target.setIcon(QIcon())
        return
    target.setProperty(ICON_PROPERTY, f"{name}|{token}|{int(size)}")
    _apply_icon(target, manager())


def _apply_icon(target: Any, theme_manager: ThemeManager) -> bool:
    spec = target.property(ICON_PROPERTY)
    if not spec:
        return False
    name, token, size = [*str(spec).split("|"), "text", "16"][:3]
    try:
        size_px = int(size)
    except ValueError:
        size_px = 16
    if hasattr(target, "setIcon"):
        target.setIcon(theme_manager.icon(name, token, size_px))
        return True
    if hasattr(target, "setPixmap"):
        target.setPixmap(theme_manager.pixmap(name, token, size_px, _device_ratio()))
        return True
    return False


def restyle(widget: Any) -> None:
    """Re-polish *widget* after changing a dynamic property its stylesheet selects on."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_property(widget: Any, name: str, value: Any) -> None:
    """``setProperty`` + :func:`restyle` (QSS property selectors are only evaluated on polish)."""
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    restyle(widget)
