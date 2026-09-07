"""i18n catalogs: identical key sets, every literal key used in the source exists, fallbacks."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from offconv import i18n

SRC = Path(i18n.__file__).resolve().parent
CATALOGS = SRC / "resources" / "i18n"


def _catalog(lang: str) -> dict[str, str]:
    return json.loads((CATALOGS / f"{lang}.json").read_text(encoding="utf-8"))


def _literal_keys() -> set[str]:
    """Every ``t("...")`` / ``t_lang("...")`` literal in the package."""
    keys: set[str] = set()
    for file in SRC.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name not in ("t", "t_lang"):
                continue
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                keys.add(node.args[0].value)
    return keys


def test_catalogs_have_identical_key_sets():
    en, tr = _catalog("en"), _catalog("tr")
    assert set(en) == set(tr), set(en) ^ set(tr)
    assert all(isinstance(v, str) and v for v in en.values())
    assert all(isinstance(v, str) and v for v in tr.values())


def test_every_literal_key_exists_in_english():
    en = _catalog("en")
    literals = _literal_keys()
    assert literals, "no t() literals found - scan broken?"
    missing = sorted(k for k in literals if k not in en)
    assert not missing, missing


def test_placeholders_match_between_languages():
    import re

    en, tr = _catalog("en"), _catalog("tr")
    for key, text in en.items():
        assert set(re.findall(r"\{(\w+)\}", text)) == set(re.findall(r"\{(\w+)\}", tr[key])), key


def test_systematic_keys_present():
    from offconv.core import formats as F
    from offconv.core.backends import BACKEND_IDS
    from offconv.core.formats import Category
    from offconv.core.jobs import JobState
    from offconv.core.options import SHARED_KEYS

    en = _catalog("en")
    for category in Category:
        assert f"cat.{category.value}" in en
    for fid in F.FORMATS:
        assert f"fmt.{fid}" in en, fid
    for bid in BACKEND_IDS:
        for prefix in ("backend.label", "backend.missing", "backend.hint"):
            assert f"{prefix}.{bid}" in en, (prefix, bid)
    for key in SHARED_KEYS:
        assert f"opt.{key}" in en and f"opt.{key}.help" in en, key
    for state in JobState:
        assert f"job.state.{state.value}" in en
    assert "integration.store_python_notice" in en


def test_translation_and_fallbacks(monkeypatch):
    i18n.set_language("tr")
    assert i18n.t("job.state.done") == "Bitti"
    assert i18n.t("err.backend_missing", backend="ffmpeg") == "ffmpeg gerekiyor."
    assert i18n.t("no.such.key") == "no.such.key"
    assert i18n.t("err.timeout", app="Word") == i18n.t("err.timeout", app="Word", unused=1)
    assert "{seconds}" in i18n.t("err.timeout", app="Word")  # missing placeholder is left in place
    i18n.set_language("en")
    assert i18n.t("job.state.done") == "Done"
    assert i18n.get_language() == "en"
    i18n.set_language("xx")
    assert i18n.get_language() == "en"
    assert i18n.t_lang("job.state.done", "tr") == "Bitti"
    assert i18n.pick({"tr": "A", "en": "B"}, "tr") == "A" and i18n.pick({"en": "B"}, "tr") == "B"
    assert i18n.pick("plain") == "plain" and i18n.pick(None) == ""
    assert set(i18n.available_languages()) == {"tr", "en"}
    i18n.set_language("tr")


def test_missing_key_falls_back_to_english(monkeypatch):
    monkeypatch.setattr(i18n, "catalog", lambda lang: {"only.en": "English"} if lang == "en" else {})
    i18n.set_language("tr")
    assert i18n.t("only.en") == "English"


@pytest.mark.parametrize("lang", ["tr", "en"])
def test_catalog_is_sorted_and_utf8(lang):
    raw = (CATALOGS / f"{lang}.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    assert list(data) == sorted(data)
