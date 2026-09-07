"""PySide6 front end.

Everything under :mod:`offconv.gui` may import PySide6; the rest of the package
(``core``, ``backends``, ``converters``, ``cli``) may not, and a test enforces
that.  The GUI talks to the engine only through :class:`offconv.core.session.Session`
and :class:`offconv.gui.bridge.EngineBridge`.
"""
from __future__ import annotations

__all__: list[str] = []
