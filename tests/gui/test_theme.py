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
