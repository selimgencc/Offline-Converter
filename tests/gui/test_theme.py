"""Theme tokens, forced colour scheme, QSS expansion and icon tinting (Section 6.9)."""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.gui


@pytest.fixture
def manager(qapp):
    """A private :class:`ThemeManager`; the process-wide one is restored afterwards."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    from offconv.gui import theme

    previous = theme._manager
    hints = QGuiApplication.styleHints()
    theme_manager = theme.ThemeManager(qapp, "system")
    theme.set_manager(theme_manager)
    try:
        yield theme_manager
    finally:
        theme.set_manager(previous)
        if hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
        else:  # pragma: no cover - Qt < 6.8
            hints.setColorScheme(Qt.ColorScheme.Unknown)
        qapp.setStyleSheet("")


def test_light_and_dark_tokens_are_complete_and_distinct():
    from offconv.gui.theme import DARK, LIGHT, Tokens

    names = set(Tokens.__dataclass_fields__)
    assert names == set(LIGHT.as_dict()) == set(DARK.as_dict())
    assert all(value.startswith("#") for value in LIGHT.as_dict().values())
    assert all(value.startswith("#") for value in DARK.as_dict().values())
    assert LIGHT.bg != DARK.bg and LIGHT.text != DARK.text


def test_switching_to_dark_forces_the_colour_scheme(manager):
    from PySide6.QtCore import Qt

    from offconv.gui.theme import DARK, LIGHT

    manager.set_mode("light")
    assert manager.mode == "light"
    assert manager.dark is False
    assert manager.tokens() is LIGHT
    assert manager.forced_scheme() == Qt.ColorScheme.Light

    manager.set_mode("dark")
    assert manager.dark is True
    assert manager.tokens() is DARK
    assert manager.forced_scheme() == Qt.ColorScheme.Dark

    manager.set_mode("system")
    assert manager.forced_scheme() == Qt.ColorScheme.Unknown


def test_switching_emits_changed_once_per_call(manager, qtbot):
    seen: list[int] = []
    manager.changed.connect(lambda: seen.append(1))
    manager.set_mode("dark")
    manager.set_mode("light")
    assert len(seen) == 2


def test_unknown_mode_falls_back_to_system(manager):
    manager.set_mode("neon")
    assert manager.mode == "system"


def test_mode_cycles_system_light_dark(manager):
    manager.set_mode("system")
    assert manager.next_mode() == "light"
    manager.set_mode("light")
    assert manager.next_mode() == "dark"
    manager.set_mode("dark")
    assert manager.next_mode() == "system"


def test_stylesheet_expands_every_token(manager):
    manager.set_mode("light")
    css = manager.stylesheet()
    assert css, "resources/styles/app.qss should ship with the package"
    assert "{bg}" not in css and "{accent}" not in css
    assert manager.tokens().surface in css
    # CSS blocks survive the {token} substitution.
    assert "QWidget#dropZone {" in css
    manager.set_mode("dark")
    assert manager.tokens().surface in manager.stylesheet()


def test_icons_are_tinted_and_cached_per_theme(manager):
    manager.set_mode("light")
    # A widget left over from another test can repaint and warm the cache, so measure the delta.
    before = manager.cache_size()
    first = manager.icon("start")
    assert manager.icon("start") is first
    assert manager.cache_size() == before + 1

    manager.set_mode("dark")           # a mode switch drops every tinted icon
    dark_icon = manager.icon("start")
    assert dark_icon is not first
    assert not dark_icon.isNull()


def test_tinting_uses_the_token_colour(manager):
    from collections import Counter

    manager.set_mode("light")
    pixmap = manager.pixmap("start", "danger", 32)
    image = pixmap.toImage()
    counts = Counter(image.pixelColor(x, y).name()
                     for x in range(image.width()) for y in range(image.height())
                     if image.pixelColor(x, y).alpha() == 255)
    assert counts, "the tinted icon must have opaque pixels"
    # Anti-aliased edges round a channel by one, so the *dominant* colour is what matters.
    assert counts.most_common(1)[0][0] == manager.color("danger").name()


def test_an_unknown_icon_never_raises(manager):
    assert manager.icon("does-not-exist").isNull() or manager.pixmap("does-not-exist").width() > 0


def test_palettes_cover_the_fusion_fallback():
    from PySide6.QtGui import QPalette

    from offconv.gui.theme import DARK, LIGHT, make_dark_palette, make_light_palette

    light = make_light_palette()
    dark = make_dark_palette()
    assert light.color(QPalette.ColorRole.Window).name() == LIGHT.bg
    assert dark.color(QPalette.ColorRole.Window).name() == DARK.bg
    assert dark.color(QPalette.ColorRole.Text).name() == DARK.text


def test_system_mode_follows_the_platform_scheme(manager, monkeypatch):
    from offconv.gui import theme

    monkeypatch.setattr(theme, "system_is_dark", lambda: True)
    manager.set_mode("system")
    assert manager.dark is True
    monkeypatch.setattr(theme, "system_is_dark", lambda: False)
    manager._on_system_scheme_changed()
    assert manager.dark is False


def test_module_level_helpers_use_the_installed_manager(manager):
    from offconv.gui import theme

    manager.set_mode("dark")
    assert theme.tokens() is theme.DARK
    assert not theme.icon("file").isNull()


# --------------------------------------------------------------------------- #
# v2.1 tokens, file-type colours, badges, icon set, re-tinting
# --------------------------------------------------------------------------- #

def test_the_refresh_tokens_match_the_spec():
    from offconv.gui.theme import DARK, LIGHT

    # UI_REFRESH section 2 (a few anchors from each group, both themes).
    assert (LIGHT.bg, LIGHT.surface, LIGHT.accent, LIGHT.accent_soft) == ("#f4f6fb", "#ffffff", "#4c6ef5", "#edf2ff")
    assert (DARK.bg, DARK.surface, DARK.accent, DARK.accent_text) == ("#12151c", "#1a1e27", "#7b93ff", "#0e1222")
    assert (LIGHT.success_soft, LIGHT.warning_soft, LIGHT.danger_soft) == ("#ebfbee", "#fff4e6", "#fff5f5")
    assert (DARK.border_strong, DARK.faint, DARK.hover) == ("#3a4254", "#717a8c", "#262c38")
    # The v2.0 names widgets use are still there.
    for name in ("bg", "surface", "surface2", "border", "text", "muted", "accent", "accent_text",
                 "success", "warning", "danger"):
        assert name in LIGHT.as_dict() and name in DARK.as_dict()
    # Every value is a valid 7-char lowercase hex colour (QColor.name() compares equal).
    for tokens in (LIGHT, DARK):
        for value in tokens.as_dict().values():
            assert len(value) == 7 and value == value.lower()


def test_muted_text_keeps_4_5_to_1_contrast_on_surfaces():
    from PySide6.QtGui import QColor

    from offconv.gui.theme import DARK, LIGHT

    def luminance(hex_value: str) -> float:
        def channel(c: float) -> float:
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        color = QColor(hex_value)
        r, g, b = (channel(v / 255) for v in (color.red(), color.green(), color.blue()))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(a: str, b: str) -> float:
        high, low = sorted((luminance(a), luminance(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    for tokens in (LIGHT, DARK):
        for surface in (tokens.bg, tokens.surface, tokens.surface2):
            assert contrast(tokens.muted, surface) >= 4.5
            assert contrast(tokens.text, surface) >= 7


def test_every_category_has_its_own_colour(qapp):
    from offconv.core.formats import Category
    from offconv.gui import theme

    colours = {category: theme.category_color(category).name() for category in Category}
    assert set(colours) == set(Category)
    assert len(set(colours.values())) == len(Category), "two categories share a colour"
    assert colours[Category.PDF] == "#e03131"
    assert colours[Category.DOCUMENT] == "#1c7ed6"


def test_category_color_accepts_ids_values_and_extensions(qapp):
    from offconv.core.formats import Category
    from offconv.gui import theme

    assert theme.category_color("docx") == theme.category_color(Category.DOCUMENT)
    assert theme.category_color("presentation") == theme.category_color(Category.PRESENTATION)
    assert theme.category_color(".MP4") == theme.category_color(Category.VIDEO)
    assert theme.category_color("PDF") == theme.category_color(Category.PDF)
    assert theme.category_color("folder").name() == theme.NEUTRAL_COLOR
    assert theme.category_color("no-such-thing").name() == theme.NEUTRAL_COLOR
    assert theme.category_color(None).name() == theme.NEUTRAL_COLOR


def test_soft_colours_blend_onto_the_active_surface(manager):
    from offconv.core.formats import Category
    from offconv.gui import theme

    manager.set_mode("light")
    light = theme.category_soft(Category.PDF)
    manager.set_mode("dark")
    dark = theme.category_soft(Category.PDF)
    assert light != dark
    assert light.alpha() == 255
    assert theme.mix("#000000", "#ffffff", 0.5).name() == "#808080"
    assert abs(theme.with_alpha("#ff0000", 0.12).alphaF() - 0.12) < 0.01


def test_badge_text_is_the_short_upper_case_extension():
    from offconv.gui import theme

    assert theme.badge_text("pdf") == "PDF"
    assert theme.badge_text("docx") == "DOCX"
    assert theme.badge_text("jpg") == "JPG"
    assert len(theme.badge_text("markdown-very-long")) <= 4
    assert theme.badge_text("docx", 3) == "DOC"


def test_file_badges_are_cached_and_sized(qapp):
    from offconv.core.formats import Category
    from offconv.gui import theme

    first = theme.file_badge("pdf", 24, 1.0)
    assert theme.file_badge("pdf", 24, 1.0) is first
    assert (first.width(), first.height()) == (24, 24)
    retina = theme.file_badge("pdf", 24, 2.0)
    assert retina is not first and retina.width() == 48 and retina.devicePixelRatio() == 2.0
    before = theme.badge_cache_size()
    theme.file_badge("docx", 31, 1.0)
    theme.file_badge(Category.IMAGE, 31, 1.0)
    theme.file_badge("folder", 31, 1.0)
    assert theme.badge_cache_size() == before + 3
    assert not theme.file_badge_icon("mp4", 16).isNull()


def test_a_file_badge_is_filled_with_the_category_colour(qapp):
    from collections import Counter

    from offconv.gui import theme

    image = theme.file_badge("docx", 40, 1.0).toImage()
    assert image.pixelColor(0, 0).alpha() == 0, "the corners are rounded"
    counts = Counter(image.pixelColor(x, y).name() for x in range(40) for y in range(40)
                     if image.pixelColor(x, y).alpha() == 255)
    assert counts.most_common(1)[0][0] == theme.category_color("docx").name()
    assert "#ffffff" in counts, "the extension is drawn in white"


def test_every_icon_renders_with_visible_pixels(manager):
    from offconv.gui import icon_set

    manager.set_mode("light")
    for name in (*icon_set.names(), *icon_set.ALIASES):
        image = manager.pixmap(name, "text", 24).toImage()
        opaque = sum(1 for x in range(24) for y in range(24) if image.pixelColor(x, y).alpha() > 128)
        assert opaque > 6, f"icon {name!r} renders empty"


def test_the_spec_icon_list_is_covered():
    from offconv.gui import icon_set

    wanted = ("add-file", "add-folder", "play", "stop", "pause", "settings", "sun", "moon", "auto", "help",
              "history", "log", "terminal", "trash", "retry", "open-folder", "external", "check-circle",
              "alert-triangle", "x-circle", "clock", "search", "chevron-down", "chevron-right", "more",
              "star", "pin", "info", "sparkles", "arrow-right", "upload", "file", "folder", "copy")
    missing = [name for name in wanted if icon_set.resolve(name) not in icon_set.ICONS]
    assert not missing
    # v2.0 names keep working.
    for old in ("add", "start", "cancel", "remove", "open", "error", "warning", "done", "theme", "log", "app"):
        assert icon_set.svg(old) is not None


def test_stylesheet_expands_icons_into_png_files(manager):
    import re
    from pathlib import Path

    manager.set_mode("dark")
    css = manager.stylesheet()
    assert 'url("{icon:' not in css
    urls = re.findall(r'url\("([^"]+)"\)', css)
    assert urls, "the sheet references tinted arrows/check marks"
    for url in set(urls):
        file = Path(url)
        assert file.is_file()
        assert file.with_name(file.stem + "@2x.png").is_file()
    assert 'QLabel[chip="category"][category="pdf"]' in css


def test_set_icon_re_tints_on_every_theme_change(manager, qtbot):
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QToolButton

    from offconv.gui import theme

    manager.set_mode("light")
    button = QToolButton()
    qtbot.addWidget(button)
    action = QAction(button)
    button.addAction(action)
    theme.set_icon(button, "settings", "text", 16)
    theme.set_icon(action, "history", "muted", 16)
    light_key = button.icon().cacheKey()
    light_action = action.icon().cacheKey()

    manager.set_mode("dark")
    assert button.icon().cacheKey() != light_key
    assert action.icon().cacheKey() != light_action
    image = button.icon().pixmap(16, 16).toImage()
    colours = {image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())
               if image.pixelColor(x, y).alpha() == 255}
    assert manager.color("text").name() in colours

    theme.set_icon(button, "")
    assert button.icon().isNull()


def test_set_property_repolishes(qtbot, manager):
    from PySide6.QtWidgets import QPushButton

    from offconv.gui import theme

    manager.set_mode("light")
    button = QPushButton("x")
    qtbot.addWidget(button)
    theme.set_property(button, "variant", "primary")
    assert button.property("variant") == "primary"
