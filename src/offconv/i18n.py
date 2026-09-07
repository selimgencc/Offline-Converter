"""Tiny translation layer: ``t(key, **kw)`` over flat JSON catalogs.

Catalogs live in ``resources/i18n/<lang>.json`` (flat keys, ``{name}``
placeholders).  Turkish is the default; a missing key falls back to English
and finally to the key itself so that a forgotten translation never crashes
the application.
"""
from __future__ import annotations

import json
import logging
import threading
from functools import lru_cache
from pathlib import Path
from string import Formatter
from typing import Any

log = logging.getLogger("offconv.i18n")

DEFAULT_LANGUAGE = "tr"
FALLBACK_LANGUAGE = "en"
LANGUAGES: tuple[str, ...] = ("tr", "en")

_lock = threading.Lock()
_language = DEFAULT_LANGUAGE
_catalog_dir: Path = Path(__file__).resolve().parent / "resources" / "i18n"


class _SafeFormatter(Formatter):
    """``str.format`` that leaves unknown placeholders untouched."""

    def get_value(self, key: Any, args: Any, kwargs: Any) -> Any:
        if isinstance(key, str):
            return kwargs.get(key, "{" + key + "}")
        return super().get_value(key, args, kwargs)


_formatter = _SafeFormatter()


def catalog_dir() -> Path:
    """Folder holding the ``<lang>.json`` catalogs."""
    return _catalog_dir


def _read_catalog_file(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.exception("cannot load i18n catalog %s", path)
        return {}
    if not isinstance(data, dict):
        log.error("i18n catalog %s is not a JSON object", path)
        return {}
    return {str(k): str(v) for k, v in data.items()}


@lru_cache(maxsize=8)
def catalog(lang: str) -> dict[str, str]:
    """Load (and cache) the catalog for *lang*; an unknown language yields an empty dict.

    The base catalog is ``<lang>.json``.  Converter groups ship their own strings as fragments
    named ``<lang>.<group>.json`` in the same folder; they are merged in sorted order and the
    base catalog always wins, so a fragment can never silently override a core string.
    """
    merged: dict[str, str] = {}
    for path in sorted(_catalog_dir.glob(f"{lang}.*.json")):
        merged.update(_read_catalog_file(path))
    base = _catalog_dir / f"{lang}.json"
    if base.is_file():
        merged.update(_read_catalog_file(base))
    return merged


def available_languages() -> tuple[str, ...]:
    """Languages with a catalog on disk."""
    return tuple(lang for lang in LANGUAGES if (_catalog_dir / f"{lang}.json").is_file())


def set_language(lang: str) -> None:
    """Switch the active language (``"tr"`` or ``"en"``); unknown values fall back to English."""
    global _language
    lang = (lang or "").lower()[:2]
    with _lock:
        _language = lang if lang in LANGUAGES else FALLBACK_LANGUAGE


def get_language() -> str:
    """The active language code."""
    return _language


def has_key(key: str, lang: str | None = None) -> bool:
    """True when *key* exists in the catalog of *lang* (default: active language)."""
    return key in catalog(lang or _language)


def t(key: str, **kw: Any) -> str:
    """Translate *key* in the active language and expand ``{placeholders}`` from *kw*."""
    text = catalog(_language).get(key)
    if text is None and _language != FALLBACK_LANGUAGE:
        text = catalog(FALLBACK_LANGUAGE).get(key)
    if text is None:
        text = key
    if kw:
        try:
            return _formatter.vformat(text, (), kw)
        except (ValueError, IndexError):
            return text
    return text


def t_lang(key: str, lang: str, **kw: Any) -> str:
    """Translate *key* in an explicit language (used for preset names and CLI output)."""
    text = catalog(lang).get(key)
    if text is None:
        text = catalog(FALLBACK_LANGUAGE).get(key, key)
    if kw:
        try:
            return _formatter.vformat(text, (), kw)
        except (ValueError, IndexError):
            return text
    return text


def pick(names: dict[str, str] | str | None, lang: str | None = None) -> str:
    """Choose a localized string from a ``{"tr": ..., "en": ...}`` mapping (presets)."""
    if names is None:
        return ""
    if isinstance(names, str):
        return names
    lang = lang or _language
    return names.get(lang) or names.get(FALLBACK_LANGUAGE) or next(iter(names.values()), "")
