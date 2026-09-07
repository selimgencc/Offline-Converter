"""Offline Converter - a fully offline desktop file converter for Windows.

``offconv`` is the import package; the GUI lives in :mod:`offconv.gui`, the
command line in :mod:`offconv.cli` and everything UI-agnostic in
:mod:`offconv.core`.
"""
from __future__ import annotations

__version__ = "2.0.0"
APP_NAME = "Offline Converter"
APP_USER_MODEL_ID = "SelimGencc.OfflineConverter"

__all__ = ["APP_NAME", "APP_USER_MODEL_ID", "__version__"]
