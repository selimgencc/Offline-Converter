"""Tabular data converters (DESIGN 5.7, "Tabular" row).

One model - :class:`Table` (a sheet name, a header and rows) - is read from CSV/TSV/
delimited text, Excel workbooks, JSON arrays, JSON lines and SQLite databases, and
written back as CSV/TSV, XLSX, JSON (records or columns), JSON lines, YAML, XML,
a Markdown table, an HTML table or a SQLite database.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from offconv.converters.text_markup import (
    CSS_THEMES,
    data_spec,
    encoding_spec,
    fs,
    html_document,
    newline_spec,
    output_encoding_spec,
    read_text,
    write_text,
)
from offconv.core import errors
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.naming import OutputPlan, PlanContext
from offconv.core.options import OptionsSchema, make_spec

log = logging.getLogger("offconv.converters.data_tabular")

TEXT_SOURCES: tuple[str, ...] = ("csv", "tsv", "txt", "json", "jsonl")
BOOK_SOURCES: tuple[str, ...] = ("xlsx", "xlsm", "xls", "sqlite")
ALL_SOURCES: tuple[str, ...] = TEXT_SOURCES + BOOK_SOURCES

MAX_SHEET_NAME = 31
_INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")
_GROUPED_RE = re.compile(r"^[+-]?\d{1,3}(\.\d{3})+,\d+$")
_DECIMAL_COMMA_RE = re.compile(r"^[+-]?\d+,\d+$")
_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M")
_SAFE_NAME_RE = re.compile(r"[^\w.-]+")

#: Friendly delimiter names accepted by the ``delimiter`` option.
DELIMITER_NAMES: dict[str, str] = {
    "comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|", "space": " ", "colon": ":",
    "virgul": ",", "virgül": ",", "noktalivirgul": ";", "noktalıvirgül": ";", "sekme": "\t",
}

QUOTING_CHOICES: tuple[tuple[Any, str], ...] = (
    ("minimal", "data.opt.quoting.minimal"),
    ("all", "data.opt.quoting.all"),
    ("nonnumeric", "data.opt.quoting.nonnumeric"),
    ("none", "data.opt.quoting.none"),
)
_QUOTING = {"minimal": csv.QUOTE_MINIMAL, "all": csv.QUOTE_ALL, "nonnumeric": csv.QUOTE_NONNUMERIC,
            "none": csv.QUOTE_NONE}

JSON_SHAPE_CHOICES: tuple[tuple[Any, str], ...] = (
    ("records", "data.opt.json_shape.records"),
    ("columns", "data.opt.json_shape.columns"),
)


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #

@dataclass
class Table:
    """A single sheet / table: a name, a header row and the data rows."""

    name: str = "Sheet1"
    header: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)

    def records(self) -> list[dict[str, Any]]:
        """Rows as dictionaries keyed by the header (short rows are padded with ``""``)."""
        out: list[dict[str, Any]] = []
        for row in self.rows:
            record: dict[str, Any] = {}
            for index, key in enumerate(self.header):
                record[key] = row[index] if index < len(row) else ""
            out.append(record)
        return out

    def columns(self) -> dict[str, list[Any]]:
        return {key: [row[i] if i < len(row) else "" for row in self.rows]
                for i, key in enumerate(self.header)}


def _unique_header(names: list[str]) -> list[str]:
    """Non-empty, unique column names (``""`` becomes ``col3``, duplicates get ``_2`` suffixes)."""
    seen: dict[str, int] = {}
    result: list[str] = []
    for index, raw in enumerate(names, start=1):
        name = str(raw).strip() or f"col{index}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        result.append(name)
    return result


# --------------------------------------------------------------------------- #
# Value typing
# --------------------------------------------------------------------------- #

def _convert_value(text: str, *, infer: bool, decimal_comma: bool, parse_dates: bool) -> Any:
    """Turn a CSV cell into ``int`` / ``float`` / ``date`` / ``str`` following the options."""
    if not infer:
        return text
    value = text.strip()
    if not value:
        return text
    if decimal_comma and (_GROUPED_RE.match(value) or _DECIMAL_COMMA_RE.match(value)):
        try:
            return float(value.replace(".", "").replace(",", ".")) if "." in value else \
                float(value.replace(",", "."))
        except ValueError:
            return text
    if _INT_RE.match(value):
        try:
            number = int(value)
        except ValueError:
            return text
        return number if -(2 ** 63) < number < 2 ** 63 else text
    if _FLOAT_RE.match(value):
        try:
            return float(value)
        except ValueError:
            return text
    if parse_dates:
        for fmt in _DATE_FORMATS:
            try:
                parsed = dt.datetime.strptime(value, fmt)  # noqa: DTZ007 - file data has no time zone
            except ValueError:
                continue
            return parsed.date() if len(fmt) <= 8 or "%H" not in fmt else parsed
    return text


def jsonify(value: Any) -> Any:
    """A JSON/YAML-safe copy of a cell value (dates become ISO strings)."""
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(k): jsonify(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonify(v) for v in value]
    return value


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# --------------------------------------------------------------------------- #
# Flattening
# --------------------------------------------------------------------------- #

def flatten_record(record: Any, prefix: str = "") -> dict[str, Any]:
    """``{"a": {"b": 1}}`` -> ``{"a.b": 1}``; lists become JSON strings."""
    flat: dict[str, Any] = {}
    if isinstance(record, dict):
        for key, value in record.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                flat.update(flatten_record(value, name))
            elif isinstance(value, list):
                flat[name] = json.dumps(jsonify(value), ensure_ascii=False)
            else:
                flat[name] = value
        return flat
    flat[prefix or "value"] = record
    return flat


def records_to_table(records: list[Any], name: str, *, flatten: bool = True) -> Table:
    """Build a table from a list of mappings (the header is the union of the keys, in first-seen order)."""
    header: list[str] = []
    prepared: list[dict[str, Any]] = []
    for record in records:
        row = flatten_record(record) if flatten else (
            dict(record) if isinstance(record, dict) else {"value": record})
        prepared.append(row)
        for key in row:
            if key not in header:
                header.append(key)
    rows = [[row.get(key, "") for key in header] for row in prepared]
    return Table(name=name, header=header or ["value"], rows=rows)


# --------------------------------------------------------------------------- #
# Readers
# --------------------------------------------------------------------------- #

def resolve_delimiter(spec: str, sample: str, default: str = ",") -> str:
    """The delimiter to use: an explicit option wins, otherwise ``csv.Sniffer`` then a count."""
    text = (spec or "auto").strip()
    if text and text.lower() != "auto":
        lowered = text.lower()
        if lowered in DELIMITER_NAMES:
            return DELIMITER_NAMES[lowered]
        raw = text.encode("utf-8").decode("unicode_escape") if "\\" in text else text
        return raw[0] if raw else default
    try:
        return csv.Sniffer().sniff(sample[:4096], delimiters=",;\t|:").delimiter
    except csv.Error:
        first = sample.splitlines()[0] if sample.splitlines() else ""
        counts = {candidate: first.count(candidate) for candidate in (",", ";", "\t", "|")}
        best = max(counts, key=lambda c: counts[c])
        return best if counts[best] else default


def read_delimited(path: Path, opts: dict[str, Any], *, default_delimiter: str = ",") -> Table:
    """CSV / TSV / delimited text -> one :class:`Table`."""
    text, _encoding = read_text(path, str(opts.get("encoding") or "auto"))
    delimiter = resolve_delimiter(str(opts.get("delimiter") or "auto"), text, default_delimiter)
    quoting = _QUOTING.get(str(opts.get("quoting") or "minimal"), csv.QUOTE_MINIMAL)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter,
                        quoting=csv.QUOTE_NONE if quoting is csv.QUOTE_NONE else csv.QUOTE_MINIMAL)
    raw_rows = [row for row in reader if row and any(cell.strip() for cell in row)]
    if not raw_rows:
        return Table(name=path.stem, header=["col1"], rows=[])
    infer = bool(opts.get("infer_types", True))
    decimal_comma = bool(opts.get("decimal_comma", False))
    parse_dates = bool(opts.get("parse_dates", False))
    if opts.get("header", True):
        header = _unique_header(raw_rows[0])
        body = raw_rows[1:]
    else:
        width = max(len(row) for row in raw_rows)
        header = [f"col{i + 1}" for i in range(width)]
        body = raw_rows
    rows = [[_convert_value(cell, infer=infer, decimal_comma=decimal_comma, parse_dates=parse_dates)
             for cell in row] for row in body]
    return Table(name=path.stem, header=header, rows=rows)


def read_json_table(path: Path, opts: dict[str, Any]) -> Table:
    """A JSON array of objects (or a mapping containing one) -> one :class:`Table`."""
    text, _ = read_text(path, str(opts.get("encoding") or "auto"))
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise errors.unknown_format(f"{path}: invalid JSON: {exc}") from exc
    return _table_from_data(data, path.stem, flatten=bool(opts.get("flatten", True)), origin=path)


def read_jsonl_table(path: Path, opts: dict[str, Any]) -> Table:
    text, _ = read_text(path, str(opts.get("encoding") or "auto"))
    records: list[Any] = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            records.append(json.loads(stripped))
        except ValueError as exc:
            raise errors.unknown_format(f"{path}: invalid JSON on line {number}: {exc}") from exc
    return records_to_table(records, path.stem, flatten=bool(opts.get("flatten", True)))


def _table_from_data(data: Any, name: str, *, flatten: bool, origin: Path) -> Table:
    if isinstance(data, list):
        if data and all(isinstance(item, list) for item in data):
            header = _unique_header([str(c) for c in data[0]])
            return Table(name=name, header=header, rows=[list(row) for row in data[1:]])
        return records_to_table(list(data), name, flatten=flatten)
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                return records_to_table(value, str(key) or name, flatten=flatten)
        if all(not isinstance(v, (dict, list)) for v in data.values()):
            return Table(name=name, header=["key", "value"],
                         rows=[[str(k), v] for k, v in data.items()])
        return records_to_table([data], name, flatten=flatten)
    raise errors.unknown_format(f"{origin}: the JSON document is not a table (array of objects)")


def read_workbook(path: Path, fmt: str, opts: dict[str, Any]) -> list[Table]:
    """Every sheet of an Excel workbook (``xlsx``/``xlsm`` via openpyxl, ``xls`` via xlrd)."""
    if fmt == "xls":
        return _read_xls(path, opts)
    from openpyxl import load_workbook

    workbook = load_workbook(str(fs(path)), read_only=True, data_only=True)
    try:
        tables: list[Table] = []
        for sheet in workbook.worksheets:
            rows = [list(row) for row in sheet.iter_rows(values_only=True)]
            tables.append(_table_from_grid(rows, sheet.title, opts))
        return tables or [Table(name=path.stem, header=["col1"], rows=[])]
    finally:
        workbook.close()


def _read_xls(path: Path, opts: dict[str, Any]) -> list[Table]:
    import xlrd

    book = xlrd.open_workbook(str(fs(path)))
    try:
        tables: list[Table] = []
        for sheet in book.sheets():
            grid: list[list[Any]] = []
            for index in range(sheet.nrows):
                values: list[Any] = []
                for cell in sheet.row(index):
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        values.append(dt.datetime(*xlrd.xldate_as_tuple(cell.value, book.datemode)))  # noqa: DTZ001
                    elif cell.ctype == xlrd.XL_CELL_EMPTY:
                        values.append("")
                    else:
                        values.append(cell.value)
                grid.append(values)
            tables.append(_table_from_grid(grid, sheet.name, opts))
        return tables or [Table(name=path.stem, header=["col1"], rows=[])]
    finally:
        book.release_resources()


def _table_from_grid(grid: list[list[Any]], name: str, opts: dict[str, Any]) -> Table:
    rows = [row for row in grid if any(cell is not None and str(cell).strip() != "" for cell in row)]
    if not rows:
        return Table(name=name, header=["col1"], rows=[])
    if opts.get("header", True):
        header = _unique_header([_text_of(cell) for cell in rows[0]])
        body = rows[1:]
    else:
        width = max(len(row) for row in rows)
        header = [f"col{i + 1}" for i in range(width)]
        body = rows
    clean = [["" if cell is None else cell for cell in row] for row in body]
    return Table(name=name, header=header, rows=clean)


def read_sqlite(path: Path, opts: dict[str, Any]) -> list[Table]:
    """Every user table of a SQLite database (or the one named by the ``table`` option)."""
    if not fs(path).is_file():
        raise errors.input_missing(path)
    connection = sqlite3.connect(str(fs(path)))
    try:
        cursor = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        names = [row[0] for row in cursor.fetchall()]
        wanted = str(opts.get("table") or "").strip()
        if wanted:
            names = [n for n in names if n.lower() == wanted.lower()] or names[:1]
        tables: list[Table] = []
        for name in names:
            cursor = connection.execute(f'SELECT * FROM "{name.replace(chr(34), chr(34) * 2)}"')
            header = [str(column[0]) for column in cursor.description]
            rows = [list(row) for row in cursor.fetchall()]
            tables.append(Table(name=name, header=_unique_header(header), rows=rows))
        if not tables:
            raise errors.unknown_format(f"{path}: the database has no tables")
        return tables
    except sqlite3.DatabaseError as exc:
        raise errors.unknown_format(f"{path}: not a readable SQLite database: {exc}") from exc
    finally:
        connection.close()


def read_tables(path: Path, fmt: str, opts: dict[str, Any]) -> list[Table]:
    """Every table of *path*, dispatched on the source format id."""
    if fmt in ("xlsx", "xlsm", "xls"):
        return read_workbook(path, fmt, opts)
    if fmt == "sqlite":
        return read_sqlite(path, opts)
    if fmt == "json":
        return [read_json_table(path, opts)]
    if fmt == "jsonl":
        return [read_jsonl_table(path, opts)]
    default = "\t" if fmt == "tsv" else ","
    return [read_delimited(path, opts, default_delimiter=default)]


def select_tables(tables: list[Table], sheet: str) -> list[Table]:
    """Apply the ``sheet`` option (``""`` = first, ``all`` = every sheet, else a name or 1-based index)."""
    wanted = str(sheet or "").strip()
    if not wanted:
        return tables[:1]
    if wanted.lower() == "all":
        return tables
    for table in tables:
        if table.name.lower() == wanted.lower():
            return [table]
    if wanted.isdigit():
        index = int(wanted) - 1
        if 0 <= index < len(tables):
            return [tables[index]]
    raise errors.unknown_format(f"sheet {sheet!r} not found (available: {', '.join(t.name for t in tables)})")


# --------------------------------------------------------------------------- #
# Writers
# --------------------------------------------------------------------------- #

def write_delimited(table: Table, path: Path, opts: dict[str, Any], *, default_delimiter: str = ",") -> Path:
    """Write one table; ``output_delimiter`` overrides the target's canonical separator."""
    spec = str(opts.get("output_delimiter") or "auto")
    delimiter = default_delimiter if spec.lower() == "auto" else resolve_delimiter(spec, "", default_delimiter)
    quoting = _QUOTING.get(str(opts.get("quoting") or "minimal"), csv.QUOTE_MINIMAL)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=delimiter, quoting=quoting, lineterminator="\n",
                        escapechar="\\" if quoting is csv.QUOTE_NONE else None)
    if opts.get("header", True):
        writer.writerow(table.header)
    for row in table.rows:
        writer.writerow([_text_of(cell) for cell in row])
    return write_text(path, buffer.getvalue(), str(opts.get("output_encoding") or "utf-8"),
                      str(opts.get("newline") or "lf"))


def _sheet_name(name: str, used: set[str]) -> str:
    clean = re.sub(r"[\[\]:*?/\\]", "_", str(name).strip()) or "Sheet"
    clean = clean[:MAX_SHEET_NAME]
    candidate = clean
    counter = 2
    while candidate.lower() in used:
        suffix = f"_{counter}"
        candidate = clean[: MAX_SHEET_NAME - len(suffix)] + suffix
        counter += 1
    used.add(candidate.lower())
    return candidate


def write_xlsx(tables: list[Table], path: Path, opts: dict[str, Any]) -> Path:
    """One sheet per table with a bold header, frozen header row and approximate auto-fit."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    workbook.remove(workbook.active)
    used: set[str] = set()
    for table in tables or [Table()]:
        sheet = workbook.create_sheet(_sheet_name(table.name, used))
        widths: list[int] = []
        if opts.get("header", True):
            sheet.append(table.header)
            for cell in sheet[1]:
                cell.font = Font(bold=True)
            sheet.freeze_panes = "A2"
            widths = [len(str(value)) for value in table.header]
        for row in table.rows:
            values = [_cell_value(cell) for cell in row]
            sheet.append(values)
            for index, value in enumerate(values):
                length = len(_text_of(value))
                if index < len(widths):
                    widths[index] = max(widths[index], length)
                else:
                    widths.append(length)
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(index)].width = min(60, max(8, width + 2))
    workbook.save(str(fs(path)))
    return path


def _cell_value(value: Any) -> Any:
    if isinstance(value, (int, float, dt.datetime, dt.date, dt.time)) and not isinstance(value, bool):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    return str(value)


def _dump_json(data: Any, opts: dict[str, Any]) -> str:
    if opts.get("minify"):
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=bool(opts.get("sort_keys")))
    indent = int(opts.get("indent", 2))
    return json.dumps(data, ensure_ascii=False, indent=indent if indent > 0 else None,
                      sort_keys=bool(opts.get("sort_keys"))) + "\n"


def write_json_table(table: Table, path: Path, opts: dict[str, Any]) -> Path:
    shape = str(opts.get("json_shape") or "records")
    data = jsonify(table.columns()) if shape == "columns" else jsonify(table.records())
    return write_text(path, _dump_json(data, opts), str(opts.get("output_encoding") or "utf-8"),
                      str(opts.get("newline") or "lf"))


def write_jsonl_table(table: Table, path: Path, opts: dict[str, Any]) -> Path:
    lines = [json.dumps(jsonify(record), ensure_ascii=False, sort_keys=bool(opts.get("sort_keys")))
             for record in table.records()]
    return write_text(path, "\n".join(lines) + "\n", str(opts.get("output_encoding") or "utf-8"),
                      str(opts.get("newline") or "lf"))


def write_yaml_table(table: Table, path: Path, opts: dict[str, Any]) -> Path:
    import yaml

    text = yaml.safe_dump(jsonify(table.records()), allow_unicode=True, sort_keys=bool(opts.get("sort_keys")),
                          default_flow_style=False, width=100)
    return write_text(path, text, str(opts.get("output_encoding") or "utf-8"),
                      str(opts.get("newline") or "lf"))


def xml_name(text: str, fallback: str = "item") -> str:
    """A valid XML element name derived from a column title."""
    clean = re.sub(r"[^\w.\-]", "_", str(text).strip(), flags=re.UNICODE)
    if not clean:
        return fallback
    if not (clean[0].isalpha() or clean[0] == "_"):
        clean = "_" + clean
    return clean


def write_xml_table(table: Table, path: Path, opts: dict[str, Any]) -> Path:
    import xmltodict

    root = xml_name(str(opts.get("xml_root") or "rows"), "rows")
    item = xml_name(str(opts.get("xml_item") or "row"), "row")
    records = [{xml_name(key, "field"): _text_of(value) for key, value in record.items()}
               for record in table.records()]
    document = {root: {item: records}}
    indent = int(opts.get("indent", 2))
    text = xmltodict.unparse(document, pretty=not opts.get("minify"), indent=" " * max(indent, 1),
                             full_document=True)
    return write_text(path, text + "\n", str(opts.get("output_encoding") or "utf-8"),
                      str(opts.get("newline") or "lf"))


def _md_cell(value: Any) -> str:
    return _text_of(value).replace("|", "\\|").replace("\n", "<br>")


def write_markdown_table(table: Table, path: Path, opts: dict[str, Any]) -> Path:
    header = "| " + " | ".join(_md_cell(h) for h in table.header) + " |"
    rule = "| " + " | ".join("---" for _ in table.header) + " |"
    body = ["| " + " | ".join(_md_cell(cell) for cell in _pad(row, len(table.header))) + " |"
            for row in table.rows]
    text = "\n".join([header, rule, *body]) + "\n"
    return write_text(path, text, str(opts.get("output_encoding") or "utf-8"),
                      str(opts.get("newline") or "lf"))


def write_html_table(table: Table, path: Path, opts: dict[str, Any]) -> Path:
    import html as html_lib

    head = "".join(f"<th>{html_lib.escape(_text_of(h))}</th>" for h in table.header)
    rows = "\n".join(
        "<tr>" + "".join(f"<td>{html_lib.escape(_text_of(cell))}</td>" for cell in _pad(row, len(table.header)))
        + "</tr>" for row in table.rows)
    body = f"<h1>{html_lib.escape(table.name)}</h1>\n<table>\n<thead><tr>{head}</tr></thead>\n<tbody>\n{rows}\n" \
           "</tbody>\n</table>"
    css = CSS_THEMES.get(str(opts.get("css_theme") or "plain"), CSS_THEMES["plain"])
    document = html_document(body, title=table.name, css=css)
    return write_text(path, document, "utf-8", str(opts.get("newline") or "lf"))


def _pad(row: list[Any], width: int) -> list[Any]:
    return list(row) + [""] * (width - len(row)) if len(row) < width else list(row)[:width]


def _sql_type(values: list[Any]) -> str:
    kinds = {type(v) for v in values if v not in ("", None)}
    if kinds and kinds <= {int}:
        return "INTEGER"
    if kinds and kinds <= {int, float}:
        return "REAL"
    return "TEXT"


def write_sqlite(tables: list[Table], path: Path, opts: dict[str, Any]) -> Path:
    """One SQL table per :class:`Table` (existing files are replaced)."""
    target = fs(path)
    if target.exists():
        target.unlink()
    connection = sqlite3.connect(str(target))
    try:
        used: set[str] = set()
        for table in tables:
            name = _sql_identifier(table.name, used)
            columns = _unique_header(list(table.header))
            column_values = table.columns()
            definitions = ", ".join(
                f'"{col.replace(chr(34), chr(34) * 2)}" {_sql_type(column_values.get(col, []))}'
                for col in columns)
            connection.execute(f'CREATE TABLE "{name}" ({definitions})')
            placeholders = ", ".join("?" for _ in columns)
            connection.executemany(
                f'INSERT INTO "{name}" VALUES ({placeholders})',
                [[_sqlite_value(cell) for cell in _pad(row, len(columns))] for row in table.rows])
        connection.commit()
    except sqlite3.DatabaseError as exc:
        raise errors.generic(detail=f"sqlite: {exc}") from exc
    finally:
        connection.close()
    return path


def _sql_identifier(name: str, used: set[str]) -> str:
    clean = re.sub(r'["\s]+', "_", str(name).strip()) or "table1"
    candidate = clean
    counter = 2
    while candidate.lower() in used:
        candidate = f"{clean}_{counter}"
        counter += 1
    used.add(candidate.lower())
    return candidate.replace('"', '""')


def _sqlite_value(value: Any) -> Any:
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, bool):
        return int(value)
    if value is None:
        return ""
    if isinstance(value, (int, float, str, bytes)):
        return value
    return str(value)


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

def _sources(*groups: tuple[str, ...], exclude: tuple[str, ...] = ()) -> frozenset[str]:
    names: list[str] = []
    for group in groups:
        names.extend(group)
    return frozenset(name for name in names if name not in exclude)


_TEXT_ONLY = ("csv", "tsv", "txt")


def _capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = []
    # csv / tsv: 1:1 from text sources (hub edges), 1:n from multi-sheet sources
    for target in ("csv", "tsv"):
        caps.append(Capability(_sources(TEXT_SOURCES, exclude=(target,)), target, hub=target == "csv",
                               fidelity=Fidelity.NATIVE, priority=10, lane="io", timeout_s=300))
        caps.append(Capability(_sources(BOOK_SOURCES), target, arity=Arity.ONE_TO_MANY,
                               fidelity=Fidelity.GOOD, lane="io", timeout_s=300))
    # tree-ish targets: only from the sources data_tree does not own
    for target in ("json", "jsonl", "yaml", "xml"):
        caps.append(Capability(_sources(_TEXT_ONLY, BOOK_SOURCES, exclude=(target,)), target,
                               hub=target == "json", fidelity=Fidelity.NATIVE, priority=10, lane="io",
                               timeout_s=300))
    # documents
    for target in ("md", "html"):
        caps.append(Capability(_sources(("csv", "tsv", "json", "jsonl"), BOOK_SOURCES), target,
                               hub=target == "html", fidelity=Fidelity.GOOD, lane="io", timeout_s=300))
    # workbooks and databases
    caps.append(Capability(_sources(ALL_SOURCES, exclude=("xlsx",)), "xlsx", fidelity=Fidelity.GOOD,
                           lane="io", timeout_s=600))
    caps.append(Capability(_sources(ALL_SOURCES, exclude=("sqlite",)), "sqlite", fidelity=Fidelity.GOOD,
                           lane="io", timeout_s=600))
    # combine several inputs into one workbook / database (sheet or table per input)
    caps.append(Capability(_sources(ALL_SOURCES), "xlsx", op="merge", arity=Arity.MANY_TO_ONE,
                           fidelity=Fidelity.GOOD, lane="io", timeout_s=900))
    caps.append(Capability(_sources(ALL_SOURCES), "sqlite", op="merge", arity=Arity.MANY_TO_ONE,
                           fidelity=Fidelity.GOOD, lane="io", timeout_s=900))
    return tuple(caps)


class DataTabularConverter(Converter):
    """CSV / Excel / JSON / SQLite table conversions."""

    id = "data_tabular"
    name = "data.conv.tabular"
    capabilities = _capabilities()

    options = OptionsSchema([
        make_spec("delimiter", "str", "auto"),
        data_spec("output_delimiter", "str", "auto"),
        make_spec("header", "bool", True),
        make_spec("sheet", "str", ""),
        data_spec("json_shape", "choice", "records", choices=JSON_SHAPE_CHOICES),
        encoding_spec(),
        output_encoding_spec(),
        data_spec("quoting", "choice", "minimal", choices=QUOTING_CHOICES, group="advanced"),
        data_spec("decimal_comma", "bool", False, group="advanced"),
        data_spec("infer_types", "bool", True, group="advanced"),
        data_spec("parse_dates", "bool", False, group="advanced"),
        data_spec("flatten", "bool", True, group="advanced"),
        data_spec("table", "str", "", group="advanced"),
        make_spec("indent", "int", 2, min=0, max=8, group="advanced"),
        data_spec("minify", "bool", False, group="advanced"),
        make_spec("sort_keys", "bool", False, group="advanced"),
        data_spec("xml_root", "str", "rows", group="advanced"),
        data_spec("xml_item", "str", "row", group="advanced"),
        newline_spec(),
    ])

    chain_options = OptionsSchema([
        make_spec("delimiter", "str", "auto"),
        data_spec("output_delimiter", "str", "auto"),
        make_spec("header", "bool", True),
        make_spec("sheet", "str", ""),
        encoding_spec(),
    ])

    # ------------------------------------------------------------- planning
    def output_plan(self, ctx_plan: PlanContext) -> OutputPlan:
        """Only ``sheet=all`` really produces one file per sheet; everything else stays 1:1."""
        if ctx_plan.arity is Arity.ONE_TO_MANY and str(ctx_plan.options.get("sheet") or "").lower() != "all":
            ctx_plan.arity = Arity.ONE_TO_ONE
        return ctx_plan.default_plan()

    # ------------------------------------------------------------------ api
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        if op == "merge":
            return self._combine(ctx, inputs, target, opts)
        source = Path(inputs[0])
        fmt = source_format(source)
        ctx.progress(0.05, "")
        tables = read_tables(source, fmt, opts)
        ctx.check_cancel()
        multi = ctx.output_plan is not None and ctx.output_plan.arity is Arity.ONE_TO_MANY
        sheet = str(opts.get("sheet") or "")
        if multi or (not sheet and target in ("xlsx", "sqlite")):
            sheet = "all"
        selected = select_tables(tables, sheet)
        if multi:
            return self._write_many(ctx, source, selected, target, opts)
        out = Path(ctx.temp_output(ctx.planned_outputs[0]))
        warnings: list[str] = []
        if target in ("xlsx", "sqlite"):
            written = self._write_book(selected, out, target, opts)
        else:
            if len(tables) > 1 and str(opts.get("sheet") or "") == "":
                warnings.append(f"sheet:first:{selected[0].name}")
            written = self._write_single(selected[0], out, target, opts)
        ctx.progress(1.0, "")
        return ConvertResult([written], warnings=warnings,
                             info={"tables": len(selected), "rows": sum(len(t.rows) for t in selected),
                                   "encoding": _output_encoding(target, opts)})

    # -------------------------------------------------------------- writers
    @staticmethod
    def _write_single(table: Table, out: Path, target: str, opts: dict[str, Any]) -> Path:
        if target == "csv":
            return write_delimited(table, out, opts, default_delimiter=",")
        if target == "tsv":
            return write_delimited(table, out, opts, default_delimiter="\t")
        if target == "json":
            return write_json_table(table, out, opts)
        if target == "jsonl":
            return write_jsonl_table(table, out, opts)
        if target == "yaml":
            return write_yaml_table(table, out, opts)
        if target == "xml":
            return write_xml_table(table, out, opts)
        if target == "md":
            return write_markdown_table(table, out, opts)
        if target == "html":
            return write_html_table(table, out, opts)
        raise errors.no_route("table", target)

    @staticmethod
    def _write_book(tables: list[Table], out: Path, target: str, opts: dict[str, Any]) -> Path:
        if target == "xlsx":
            return write_xlsx(tables, out, opts)
        if target == "sqlite":
            return write_sqlite(tables, out, opts)
        raise errors.no_route("table", target)

    def _write_many(self, ctx: ConvertContext, source: Path, tables: list[Table], target: str,
                    opts: dict[str, Any]) -> ConvertResult:
        outputs: list[Path] = []
        for index, table in enumerate(tables, start=1):
            ctx.check_cancel()
            stem = source.stem + "-" + _SAFE_NAME_RE.sub("_", table.name)
            out = Path(ctx.multi_output(index, stem=stem))
            outputs.append(self._write_single(table, out, target, opts))
            ctx.progress(index / max(len(tables), 1), table.name)
        return ConvertResult(outputs, info={"tables": len(outputs)})

    def _combine(self, ctx: ConvertContext, inputs: list[Path], target: str,
                 opts: dict[str, Any]) -> ConvertResult:
        """MANY_TO_ONE: one sheet (or SQL table) per input file."""
        collected: list[Table] = []
        for index, item in enumerate(inputs, start=1):
            ctx.check_cancel()
            path = Path(item)
            tables = read_tables(path, source_format(path), opts)
            for table in select_tables(tables, str(opts.get("sheet") or "all")):
                name = table.name if len(tables) > 1 else path.stem
                collected.append(Table(name=name, header=table.header, rows=table.rows))
            ctx.progress(index / max(len(inputs), 1), path.name)
        out = Path(ctx.temp_output(ctx.planned_outputs[0]))
        written = self._write_book(collected, out, target, opts)
        ctx.progress(1.0, "")
        return ConvertResult([written], info={"tables": len(collected), "inputs": len(inputs),
                                              "encoding": _output_encoding(target, opts)})


def _output_encoding(target: str, opts: dict[str, Any]) -> str:
    """The encoding the engine should use to read the output back for verification."""
    if target in ("xlsx", "sqlite"):
        return ""
    if target == "html":
        return "utf-8"
    return str(opts.get("output_encoding") or "utf-8")


def source_format(path: Path) -> str:
    """Format id of *path* by extension (``txt`` when unknown)."""
    from offconv.core import formats as F

    fmt = F.by_extension(path)
    return fmt.id if fmt is not None else "txt"


CONVERTERS: list[type[Converter]] = [DataTabularConverter]
