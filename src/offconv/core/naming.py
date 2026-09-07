"""Output naming: policies, template expansion, collision handling, temp sibling paths (Section 4.7)."""
from __future__ import annotations

import datetime as _dt
import re
import string
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any

from offconv.core import formats as F
from offconv.core.converter import Arity

TEMP_MARKER = ".offconv-tmp-"
MAX_NAME_LENGTH = 200
TEMPLATE_FIELDS: tuple[str, ...] = ("stem", "ext", "src_ext", "target", "parent", "date", "time", "n", "index",
                                    "page", "preset", "first_stem", "count")

_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
_RENAME_RE = re.compile(r"^(?P<base>.*) \((?P<n>\d+)\)$")


class OutputMode(str, Enum):
    SAME_DIR = "same_dir"
    FIXED_DIR = "fixed_dir"
    SUBDIR = "subdir"


class Collision(str, Enum):
    RENAME = "rename"
    OVERWRITE = "overwrite"
    SKIP = "skip"


@dataclass(frozen=True)
class OutputPolicy:
    """Where outputs go and how they are named."""

    mode: OutputMode = OutputMode.SAME_DIR
    base_dir: Path | None = None
    subdir_name: str = "converted"
    template: str = "{stem}"
    multi_template: str = "{stem}_{target}/{stem}_{index:03d}"
    combine_template: str = "{first_stem}_merged"
    collision: Collision = Collision.RENAME
    mirror_tree: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "base_dir": str(self.base_dir) if self.base_dir else None,
            "subdir_name": self.subdir_name,
            "template": self.template,
            "multi_template": self.multi_template,
            "combine_template": self.combine_template,
            "collision": self.collision.value,
            "mirror_tree": self.mirror_tree,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> OutputPolicy:
        if not data:
            return cls()
        defaults = cls()
        mode = _enum(OutputMode, data.get("mode"), defaults.mode)
        collision = _enum(Collision, data.get("collision"), defaults.collision)
        base = data.get("base_dir")
        return cls(
            mode=mode,
            base_dir=Path(base) if base else None,
            subdir_name=str(data.get("subdir_name") or defaults.subdir_name),
            template=str(data.get("template") or defaults.template),
            multi_template=str(data.get("multi_template") or defaults.multi_template),
            combine_template=str(data.get("combine_template") or defaults.combine_template),
            collision=collision,
            mirror_tree=bool(data.get("mirror_tree", defaults.mirror_tree)),
        )

    def with_overrides(self, **kw: Any) -> OutputPolicy:
        return replace(self, **kw)


def _enum(kind: type[Enum], value: Any, default: Enum) -> Any:
    if isinstance(value, kind):
        return value
    try:
        return kind(str(value))
    except (ValueError, TypeError):
        return default


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #

class _Safe(dict):
    """Leaves unknown ``{fields}`` in place (they are expanded later, e.g. ``{index}`` at run time)."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class _SafeFormatter(string.Formatter):
    def get_value(self, key: Any, args: Any, kwargs: Any) -> Any:
        if isinstance(key, str) and key not in kwargs:
            return _Deferred(key)
        return super().get_value(key, args, kwargs)

    def format_field(self, value: Any, format_spec: str) -> str:
        if isinstance(value, _Deferred):
            return "{" + value.key + (":" + format_spec if format_spec else "") + "}"
        try:
            return super().format_field(value, format_spec)
        except (ValueError, TypeError):
            return str(value)


class _Deferred:
    def __init__(self, key: str) -> None:
        self.key = key


_formatter = _SafeFormatter()


def expand_template(template: str, fields: Mapping[str, Any]) -> str:
    """Expand ``{field}`` / ``{index:03d}`` placeholders; unknown fields are left verbatim."""
    try:
        return _formatter.vformat(template, (), dict(fields))
    except (ValueError, KeyError, IndexError):
        return template


def has_placeholders(text: str) -> bool:
    return bool(re.search(r"\{[a-z_]+(:[^}]*)?\}", text))


def sanitize_component(name: str) -> str:
    """Make one path component safe on Windows: illegal characters -> ``_``, trimmed, reserved names suffixed."""
    cleaned = _ILLEGAL_RE.sub("_", name).strip().rstrip(". ")
    if not cleaned:
        cleaned = "output"
    if cleaned.split(".")[0].lower() in _RESERVED:
        cleaned = cleaned + "_"
    if len(cleaned) > MAX_NAME_LENGTH:
        cleaned = cleaned[:MAX_NAME_LENGTH].rstrip(". ")
    return cleaned


def sanitize_relative(name: str) -> Path:
    """Sanitize a template result that may contain ``/`` sub-folders (``{stem}_{target}/{stem}_{index:03d}``)."""
    parts = [sanitize_component(p) for p in re.split(r"[\\/]+", name) if p not in ("", ".", "..")]
    if not parts:
        parts = ["output"]
    return Path(*parts)


def template_fields(inputs: list[Path], target: str, *, source_format: str | None = None, preset: str | None = None,
                    n: int | None = None, when: _dt.datetime | None = None) -> dict[str, Any]:
    """The fields available to output templates for *inputs*."""
    when = when or _dt.datetime.now().astimezone()   # local clock: {date}/{time} land in file names
    first = inputs[0] if inputs else Path("output")
    ext = F.output_extension(target) if F.is_known(target) else ("." + target if target else "")
    src_ext = first.suffix.lstrip(".") if first.suffix else (source_format or "")
    fields: dict[str, Any] = {
        "stem": F.strip_known_suffix(first.name) if first.name else "output",
        "ext": ext.lstrip("."),
        "src_ext": src_ext,
        "target": target,
        "parent": first.parent.name,
        "date": when.strftime("%Y-%m-%d"),
        "time": when.strftime("%H%M%S"),
        "preset": preset or "",
        "first_stem": F.strip_known_suffix(first.name) if first.name else "output",
        "count": len(inputs),
    }
    if n is not None:
        fields["n"] = n
    return fields


# --------------------------------------------------------------------------- #
# Destination directory and collisions
# --------------------------------------------------------------------------- #

def destination_dir(source: Path, policy: OutputPolicy, root: Path | None = None) -> Path:
    """Folder where the output of *source* lands under *policy* (``root`` = dropped folder for mirror_tree)."""
    rel: Path | None = None
    if policy.mirror_tree and root is not None:
        try:
            rel = source.parent.resolve().relative_to(root.resolve())
        except (ValueError, OSError):
            rel = None
    if policy.mode is OutputMode.FIXED_DIR and policy.base_dir is not None:
        base = Path(policy.base_dir)
        return base / rel if rel is not None and str(rel) != "." else base
    if policy.mode is OutputMode.SUBDIR:
        base = (root if root is not None else source.parent) / policy.subdir_name
        return base / rel if rel is not None and str(rel) != "." else base
    return source.parent


def rename_candidate(path: Path, n: int) -> Path:
    """``name.ext`` -> ``name (n).ext`` (multi-part extensions kept: ``a.tar.gz`` -> ``a (1).tar.gz``)."""
    name = path.name
    stem = F.strip_known_suffix(name) if "." in name else name
    suffix = name[len(stem):]
    return path.with_name(f"{stem} ({n}){suffix}")


def unique_path(candidate: Path, reserved: Iterable[Path] = (), *, exists: Callable[[Path], bool] | None = None,
                protected: Iterable[Path] = ()) -> Path:
    """Append `` (1)``, `` (2)`` ... until the path is free on disk and not reserved by the batch."""
    exists = exists or (lambda p: p.exists())
    taken = {_key(p) for p in reserved} | {_key(p) for p in protected}
    path = candidate
    n = 0
    while exists(path) or _key(path) in taken:
        n += 1
        path = rename_candidate(candidate, n)
        if n > 9999:
            raise RuntimeError(f"cannot find a free name for {candidate}")
    return path


def _key(path: Path) -> str:
    return str(path).lower()


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class OutputPlan:
    """Final locations decided before any work starts."""

    outputs: tuple[Path, ...]            # ONE_TO_ONE / MANY_TO_ONE: exactly one; ONE_TO_MANY: the folder
    arity: Arity = Arity.ONE_TO_ONE
    directory: Path | None = None        # ONE_TO_MANY: output folder (== outputs[0])
    file_template: str = ""              # ONE_TO_MANY: file name template (without extension)
    extension: str = ""                  # target extension with dot
    skipped: bool = False                # collision policy SKIP hit
    reason: str = ""                     # i18n key when skipped
    fields: dict[str, Any] = field(default_factory=dict)

    @property
    def primary(self) -> Path:
        return self.outputs[0]

    def multi_name(self, index: int, **extra: Any) -> str:
        """File name (with extension) of the *index*-th output of a ONE_TO_MANY job."""
        fields = dict(self.fields)
        fields.update(extra)
        fields.setdefault("index", index)
        fields.setdefault("page", index)
        name = expand_template(self.file_template, fields)
        return sanitize_component(name) + self.extension


@dataclass
class PlanContext:
    """Everything :meth:`Converter.output_plan` needs to place outputs."""

    inputs: list[Path]
    source_format: str
    target: str
    op: str | None
    arity: Arity
    policy: OutputPolicy
    preset_id: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    roots: list[Path | None] = field(default_factory=list)
    reserved: set[Path] = field(default_factory=set)
    job_index: int = 0
    exists: Callable[[Path], bool] | None = None

    def default_plan(self) -> OutputPlan:
        return plan_outputs(self)


def plan_outputs(ctx: PlanContext) -> OutputPlan:
    """Compute the final output path(s) with the collision policy applied against disk and *reserved*."""
    inputs = ctx.inputs
    policy = ctx.policy
    if not inputs:
        raise ValueError("cannot plan outputs without inputs")
    first = inputs[0]
    root = ctx.roots[0] if ctx.roots else None
    dest = destination_dir(first, policy, root)
    fields = template_fields(inputs, ctx.target, source_format=ctx.source_format, preset=ctx.preset_id,
                             n=ctx.job_index)
    ext = F.output_extension(ctx.target) if F.is_known(ctx.target) else ""
    exists = ctx.exists or (lambda p: p.exists())
    protected = list(inputs)

    if ctx.arity is Arity.ONE_TO_MANY:
        folder_tpl, _, file_tpl = policy.multi_template.replace("\\", "/").rpartition("/")
        if not folder_tpl:
            folder_tpl, file_tpl = "{stem}_{target}", file_tpl or "{stem}_{index:03d}"
        folder_name = sanitize_relative(expand_template(folder_tpl, fields))
        candidate = dest / folder_name
        final, skipped = _apply_collision(candidate, policy, ctx.reserved, exists, protected)
        return OutputPlan((final,), Arity.ONE_TO_MANY, directory=final, file_template=file_tpl or "{stem}_{index:03d}",
                          extension=ext, skipped=skipped, reason="job.output_exists" if skipped else "",
                          fields=fields)

    template = policy.combine_template if ctx.arity is Arity.MANY_TO_ONE else policy.template
    rel = sanitize_relative(expand_template(template, fields))
    candidate = dest / rel
    if ext and candidate.suffix.lower() != ext.lower():
        candidate = candidate.with_name(candidate.name + ext)
    final, skipped = _apply_collision(candidate, policy, ctx.reserved, exists, protected)
    return OutputPlan((final,), ctx.arity, extension=ext, skipped=skipped,
                      reason="job.output_exists" if skipped else "", fields=fields)


def _apply_collision(candidate: Path, policy: OutputPolicy, reserved: set[Path], exists: Callable[[Path], bool],
                     protected: list[Path]) -> tuple[Path, bool]:
    if _key(candidate) in {_key(p) for p in protected} or _key(candidate) in {_key(p) for p in reserved}:
        # never overwrite an input or another planned output: always rename
        return unique_path(candidate, reserved, exists=exists, protected=protected), False
    if policy.collision is Collision.OVERWRITE:
        return candidate, False
    if policy.collision is Collision.SKIP:
        if exists(candidate):
            return candidate, True
        return candidate, False
    return unique_path(candidate, reserved, exists=exists, protected=protected), False


# --------------------------------------------------------------------------- #
# Temp siblings
# --------------------------------------------------------------------------- #

def temp_sibling(final: Path, job_id: str) -> Path:
    """``<dest_dir>/<stem>.offconv-tmp-<jobid>.<ext>`` next to *final* (same volume; correct last suffix)."""
    name = final.name
    stem = F.strip_known_suffix(name) if "." in name else name
    suffix = name[len(stem):]
    last = final.suffix if suffix else ""
    return final.with_name(f"{stem}{TEMP_MARKER}{job_id}{last}")


def temp_dir_sibling(final_dir: Path, job_id: str) -> Path:
    """``<dest_dir>/<name>.offconv-tmp-<jobid>/`` for ONE_TO_MANY outputs."""
    return final_dir.with_name(f"{final_dir.name}{TEMP_MARKER}{job_id}")


def is_temp_path(path: Path, job_id: str | None = None) -> bool:
    marker = TEMP_MARKER + (job_id or "")
    return marker in path.name


def find_temp_paths(directory: Path, job_id: str | None = None) -> list[Path]:
    """Every ``*.offconv-tmp-*`` entry (file or folder) of *directory* (optionally for one job)."""
    from offconv import paths

    folder = Path(paths.fs_path(directory))
    if not folder.is_dir():
        return []
    marker = TEMP_MARKER + (job_id or "")
    try:
        return [p for p in folder.iterdir() if marker in p.name]
    except OSError:
        return []
