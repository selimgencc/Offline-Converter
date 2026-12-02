"""GUI test hooks."""
from __future__ import annotations

import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item):
    """Delete the widgets pytest-qt closed for this test now, not in some later test.

    pytest-qt closes every ``qtbot.addWidget`` widget and calls ``deleteLater``, but outside an
    event loop ``processEvents`` never runs deferred deletes: whole windows then pile up and get
    torn down in the middle of whichever later test first spins a loop (``waitSignal``, a nested
    ``processEvents``), which has crashed the suite.  Flushing them here keeps every test's
    widgets inside that test.
    """
    result = yield
    try:
        from PySide6.QtCore import QCoreApplication, QEvent
    except ImportError:                                     # pragma: no cover - Qt is a test dependency
        return result
    if QCoreApplication.instance() is not None:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    return result
