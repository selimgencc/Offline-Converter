"""i18n catalogs: identical key sets, every literal key used in the source exists, fallbacks.

The loader (:func:`offconv.i18n.catalog`) merges every ``<lang>.<group>.json`` fragment under the
base ``<lang>.json``, so a converter group owns its own strings and passes them to ``t()`` like any
other key.  Every check here therefore resolves against the *merged* catalog - the base alone would
report a group's own keys as missing - and additionally pins each fragment pair on its own.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from offconv import i18n

SRC = Path(i18n.__file__).resolve().parent
CATALOGS = SRC / "resources" / "i18n"


# --------------------------------------------------------------------------- #
# Catalog loading (mirrors offconv.i18n.catalog)
# --------------------------------------------------------------------------- #

def _read(path: Path) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8"))


def _base(lang: str) -> dict[str, str]:
    """The base ``<lang>.json`` catalog only."""
    return _read(CATALOGS / f"{lang}.json")


def _fragment_groups() -> list[str]:
    """Every ``<group>`` that has a ``<lang>.<group>.json`` fragment, in loader order."""
    groups = {path.name.split(".", 2)[1] for lang in i18n.LANGUAGES
              for path in CATALOGS.glob(f"{lang}.*.json")}
    return sorted(groups)


def _fragment(lang: str, group: str) -> dict[str, str]:
    path = CATALOGS / f"{lang}.{group}.json"
    return _read(path) if path.is_file() else {}


def _catalog(lang: str) -> dict[str, str]:
    """Base + fragments, merged exactly the way :func:`offconv.i18n.catalog` merges them."""
    merged: dict[str, str] = {}
    for path in sorted(CATALOGS.glob(f"{lang}.*.json")):
        merged.update(_read(path))
    merged.update(_base(lang))          # the base catalog always wins
    return merged


FRAGMENT_GROUPS = _fragment_groups()
# ``conftest.pytest_collection_modifyitems`` skips every item whose keywords contain "office", and a
# parameter id becomes a keyword - hence the "-fragment" suffix on the ids below.
FRAGMENT_IDS = [f"{group}-fragment" for group in FRAGMENT_GROUPS]
CATALOG_FILES = sorted(p.name for lang in i18n.LANGUAGES for p in CATALOGS.glob(f"{lang}*.json"))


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


# --------------------------------------------------------------------------- #
# Key sets
# --------------------------------------------------------------------------- #

def test_the_test_helper_merges_like_the_loader():
    """The helper above must stay a faithful copy of the loader it stands in for."""
    for lang in i18n.LANGUAGES:
        assert _catalog(lang) == i18n.catalog(lang)


def test_catalogs_have_identical_key_sets():
    en, tr = _catalog("en"), _catalog("tr")
    assert set(en) == set(tr), set(en) ^ set(tr)
    assert all(isinstance(v, str) and v for v in en.values())
    assert all(isinstance(v, str) and v for v in tr.values())


def test_base_catalogs_have_identical_key_sets():
    en, tr = _base("en"), _base("tr")
    assert set(en) == set(tr), set(en) ^ set(tr)


@pytest.mark.parametrize("group", FRAGMENT_GROUPS, ids=FRAGMENT_IDS)
def test_fragment_pairs_have_identical_key_sets(group: str):
    """A converter group ships both languages of its fragment with the same keys."""
    en, tr = _fragment("en", group), _fragment("tr", group)
    assert en and tr, f"{group}: both en.{group}.json and tr.{group}.json must exist"
    assert set(en) == set(tr), set(en) ^ set(tr)
    assert all(isinstance(v, str) and v for v in {**en, **tr}.values())


@pytest.mark.parametrize("group", FRAGMENT_GROUPS, ids=FRAGMENT_IDS)
def test_a_fragment_never_shadows_a_base_key(group: str):
    """The base catalog wins on a clash, so a shadowed fragment key would be dead weight."""
    for lang in i18n.LANGUAGES:
        clashing = sorted(set(_fragment(lang, group)) & set(_base(lang)))
        assert not clashing, (lang, group, clashing)


def test_every_literal_key_exists_in_english():
    """Literals are resolved against the merged catalog: fragment keys are ordinary keys."""
    en = _catalog("en")
    literals = _literal_keys()
    assert literals, "no t() literals found - scan broken?"
    missing = sorted(k for k in literals if k not in en)
    assert not missing, missing


def test_placeholders_match_between_languages():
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


def test_every_error_code_has_a_message():
    """Every ``errors.CODES`` entry is named ``err.<code>`` in both base catalogs."""
    from offconv.core import errors

    en, tr = _base("en"), _base("tr")
    missing = sorted(code for code in errors.CODES if f"err.{code}" not in en or f"err.{code}" not in tr)
    assert not missing, missing


# --------------------------------------------------------------------------- #
# Runtime behaviour
# --------------------------------------------------------------------------- #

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


def test_a_fragment_key_is_translated_like_any_other(monkeypatch):
    """What the literal-key scan has to accept: a group's own key resolves through ``t()``."""
    key = next(iter(_fragment("en", FRAGMENT_GROUPS[0])))
    i18n.set_language("tr")
    assert i18n.t(key) == _fragment("tr", FRAGMENT_GROUPS[0])[key]
    i18n.set_language("en")
    assert i18n.t(key) == _fragment("en", FRAGMENT_GROUPS[0])[key]
    i18n.set_language("tr")


def test_missing_key_falls_back_to_english(monkeypatch):
    monkeypatch.setattr(i18n, "catalog", lambda lang: {"only.en": "English"} if lang == "en" else {})
    i18n.set_language("tr")
    assert i18n.t("only.en") == "English"


@pytest.mark.parametrize("lang", ["tr", "en"])
def test_catalog_is_sorted_and_utf8(lang: str):
    """The base catalogs are kept sorted; the fragments only have to be valid UTF-8 JSON."""
    data = json.loads((CATALOGS / f"{lang}.json").read_text(encoding="utf-8"))
    assert list(data) == sorted(data)


@pytest.mark.parametrize("name", CATALOG_FILES)
def test_every_catalog_file_is_a_flat_utf8_string_map(name: str):
    data = json.loads((CATALOGS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict) and data
    assert all(isinstance(k, str) and isinstance(v, str) and v for k, v in data.items())
