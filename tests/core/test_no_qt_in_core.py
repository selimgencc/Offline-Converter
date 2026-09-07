"""The core, backends, converters and CLI packages never import PySide6 / shiboken6."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

import offconv

PACKAGES = ["offconv.core", "offconv.backends", "offconv.converters", "offconv.cli"]
FORBIDDEN = ("PySide6", "shiboken6", "PyQt6", "PyQt5")


def _package_dir(name: str) -> Path | None:
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(next(iter(spec.submodule_search_locations)))


def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name in ("import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant):
                yield str(node.args[0].value)


@pytest.mark.parametrize("package", PACKAGES)
def test_no_qt_imports(package):
    root = _package_dir(package)
    if root is None:
        pytest.skip(f"{package} is not present yet")
    offenders = []
    for file in root.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
        for module in _imports(tree):
            if module.split(".")[0] in FORBIDDEN:
                offenders.append(f"{file.relative_to(root)}: {module}")
    assert not offenders, offenders


def test_top_level_modules_are_qt_free():
    root = Path(offconv.__file__).resolve().parent
    for name in ("__init__.py", "paths.py", "i18n.py", "log.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        assert not [m for m in _imports(tree) if m.split(".")[0] in FORBIDDEN], name
