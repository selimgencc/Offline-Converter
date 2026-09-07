"""Structured data converters (DESIGN 5.7, "Structured" row).

JSON / JSON lines / YAML / TOML / XML / INI share one in-memory model (plain Python
dicts, lists and scalars).  Every source is parsed into that model and written back
in any of the other formats; the same-format operation ``reformat`` pretty-prints,
minifies or sorts a document in place.
"""
from __future__ import annotations

import configparser
import io
import json
import logging
import tomllib
from pathlib import Path
from typing import Any

from offconv.converters.data_tabular import (
    Table,
    jsonify,
    records_to_table,
    write_delimited,
)
from offconv.converters.text_markup import (
    data_spec,
    encoding_spec,
    fs,
    newline_spec,
    output_encoding_spec,
    read_text,
    write_text,
)
from offconv.core import errors
from offconv.core.converter import (
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.options import OptionsSchema, make_spec

log = logging.getLogger("offconv.converters.data_tree")

TREE_SOURCES: tuple[str, ...] = ("json", "jsonl", "yaml", "toml", "xml", "ini")
TREE_TARGETS: tuple[str, ...] = ("json", "jsonl", "yaml", "toml", "xml", "ini", "csv")

#: Section used when a flat mapping is written as INI.
DEFAULT_INI_SECTION = "main"


# --------------------------------------------------------------------------- #
# Readers
# --------------------------------------------------------------------------- #

def load_tree(path: Path, fmt: str, opts: dict[str, Any]) -> Any:
    """Parse *path* into the dict/list/scalar model."""
    if fmt == "toml":
        try:
            with fs(path).open("rb") as handle:
                return tomllib.load(handle)
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise errors.unknown_format(f"{path}: invalid TOML: {exc}") from exc
    text, _ = read_text(path, str(opts.get("encoding") or "auto"))
    if fmt == "json":
        try:
            return json.loads(text)
        except ValueError as exc:
            raise errors.unknown_format(f"{path}: invalid JSON: {exc}") from exc
    if fmt == "jsonl":
        records: list[Any] = []
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                records.append(json.loads(stripped))
            except ValueError as exc:
                raise errors.unknown_format(f"{path}: invalid JSON on line {number}: {exc}") from exc
        return records
    if fmt in ("yaml", "yml"):
        import yaml

        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise errors.unknown_format(f"{path}: invalid YAML: {exc}") from exc
    if fmt == "xml":
        import xmltodict

        try:
            return xmltodict.parse(text, attr_prefix=str(opts.get("attr_prefix") or "@"))
        except Exception as exc:  # xmltodict raises expat errors of several types
            raise errors.unknown_format(f"{path}: invalid XML: {exc}") from exc
    if fmt == "ini":
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str            # keep the original key case
        try:
            parser.read_string(text)
        except configparser.Error as exc:
            raise errors.unknown_format(f"{path}: invalid INI: {exc}") from exc
        data: dict[str, Any] = {}
        defaults = dict(parser.defaults())
        if defaults:
            data[configparser.DEFAULTSECT] = defaults
        for section in parser.sections():
            data[section] = dict(parser[section])
        return data
    raise errors.unknown_format(f"{path}: {fmt} is not a structured data format")


# --------------------------------------------------------------------------- #
# Writers
# --------------------------------------------------------------------------- #

def _json_text(data: Any, opts: dict[str, Any]) -> str:
    ensure_ascii = bool(opts.get("ensure_ascii", False))
    sort_keys = bool(opts.get("sort_keys", False))
    if opts.get("minify"):
        return json.dumps(data, ensure_ascii=ensure_ascii, sort_keys=sort_keys, separators=(",", ":"))
    indent = int(opts.get("indent", 2))
    return json.dumps(data, ensure_ascii=ensure_ascii, sort_keys=sort_keys,
                      indent=indent if indent > 0 else None) + "\n"


def _as_list(data: Any) -> list[Any]:
    """The list a JSON-lines document needs (a mapping contributes its record list)."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        records = find_records(data)
        if records is not None:
            return list(records)
        for value in data.values():
            if isinstance(value, list):
                return value
        return [data]
    return [data]


def _sanitize_toml(data: Any, dropped: list[str], prefix: str = "") -> Any:
    """TOML has no null: ``None`` becomes an empty string and the key is reported."""
    if isinstance(data, dict):
        return {str(k): _sanitize_toml(v, dropped, f"{prefix}.{k}" if prefix else str(k))
                for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [_sanitize_toml(v, dropped, prefix) for v in data]
    if data is None:
        dropped.append(prefix or "?")
        return ""
    return data


def _xml_ready(data: Any) -> Any:
    """xmltodict needs strings; booleans keep their JSON spelling."""
    if isinstance(data, dict):
        return {str(k): _xml_ready(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [_xml_ready(v) for v in data]
    if isinstance(data, bool):
        return "true" if data else "false"
    if data is None:
        return ""
    if isinstance(data, (int, float, str)):
        return str(data)
    return str(data)


def find_records(data: Any) -> list[dict[str, Any]] | None:
    """The first list of mappings inside *data* (depth first), or ``None``."""
    if isinstance(data, list):
        if data and all(isinstance(item, dict) for item in data):
            return list(data)
        return None
    if isinstance(data, dict):
        for value in data.values():
            found = find_records(value)
            if found:
                return found
    return None


def dump_tree(data: Any, path: Path, fmt: str, opts: dict[str, Any]) -> tuple[Path, list[str]]:
    """Serialise the model to *path*; returns the path and any warnings."""
    warnings: list[str] = []
    encoding = str(opts.get("output_encoding") or "utf-8")
    newline = str(opts.get("newline") or "lf")
    if fmt == "json":
        return write_text(path, _json_text(jsonify(data), opts), encoding, newline), warnings
    if fmt == "jsonl":
        items = _as_list(jsonify(data))
        body = "\n".join(json.dumps(item, ensure_ascii=bool(opts.get("ensure_ascii", False)),
                                    sort_keys=bool(opts.get("sort_keys", False))) for item in items)
        return write_text(path, body + "\n", encoding, newline), warnings
    if fmt == "yaml":
        import yaml

        text = yaml.safe_dump(jsonify(data), allow_unicode=not opts.get("ensure_ascii", False),
                              sort_keys=bool(opts.get("sort_keys", False)),
                              default_flow_style=bool(opts.get("yaml_flow", False)), width=100)
        return write_text(path, text, encoding, newline), warnings
    if fmt == "toml":
        import tomli_w

        if not isinstance(data, dict):
            raise errors.generic(detail="TOML needs a mapping at the root (a list cannot be written)")
        dropped: list[str] = []
        payload = _sanitize_toml(jsonify(data), dropped)
        if dropped:
            warnings.append("toml:null:" + ",".join(sorted(set(dropped))[:5]))
        try:
            text = tomli_w.dumps(payload)
        except (TypeError, ValueError) as exc:
            raise errors.generic(detail=f"the document cannot be written as TOML: {exc}") from exc
        return write_text(path, text, encoding, newline), warnings
    if fmt == "xml":
        import xmltodict

        root = str(opts.get("xml_root") or "root")
        item = str(opts.get("xml_item") or "item")
        payload = _xml_ready(jsonify(data))
        if not isinstance(payload, dict) or len(payload) != 1:
            payload = {root: payload}
        key, value = next(iter(payload.items()))
        if isinstance(value, list):
            # XML has exactly one root: a list becomes repeated <item> elements inside it
            payload = {key: {item: value}}
        indent = int(opts.get("indent", 2))
        text = xmltodict.unparse(payload, pretty=not opts.get("minify"), indent=" " * max(indent, 1),
                                 full_document=True)
        return write_text(path, text + "\n", encoding, newline), warnings
    if fmt == "ini":
        return write_text(path, _ini_text(data), encoding, newline), warnings
    raise errors.generic(detail=f"{fmt} is not a structured data target")


def _ini_text(data: Any) -> str:
    """INI accepts a flat mapping or a mapping of flat mappings; anything else is refused."""
    if not isinstance(data, dict):
        raise errors.generic(detail="INI needs a mapping at the root")
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    flat = {k: v for k, v in data.items() if not isinstance(v, (dict, list))}
    sections = {k: v for k, v in data.items() if isinstance(v, dict)}
    lists = [k for k, v in data.items() if isinstance(v, list)]
    if lists:
        raise errors.generic(detail="INI cannot store list values: " + ", ".join(map(str, lists[:5])))
    if flat:
        parser[DEFAULT_INI_SECTION] = {str(k): _ini_value(v) for k, v in flat.items()}
    for name, values in sections.items():
        if any(isinstance(v, (dict, list)) for v in values.values()):
            raise errors.generic(detail=f"INI cannot store the nested section {name!r}")
        parser[str(name)] = {str(k): _ini_value(v) for k, v in values.items()}
    buffer = io.StringIO()
    parser.write(buffer)
    return buffer.getvalue()


def _ini_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

def _capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = []
    for target in TREE_TARGETS:
        sources = frozenset(s for s in TREE_SOURCES if s != target)
        caps.append(Capability(sources, target, hub=target in ("json", "csv"),
                               fidelity=Fidelity.NATIVE,
                               # data_tabular owns json/jsonl -> csv (it knows about tables)
                               priority=0 if target == "csv" else 10,
                               lane="io", timeout_s=300))
    for fid in TREE_SOURCES:
        caps.append(Capability(frozenset({fid}), fid, op="reformat", fidelity=Fidelity.NATIVE,
                               lane="io", timeout_s=300))
    return tuple(caps)


class DataTreeConverter(Converter):
    """JSON / YAML / TOML / XML / INI conversions and the ``reformat`` operation."""

    id = "data_tree"
    name = "data.conv.tree"
    capabilities = _capabilities()

    options = OptionsSchema([
        make_spec("indent", "int", 2, min=0, max=8),
        make_spec("sort_keys", "bool", False),
        data_spec("minify", "bool", False),
        encoding_spec(),
        output_encoding_spec(),
        data_spec("ensure_ascii", "bool", False, group="advanced"),
        data_spec("xml_root", "str", "root", group="advanced"),
        data_spec("xml_item", "str", "item", group="advanced"),
        data_spec("attr_prefix", "str", "@", group="advanced"),
        data_spec("yaml_flow", "bool", False, group="advanced"),
        data_spec("flatten", "bool", True, group="advanced"),
        make_spec("delimiter", "str", "auto", group="advanced"),
        data_spec("output_delimiter", "str", "auto", group="advanced"),
        make_spec("header", "bool", True, group="advanced"),
        newline_spec(),
    ])

    chain_options = OptionsSchema([
        make_spec("indent", "int", 2, min=0, max=8),
        make_spec("sort_keys", "bool", False),
        encoding_spec(),
    ])

    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        fmt = _source_format(source)
        ctx.progress(0.1, "")
        data = load_tree(source, fmt, opts)
        ctx.check_cancel()
        out = Path(ctx.temp_output(ctx.planned_outputs[0]))
        if op == "reformat":
            written, warnings = dump_tree(data, out, fmt, opts)
        elif target == "csv":
            written, warnings = self._to_csv(data, out, source, opts)
        else:
            written, warnings = dump_tree(data, out, target, opts)
        ctx.progress(1.0, "")
        return ConvertResult([written], warnings=warnings,
                             info={"format": fmt, "target": target,
                                   "encoding": str(opts.get("output_encoding") or "utf-8")})

    @staticmethod
    def _to_csv(data: Any, out: Path, source: Path, opts: dict[str, Any]) -> tuple[Path, list[str]]:
        records = find_records(data)
        warnings: list[str] = []
        if records is None:
            if isinstance(data, dict) and all(not isinstance(v, (dict, list)) for v in data.values()):
                table = Table(name=source.stem, header=["key", "value"],
                              rows=[[str(k), v] for k, v in data.items()])
            else:
                warnings.append("csv:single_record")
                table = records_to_table([data], source.stem, flatten=bool(opts.get("flatten", True)))
        else:
            table = records_to_table(records, source.stem, flatten=bool(opts.get("flatten", True)))
        return write_delimited(table, out, opts, default_delimiter=","), warnings


def _source_format(path: Path) -> str:
    from offconv.core import formats as F

    fmt = F.by_extension(path)
    return fmt.id if fmt is not None else "json"


CONVERTERS: list[type[Converter]] = [DataTreeConverter]
