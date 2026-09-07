"""Options schema: the single source of truth for GUI forms, CLI flags, presets and docs (Section 4.2).

An :class:`OptionsSchema` validates and coerces values, produces defaults,
computes the diff persisted by presets, projects itself onto ``argparse`` and
onto a form model consumed by ``gui.widgets.options_form``.
"""
from __future__ import annotations

import argparse
import codecs
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger("offconv.options")

#: Separates the reason a value was rejected from the fallback that was applied instead, so a
#: caller that refuses to run (the CLI validates what the user typed) can report the reason alone
#: instead of promising a default it never uses.  Use :func:`reason_of` rather than splitting here.
FALLBACK_SEPARATOR = "; using default "


def reason_of(message: str) -> str:
    """The reason part of a :meth:`OptionsSchema.check` warning, without the fallback clause."""
    return message.split(FALLBACK_SEPARATOR, 1)[0]

OptionType = Literal["int", "float", "bool", "str", "choice", "multichoice",
                     "path", "dir", "color", "pages", "size", "encoding"]

OPTION_TYPES: tuple[str, ...] = ("int", "float", "bool", "str", "choice", "multichoice",
                                 "path", "dir", "color", "pages", "size", "encoding")

# Shared option keys (Section 4.2) - converters reuse these names whenever the meaning matches.
SHARED_KEYS: tuple[str, ...] = (
    "quality", "lossless", "dpi", "pages", "resize_mode", "width", "height", "percent", "keep_metadata",
    "grayscale", "background", "page_size", "orientation", "margin_mm", "codec", "mode", "crf",
    "bitrate_kbps", "target_size_mb", "preset", "resolution", "fps", "trim_start", "trim_end",
    "audio_codec", "audio_bitrate_kbps", "sample_rate", "channels", "normalize", "encoding", "newline",
    "delimiter", "header", "sheet", "indent", "sort_keys", "password", "level", "engine",
)

_PAGES_RE = re.compile(r"^\s*(\d+\s*(-\s*\d*)?)(\s*,\s*\d+\s*(-\s*\d*)?)*\s*,?\s*$")
_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{8}|[0-9a-fA-F]{3})$")
_TRUE = {"1", "true", "yes", "on", "evet", "y", "t"}
_FALSE = {"0", "false", "no", "off", "hayır", "hayir", "n", "f", ""}


class OptionError(ValueError):
    """Raised by :meth:`OptionsSchema.validate` in strict mode."""


@dataclass(frozen=True)
class OptionSpec:
    """One option of a converter (see Section 4.2 for the field semantics)."""

    key: str
    type: OptionType
    default: Any
    label: str                    # i18n key
    help: str = ""                # i18n key
    group: str = "basic"          # "basic" | "advanced"
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""
    choices: tuple[tuple[Any, str], ...] = ()      # (value, i18n label key)
    visible_if: dict[str, Any] | None = None
    cli: str | None = None

    def __post_init__(self) -> None:
        if self.type not in OPTION_TYPES:
            raise ValueError(f"option {self.key!r}: unknown type {self.type!r}")
        if self.type in ("choice", "multichoice") and not self.choices:
            raise ValueError(f"option {self.key!r}: choice options need choices")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.key):
            raise ValueError(f"option key {self.key!r} must be snake_case")

    @property
    def cli_flag(self) -> str:
        """Long flag without prefix: ``--quality``."""
        return self.cli or "--" + self.key.replace("_", "-")

    @property
    def choice_values(self) -> tuple[Any, ...]:
        return tuple(v for v, _ in self.choices)

    def is_visible(self, values: Mapping[str, Any]) -> bool:
        """Evaluate ``visible_if`` against current *values*."""
        if not self.visible_if:
            return True
        for key, wanted in self.visible_if.items():
            current = values.get(key)
            if isinstance(wanted, (list, tuple, set, frozenset)):
                if current not in wanted:
                    return False
            elif current != wanted:
                return False
        return True


@dataclass(frozen=True)
class FormGroup:
    """A block of the options form (``basic`` visible, ``advanced`` collapsed)."""

    key: str
    label: str                    # i18n key
    specs: tuple[OptionSpec, ...]


class OptionsSchema:
    """Ordered collection of :class:`OptionSpec`."""

    def __init__(self, specs: Iterable[OptionSpec] = ()) -> None:
        self.specs: tuple[OptionSpec, ...] = tuple(specs)
        seen: set[str] = set()
        for spec in self.specs:
            if spec.key in seen:
                raise ValueError(f"duplicate option key {spec.key!r}")
            seen.add(spec.key)
        self._by_key: dict[str, OptionSpec] = {s.key: s for s in self.specs}

    # ----------------------------------------------------------------- basics
    def __iter__(self):
        return iter(self.specs)

    def __len__(self) -> int:
        return len(self.specs)

    def __contains__(self, key: object) -> bool:
        return key in self._by_key

    def __repr__(self) -> str:
        return f"OptionsSchema({[s.key for s in self.specs]})"

    def get(self, key: str) -> OptionSpec | None:
        return self._by_key.get(key)

    def keys(self) -> tuple[str, ...]:
        return tuple(self._by_key)

    # ------------------------------------------------------------- validation
    def defaults(self) -> dict[str, Any]:
        """``{key: default}`` for every option."""
        return {s.key: _copy_value(s.default) for s in self.specs}

    def validate(self, values: Mapping[str, Any] | None, *, strict: bool = False) -> dict[str, Any]:
        """Coerce types, apply defaults, check min/max/choices.

        Unknown keys are dropped with a warning (raised as :class:`OptionError` when *strict*); invalid
        values fall back to the default (or are clamped) unless *strict*.
        """
        result, warnings = self.check(values, strict=strict)
        for warning in warnings:
            log.warning("%s", warning)
        return result

    def check(self, values: Mapping[str, Any] | None, *,
              strict: bool = False) -> tuple[dict[str, Any], list[str]]:
        """Like :meth:`validate` but returns the warnings instead of logging them."""
        values = dict(values or {})
        warnings: list[str] = []
        result: dict[str, Any] = {}
        for key in values:
            if key not in self._by_key:
                msg = f"unknown option {key!r} dropped"
                if strict:
                    raise OptionError(msg)
                warnings.append(msg)
        for spec in self.specs:
            if spec.key not in values or values[spec.key] is None:
                result[spec.key] = _copy_value(spec.default)
                continue
            try:
                result[spec.key] = coerce(spec, values[spec.key])
            except (ValueError, TypeError) as exc:
                reason = f"option {spec.key!r}: {exc}"
                if strict:
                    raise OptionError(reason) from exc
                warnings.append(f"{reason}{FALLBACK_SEPARATOR}{spec.default!r}")
                result[spec.key] = _copy_value(spec.default)
        return result, warnings

    def diff_from_defaults(self, values: Mapping[str, Any] | None) -> dict[str, Any]:
        """The subset of *values* that differs from the defaults (what presets persist)."""
        validated = self.validate(values)
        defaults = self.defaults()
        return {k: v for k, v in validated.items() if _norm(v) != _norm(defaults[k])}

    # ------------------------------------------------------------ projections
    def add_to_argparse(self, parser: argparse.ArgumentParser, prefix: str = "") -> None:
        """Add one long flag per option (``--key``, ``--no-key`` for booleans)."""
        for spec in self.specs:
            flag = spec.cli_flag
            if prefix:
                flag = "--" + prefix.rstrip("-") + "-" + flag.lstrip("-")
            dest = self.dest_name(spec.key, prefix)
            help_text = f"{spec.label}" + (f" [{spec.unit}]" if spec.unit else "")
            kwargs: dict[str, Any] = {"dest": dest, "default": argparse.SUPPRESS, "help": help_text}
            if spec.type == "bool":
                parser.add_argument(flag, action=argparse.BooleanOptionalAction, **kwargs)
            elif spec.type == "int":
                parser.add_argument(flag, type=int, metavar="N", **kwargs)
            elif spec.type == "float":
                parser.add_argument(flag, type=float, metavar="X", **kwargs)
            elif spec.type == "choice":
                parser.add_argument(flag, choices=[str(v) for v in spec.choice_values], **kwargs)
            elif spec.type == "multichoice":
                parser.add_argument(flag, metavar="A,B", **kwargs)
            elif spec.type == "size":
                parser.add_argument(flag, metavar="WxH", **kwargs)
            else:
                parser.add_argument(flag, metavar=spec.type.upper(), **kwargs)

    @staticmethod
    def dest_name(key: str, prefix: str = "") -> str:
        return f"{prefix.rstrip('-').replace('-', '_')}_{key}" if prefix else key

    def from_namespace(self, namespace: argparse.Namespace, prefix: str = "") -> dict[str, Any]:
        """Collect the values of this schema's flags that were explicitly given on the command line."""
        found: dict[str, Any] = {}
        for spec in self.specs:
            dest = self.dest_name(spec.key, prefix)
            if hasattr(namespace, dest):
                found[spec.key] = getattr(namespace, dest)
        return found

    def to_form_model(self) -> list[FormGroup]:
        """Groups in display order: ``basic`` first, then ``advanced`` (only non-empty groups)."""
        order = ["basic", "advanced"]
        groups: dict[str, list[OptionSpec]] = {}
        for spec in self.specs:
            groups.setdefault(spec.group, []).append(spec)
        for extra in groups:
            if extra not in order:
                order.append(extra)
        return [FormGroup(key, f"opt.group.{key}", tuple(groups[key])) for key in order if key in groups]

    def merge(self, other: OptionsSchema) -> OptionsSchema:
        """This schema plus every option of *other* whose key is not already present (first wins)."""
        merged = list(self.specs)
        for spec in other.specs:
            if spec.key not in self._by_key:
                merged.append(spec)
        return OptionsSchema(merged)

    def subset(self, keys: Iterable[str]) -> OptionsSchema:
        wanted = set(keys)
        return OptionsSchema(s for s in self.specs if s.key in wanted)


# --------------------------------------------------------------------------- #
# Coercion helpers
# --------------------------------------------------------------------------- #

def _copy_value(value: Any) -> Any:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return dict(value)
    return value


def _norm(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return tuple(_norm(v) for v in value)
    if isinstance(value, Path):
        return str(value)
    return value


def coerce(spec: OptionSpec, value: Any) -> Any:
    """Coerce *value* to the type of *spec*, validating ranges and choices (raises ``ValueError``)."""
    kind = spec.type
    if kind == "int":
        return _range(spec, _to_int(value))
    if kind == "float":
        return _range(spec, _to_float(value))
    if kind == "bool":
        return _to_bool(value)
    if kind == "str":
        return str(value)
    if kind == "choice":
        return _to_choice(spec, value)
    if kind == "multichoice":
        if isinstance(value, str):
            items = [v.strip() for v in value.split(",") if v.strip()]
        elif isinstance(value, (list, tuple, set, frozenset)):
            items = list(value)
        else:
            items = [value]
        return [_to_choice(spec, item) for item in items]
    if kind in ("path", "dir"):
        if isinstance(value, Path):
            return str(value)
        if not isinstance(value, str):
            raise ValueError(f"expected a path, got {type(value).__name__}")
        return value
    if kind == "color":
        return _to_color(value)
    if kind == "pages":
        return _to_pages(value)
    if kind == "size":
        return _to_size(value)
    if kind == "encoding":
        return _to_encoding(value)
    raise ValueError(f"unsupported option type {kind!r}")


def _to_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("expected an integer, got a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ValueError(f"expected an integer, got {value!r}")
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        try:
            return int(text)
        except ValueError:
            f = float(text)
            if f.is_integer():
                return int(f)
            raise ValueError(f"expected an integer, got {value!r}") from None
    raise ValueError(f"expected an integer, got {type(value).__name__}")


def _to_float(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("expected a number, got a boolean")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value.strip().replace(",", "."))
    raise ValueError(f"expected a number, got {type(value).__name__}")


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
    raise ValueError(f"expected a boolean, got {value!r}")


def _range(spec: OptionSpec, value: float | int) -> float | int:
    if spec.min is not None and value < spec.min:
        raise ValueError(f"{value!r} is below the minimum {spec.min!r}")
    if spec.max is not None and value > spec.max:
        raise ValueError(f"{value!r} is above the maximum {spec.max!r}")
    return value


def _to_choice(spec: OptionSpec, value: Any) -> Any:
    values = spec.choice_values
    if value in values and not isinstance(value, bool):
        return value
    for candidate in values:
        if isinstance(candidate, bool):
            try:
                if _to_bool(value) is candidate:
                    return candidate
            except ValueError:
                continue
        elif isinstance(candidate, (int, float)) and not isinstance(value, bool):
            try:
                if float(str(value).strip()) == float(candidate):
                    return candidate
            except ValueError:
                continue
        elif isinstance(candidate, str) and isinstance(value, str) and candidate.lower() == value.strip().lower():
            return candidate
    raise ValueError(f"{value!r} is not one of {list(values)!r}")


def _to_color(value: Any) -> str:
    if isinstance(value, (list, tuple)) and len(value) in (3, 4):
        parts = [int(v) for v in value]
        if any(p < 0 or p > 255 for p in parts):
            raise ValueError(f"colour components out of range: {value!r}")
        return "#" + "".join(f"{p:02x}" for p in parts)
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in ("transparent", "none", ""):
            return text.lower()
        m = _COLOR_RE.match(text)
        if m:
            hexpart = m.group(1).lower()
            if len(hexpart) == 3:
                hexpart = "".join(ch * 2 for ch in hexpart)
            return "#" + hexpart
        if re.fullmatch(r"[a-zA-Z]+", text):
            return text.lower()
    raise ValueError(f"invalid colour {value!r}")


def _to_pages(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, (list, tuple)):
        value = ",".join(str(v) for v in value)
    if not isinstance(value, str):
        raise ValueError(f"invalid page range {value!r}")
    text = value.strip().lower()
    if text in ("", "all", "*"):
        return ""
    if not _PAGES_RE.match(text):
        raise ValueError(f"invalid page range {value!r}")
    return re.sub(r"\s+", "", text).rstrip(",")


def _to_size(value: Any) -> tuple[int, int]:
    if isinstance(value, str):
        parts = re.split(r"[x×,\s]+", value.strip().lower())
        parts = [p for p in parts if p]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ValueError(f"invalid size {value!r}")
    if len(parts) != 2:
        raise ValueError(f"invalid size {value!r}")
    w, h = _to_int(parts[0]), _to_int(parts[1])
    if w < 0 or h < 0:
        raise ValueError(f"invalid size {value!r}")
    return (w, h)


def _to_encoding(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"invalid encoding {value!r}")
    text = value.strip().lower()
    if text in ("auto", ""):
        return "auto"
    try:
        return codecs.lookup(text).name if text not in ("utf-8-sig", "utf8-sig") else "utf-8-sig"
    except LookupError:
        raise ValueError(f"unknown encoding {value!r}") from None


def parse_pages(spec: str, page_count: int) -> list[int]:
    """Expand a validated page-range string into 0-based page indexes (``"10-"`` = to the end).

    The authoritative helper lives in ``backends/mupdf.py``; this core copy lets converters without
    PyMuPDF (Office ranges, image sequences) share the same semantics.
    """
    text = _to_pages(spec)
    if not text:
        return list(range(page_count))
    pages: list[int] = []
    for part in text.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            start = int(a)
            end = int(b) if b else page_count
        else:
            start = end = int(part)
        if start < 1:
            raise ValueError(f"page numbers start at 1: {part!r}")
        end = min(end, page_count)
        for p in range(start, end + 1):
            if p - 1 not in pages and p - 1 < page_count:
                pages.append(p - 1)
    if not pages:
        raise ValueError(f"page range {spec!r} selects no page of {page_count}")
    return pages


def make_spec(key: str, type_: OptionType, default: Any, **kw: Any) -> OptionSpec:
    """Shorthand used by converters: label/help keys default to ``opt.<key>`` / ``opt.<key>.help``."""
    kw.setdefault("label", f"opt.{key}")
    kw.setdefault("help", f"opt.{key}.help")
    return OptionSpec(key, type_, default, **kw)
