"""Presets: built-in and user presets, validation against converter schemas, import/export (Section 4.8)."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv import paths
from offconv.core import formats as F
from offconv.core.formats import Category
from offconv.core.naming import OutputPolicy
from offconv.i18n import pick

if TYPE_CHECKING:
    from offconv.core.registry import ConverterRegistry

log = logging.getLogger("offconv.presets")

BUILTIN_FILE = Path(__file__).resolve().parent.parent / "resources" / "presets" / "builtin.json"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class PresetError(ValueError):
    """Malformed preset."""


@dataclass
class Preset:
    """A named target + options bundle (see the JSON shape in Section 4.8)."""

    id: str
    name: dict[str, str]
    target: str
    op: str | None = None
    icon: str = ""
    categories: list[str] = field(default_factory=list)
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    output: OutputPolicy | None = None
    combine: bool = False
    builtin: bool = False
    pinned: bool = False
    hotkey: int | None = None

    def display_name(self, lang: str | None = None) -> str:
        return pick(self.name, lang)

    def applies_to(self, category: Category | str) -> bool:
        """True when the preset targets this category (an empty list = every category)."""
        if not self.categories:
            return True
        value = category.value if isinstance(category, Category) else str(category)
        return value in self.categories

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": dict(self.name),
            "icon": self.icon,
            "categories": list(self.categories),
            "target": self.target,
            "op": self.op,
            "options": {k: dict(v) for k, v in self.options.items()},
            "output": self.output.to_dict() if self.output else None,
            "combine": self.combine,
            "builtin": self.builtin,
            "pinned": self.pinned,
            "hotkey": self.hotkey,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, builtin: bool | None = None) -> Preset:
        if not isinstance(data, dict):
            raise PresetError("preset must be an object")
        pid = str(data.get("id") or "").strip()
        if not _ID_RE.match(pid):
            raise PresetError(f"invalid preset id {pid!r}")
        name = data.get("name")
        if isinstance(name, str):
            name = {"en": name, "tr": name}
        if not isinstance(name, dict) or not name:
            raise PresetError(f"preset {pid}: missing name")
        target = str(data.get("target") or "").strip().lower()
        if not target:
            raise PresetError(f"preset {pid}: missing target")
        if not F.is_known(target):
            raise PresetError(f"preset {pid}: unknown target {target!r}")
        op = data.get("op")
        op = str(op) if op else None
        categories = data.get("categories") or []
        if not isinstance(categories, list):
            raise PresetError(f"preset {pid}: categories must be a list")
        for cat in categories:
            if cat not in {c.value for c in Category}:
                raise PresetError(f"preset {pid}: unknown category {cat!r}")
        options = data.get("options") or {}
        if not isinstance(options, dict) or any(not isinstance(v, dict) for v in options.values()):
            raise PresetError(f"preset {pid}: options must map converter ids to objects")
        output = data.get("output")
        hotkey = data.get("hotkey")
        return cls(
            id=pid,
            name={str(k): str(v) for k, v in name.items()},
            target=target,
            op=op,
            icon=str(data.get("icon") or ""),
            categories=[str(c) for c in categories],
            options={str(k): dict(v) for k, v in options.items()},
            output=OutputPolicy.from_dict(output) if isinstance(output, dict) else None,
            combine=bool(data.get("combine", False)),
            builtin=bool(data.get("builtin", False)) if builtin is None else builtin,
            pinned=bool(data.get("pinned", False)),
            hotkey=int(hotkey) if isinstance(hotkey, int) and 1 <= hotkey <= 9 else None,
        )


def load_builtin(path: Path | None = None) -> list[Preset]:
    """Parse ``resources/presets/builtin.json`` (display order preserved)."""
    path = path or BUILTIN_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data["presets"] if isinstance(data, dict) else data
    presets: list[Preset] = []
    seen: set[str] = set()
    for index, item in enumerate(items, 1):
        preset = Preset.from_dict(item, builtin=True)
        if preset.id in seen:
            raise PresetError(f"duplicate builtin preset id {preset.id!r}")
        seen.add(preset.id)
        if preset.hotkey is None and index <= 9:
            preset.hotkey = index
        presets.append(preset)
    return presets


class PresetStore:
    """Built-in presets overlaid with the user's ``presets/<id>.json`` files."""

    def __init__(self, registry: ConverterRegistry | None = None, user_dir: Path | None = None,
                 builtin_path: Path | None = None) -> None:
        self.registry = registry
        self.user_dir = user_dir if user_dir is not None else paths.presets_dir()
        self.builtin_path = builtin_path or BUILTIN_FILE
        self._presets: dict[str, Preset] = {}
        self._order: list[str] = []
        self.warnings: list[str] = []
        self.load()

    # ------------------------------------------------------------ loading
    def load(self) -> None:
        self._presets.clear()
        self._order.clear()
        self.warnings.clear()
        for preset in load_builtin(self.builtin_path):
            self._add(preset)
        if self.user_dir.is_dir():
            for file in sorted(self.user_dir.glob("*.json")):
                try:
                    preset = Preset.from_dict(json.loads(file.read_text(encoding="utf-8")), builtin=False)
                except (OSError, ValueError, PresetError) as exc:
                    self.warnings.append(f"{file.name}: {exc}")
                    log.warning("ignoring preset %s: %s", file, exc)
                    continue
                if preset.id in self._presets and self._presets[preset.id].builtin:
                    # a user file with a builtin id overrides the builtin but keeps its place
                    preset.builtin = False
                    preset.hotkey = preset.hotkey or self._presets[preset.id].hotkey
                self._add(preset)
        if self.registry is not None:
            for preset in self._presets.values():
                self.warnings.extend(self.validate(preset, self.registry))

    def _add(self, preset: Preset) -> None:
        if preset.id not in self._presets:
            self._order.append(preset.id)
        self._presets[preset.id] = preset

    # ------------------------------------------------------------ access
    def all(self) -> list[Preset]:
        return [self._presets[i] for i in self._order]

    def get(self, preset_id: str) -> Preset | None:
        return self._presets.get(preset_id)

    def __contains__(self, preset_id: object) -> bool:
        return preset_id in self._presets

    def pinned(self, pinned_ids: Iterable[str] | None = None) -> list[Preset]:
        """Presets shown as chips: the settings' list when given, else the ``pinned`` flags."""
        if pinned_ids is not None:
            return [self._presets[i] for i in pinned_ids if i in self._presets]
        return [p for p in self.all() if p.pinned]

    def for_category(self, category: Category | str) -> list[Preset]:
        return [p for p in self.all() if p.applies_to(category)]

    def by_hotkey(self, number: int) -> Preset | None:
        for preset in self.all():
            if preset.hotkey == number:
                return preset
        return None

    # ------------------------------------------------------------ writing
    def save(self, preset: Preset) -> Path:
        """Write a user preset (``presets/<id>.json``) and register it."""
        self.user_dir.mkdir(parents=True, exist_ok=True)
        preset.builtin = False
        path = self.user_dir / f"{preset.id}.json"
        path.write_text(json.dumps(preset.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self._add(preset)
        return path

    def delete(self, preset_id: str) -> bool:
        """Delete a user preset (restores the builtin of the same id when one exists)."""
        path = self.user_dir / f"{preset_id}.json"
        existed = path.is_file()
        if existed:
            path.unlink()
        builtin = next((p for p in load_builtin(self.builtin_path) if p.id == preset_id), None)
        if builtin is not None:
            self._presets[preset_id] = builtin
        else:
            self._presets.pop(preset_id, None)
            if preset_id in self._order:
                self._order.remove(preset_id)
        return existed

    def export_json(self, preset_id: str, path: Path) -> Path:
        preset = self._presets[preset_id]
        path.write_text(json.dumps(preset.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def import_json(self, path: Path) -> Preset:
        """Import a preset file as a user preset (validated; unknown option keys dropped with warnings)."""
        preset = Preset.from_dict(json.loads(path.read_text(encoding="utf-8")), builtin=False)
        if self.registry is not None:
            self.warnings.extend(self.validate(preset, self.registry))
        self.save(preset)
        return preset

    # ------------------------------------------------------------ validation
    @staticmethod
    def validate(preset: Preset, registry: ConverterRegistry) -> list[str]:
        """Drop unknown option keys per converter schema (warnings returned); unknown converters are kept."""
        warnings: list[str] = []
        for cid, values in list(preset.options.items()):
            if not registry.has(cid):
                warnings.append(f"preset {preset.id}: converter {cid!r} is not loaded; options kept as-is")
                continue
            converter = registry.get(cid)
            schema = converter.options.merge(converter.chain_options)
            cleaned, problems = schema.check(values)
            for problem in problems:
                warnings.append(f"preset {preset.id} [{cid}]: {problem}")
            preset.options[cid] = {k: v for k, v in cleaned.items() if k in values and k in schema}
        return warnings

    def options_for_route(self, preset: Preset, converter_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """The preset's options restricted to the converters of a route."""
        wanted = set(converter_ids)
        return {cid: dict(v) for cid, v in preset.options.items() if cid in wanted}
