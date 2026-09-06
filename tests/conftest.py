"""Shared pytest fixtures for the offconv test-suite.

Deliberately independent of the application package: this only wires the
offline sample-file generator (``tests/fixtures/make_fixtures.py``) into
pytest so every test module can ask for real input files by name.
"""
from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Callable

import pytest

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES_SCRIPT = TESTS_DIR / "fixtures" / "make_fixtures.py"


@lru_cache(maxsize=1)
def _load_fixture_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("make_fixtures", FIXTURES_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def fixture_module() -> ModuleType:
    """The imported ``make_fixtures`` module (exposes ``generate``, the registry, ...)."""
    return _load_fixture_module()


@pytest.fixture(scope="session")
def fixture_paths(fixture_module) -> dict[str, Path]:
    """``{file name: Path}`` for every sample file that could be generated here."""
    return fixture_module.generate()


@pytest.fixture(scope="session")
def fixtures_dir(fixture_module, fixture_paths) -> Path:
    """Directory holding the generated sample files (generation is idempotent)."""
    return Path(fixture_module.DEFAULT_OUT_DIR)


@pytest.fixture
def fixture(fixture_paths) -> Callable[[str], Path]:
    """Return the Path of a sample file by name, or skip the test if it is unavailable.

    Usage::

        def test_something(fixture):
            pdf = fixture("sample.pdf")
    """
    def _get(name: str) -> Path:
        path = fixture_paths.get(name)
        if path is None or not path.is_file() or path.stat().st_size == 0:
            pytest.skip(f"fixture {name!r} could not be generated on this machine")
        return path
    return _get
