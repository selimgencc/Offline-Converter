"""Tabular data converter tests (DESIGN 5.7).

Every assertion re-reads the produced file with the matching library (openpyxl, json, yaml,
xmltodict, sqlite3, csv) and checks the real values, including the Turkish characters of the
fixture set.
"""
from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from offconv.converters import data_tabular as M
from offconv.converters.data_tabular import DataTabularConverter
from offconv.core import errors
from offconv.core.converter import Arity
from offconv.core.naming import OutputPlan, OutputPolicy, PlanContext

CONVERTER = DataTabularConverter()

# The rows of tests/fixtures/generated/sample.csv (see make_fixtures.CSV_ROWS).
NAMES = ["Ayşe", "Çağrı", "Gökçe", "Şule", "Ömer"]
CITIES = ["İstanbul, Kadıköy", "Ankara", "İzmir", "Şanlıurfa", "Çorum"]


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #

@pytest.fixture
def data_ctx(app_settings, fake_backends, tmp_path):
    """``data_ctx(final=...)`` / ``data_ctx(directory=...)`` -> a real :class:`ConvertContext`."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path | None = None, *, directory: Path | None = None, extension: str = ".csv",
              stem: str = "sample", job_id: str = "DATAJOB1") -> ConvertContext:
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        plan = None
        planned: list[Path] = []
        if directory is not None:
            plan = OutputPlan((directory,), Arity.ONE_TO_MANY, directory=directory,
                              file_template="{stem}_{index:03d}", extension=extension,
                              fields={"stem": stem})
            planned = [directory]
        elif final is not None:
            plan = OutputPlan((final,), Arity.ONE_TO_ONE, extension=final.suffix)
            planned = [final]
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=work, settings=app_settings,
                              backends=fake_backends, planned_outputs=planned, output_plan=plan,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress          # type: ignore[attr-defined]
    return _make


def run(ctx, inputs, target, *, op=None, **opts) -> list[Path]:
    """Validate the options like the engine does and run the converter."""
    values = CONVERTER.options.validate(opts, strict=True)
    result = CONVERTER.convert(ctx, [Path(p) for p in inputs], target, op, values)
    assert result.outputs
    for path in result.outputs:
        assert Path(path).is_file() and Path(path).stat().st_size > 0
    return [Path(p) for p in result.outputs]


def read_csv(path: Path, delimiter: str = ",", encoding: str = "utf-8-sig") -> list[list[str]]:
    with path.open("r", encoding=encoding, newline="") as handle:
        return [row for row in csv.reader(handle, delimiter=delimiter) if row]


# --------------------------------------------------------------------------- #
# CSV -> everything
# --------------------------------------------------------------------------- #

def test_csv_to_xlsx_has_bold_header_freeze_and_values(fixture, data_ctx, tmp_path):
    from openpyxl import load_workbook

    out = run(data_ctx(tmp_path / "out.xlsx"), [fixture("sample.csv")], "xlsx")[0]
    book = load_workbook(str(out))
    sheet = book.active
    assert [c.value for c in sheet[1]] == ["id", "name", "city", "score", "note"]
    assert sheet[1][0].font.bold is True
    assert sheet.freeze_panes == "A2"
    assert sheet.column_dimensions["C"].width > 8            # approximate autofit
    assert [row[1].value for row in sheet.iter_rows(min_row=2)] == NAMES
    assert sheet.cell(row=2, column=3).value == "İstanbul, Kadıköy"
    assert sheet.cell(row=2, column=4).value == 91.5         # numbers stay numbers
    assert sheet.cell(row=4, column=5).value == '"tırnaklı" alan'
    book.close()


def test_csv_to_json_records_and_columns(fixture, data_ctx, tmp_path):
    out = run(data_ctx(tmp_path / "out.json"), [fixture("sample.csv")], "json")[0]
    records = json.loads(out.read_text(encoding="utf-8"))
    assert [r["name"] for r in records] == NAMES
    assert records[0] == {"id": 1, "name": "Ayşe", "city": "İstanbul, Kadıköy", "score": 91.5,
                          "note": "ilk kayıt"}

    out = run(data_ctx(tmp_path / "cols.json"), [fixture("sample.csv")], "json", json_shape="columns")[0]
    columns = json.loads(out.read_text(encoding="utf-8"))
    assert columns["city"] == CITIES
    assert columns["score"] == [91.5, 78, 85.25, 66, 100]


def test_csv_to_jsonl_yaml_xml_md_html(fixture, data_ctx, tmp_path):
    import xmltodict
    import yaml

    source = fixture("sample.csv")

    lines = run(data_ctx(tmp_path / "out.jsonl"), [source], "jsonl")[0].read_text(encoding="utf-8")
    records = [json.loads(line) for line in lines.splitlines() if line.strip()]
    assert len(records) == 5 and records[1]["name"] == "Çağrı"

    data = yaml.safe_load(run(data_ctx(tmp_path / "out.yaml"), [source], "yaml")[0]
                          .read_text(encoding="utf-8"))
    assert [r["city"] for r in data] == CITIES

    xml = run(data_ctx(tmp_path / "out.xml"), [source], "xml")[0].read_text(encoding="utf-8")
    parsed = xmltodict.parse(xml)
    assert [r["name"] for r in parsed["rows"]["row"]] == NAMES

    md = run(data_ctx(tmp_path / "out.md"), [source], "md")[0].read_text(encoding="utf-8")
    assert md.splitlines()[0].startswith("| id | name | city |")
    assert "| Şule | Şanlıurfa |" in md.replace(" 4 |", "|")

    html = run(data_ctx(tmp_path / "out.html"), [source], "html")[0].read_text(encoding="utf-8")
    assert "<table>" in html and "<td>Gökçe</td>" in html and 'charset="utf-8"' in html.lower()


def test_csv_roundtrip_through_xlsx_and_json_keeps_values(fixture, data_ctx, tmp_path):
    source = fixture("sample.csv")
    xlsx = run(data_ctx(tmp_path / "step.xlsx"), [source], "xlsx")[0]
    back = run(data_ctx(tmp_path / "back.csv"), [xlsx], "csv")[0]
    rows = read_csv(back)
    assert rows[0] == ["id", "name", "city", "score", "note"]
    assert [row[1] for row in rows[1:]] == NAMES
    assert rows[1][3] == "91.5" and rows[5][3] == "100"

    as_json = run(data_ctx(tmp_path / "step.json"), [source], "json")[0]
    again = run(data_ctx(tmp_path / "again.csv"), [as_json], "csv")[0]
    assert read_csv(again) == rows


def test_csv_to_sqlite_and_back(fixture, data_ctx, tmp_path):
    db = run(data_ctx(tmp_path / "out.sqlite"), [fixture("sample.csv")], "sqlite")[0]
    connection = sqlite3.connect(str(db))
    try:
        names = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        assert names == ["sample"]
        rows = connection.execute('SELECT "id", "name", "city", "score" FROM "sample"').fetchall()
    finally:
        connection.close()
    assert [r[1] for r in rows] == NAMES
    assert rows[0][0] == 1 and rows[0][3] == 91.5

    back = run(data_ctx(tmp_path / "back.csv"), [db], "csv")[0]
    assert [row[1] for row in read_csv(back)[1:]] == NAMES


# --------------------------------------------------------------------------- #
# Delimiters, encodings, headers
# --------------------------------------------------------------------------- #

def test_semicolon_decimal_comma_csv(data_ctx, tmp_path):
    source = tmp_path / "tr.csv"
    source.write_text("ad;şehir;puan\nAyşe;İstanbul;91,5\nÖmer;Çorum;1.234,75\n", encoding="cp1254")

    out = run(data_ctx(tmp_path / "out.json"), [source], "json", decimal_comma=True)[0]
    records = json.loads(out.read_text(encoding="utf-8"))
    assert records[0] == {"ad": "Ayşe", "şehir": "İstanbul", "puan": 91.5}
    assert records[1]["puan"] == 1234.75

    # the delimiter is sniffed; forcing it gives the same result
    forced = run(data_ctx(tmp_path / "forced.json"), [source], "json", delimiter=";",
                 encoding="cp1254", decimal_comma=True)[0]
    assert json.loads(forced.read_text(encoding="utf-8")) == records


def test_csv_output_encoding_bom_and_delimiter(fixture, data_ctx, tmp_path):
    out = run(data_ctx(tmp_path / "excel.csv"), [fixture("sample.csv")], "csv",
              output_encoding="utf-8-sig", output_delimiter=";", newline="crlf")[0]
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")               # BOM Excel expects
    assert b"\r\n" in raw
    text = raw.decode("utf-8-sig")
    assert text.splitlines()[0] == "id;name;city;score;note"
    assert "Gökçe" in text


def test_tsv_target_and_header_option(fixture, data_ctx, tmp_path):
    out = run(data_ctx(tmp_path / "out.tsv"), [fixture("sample.csv")], "tsv")[0]
    rows = read_csv(out, delimiter="\t")
    assert rows[0] == ["id", "name", "city", "score", "note"]
    assert rows[1][2] == "İstanbul, Kadıköy"

    out = run(data_ctx(tmp_path / "nohdr.json"), [fixture("sample.csv")], "json", header=False)[0]
    records = json.loads(out.read_text(encoding="utf-8"))
    assert records[0]["col2"] == "name" and records[1]["col2"] == "Ayşe"


def test_infer_types_can_be_switched_off(fixture, data_ctx, tmp_path):
    out = run(data_ctx(tmp_path / "raw.json"), [fixture("sample.csv")], "json", infer_types=False)[0]
    records = json.loads(out.read_text(encoding="utf-8"))
    assert records[0]["score"] == "91.5" and records[0]["id"] == "1"


# --------------------------------------------------------------------------- #
# JSON / JSONL sources, flattening
# --------------------------------------------------------------------------- #

def test_nested_json_is_flattened_into_columns(data_ctx, tmp_path):
    source = tmp_path / "nested.json"
    source.write_text(json.dumps([
        {"ad": "Ayşe", "adres": {"şehir": "İstanbul", "posta": 34000}, "etiketler": ["a", "ç"]},
        {"ad": "Ömer", "adres": {"şehir": "Çorum", "posta": 19000}, "etiketler": []},
    ], ensure_ascii=False), encoding="utf-8")

    out = run(data_ctx(tmp_path / "flat.csv"), [source], "csv")[0]
    rows = read_csv(out)
    assert rows[0] == ["ad", "adres.şehir", "adres.posta", "etiketler"]
    assert rows[1][:3] == ["Ayşe", "İstanbul", "34000"]

    out = run(data_ctx(tmp_path / "keep.csv"), [source], "csv", flatten=False)[0]
    assert read_csv(out)[0] == ["ad", "adres", "etiketler"]


def test_jsonl_source(data_ctx, tmp_path):
    source = tmp_path / "in.jsonl"
    source.write_text('{"ad": "Ayşe", "puan": 1}\n{"ad": "Çağrı", "puan": 2}\n', encoding="utf-8")
    out = run(data_ctx(tmp_path / "out.csv"), [source], "csv")[0]
    assert read_csv(out) == [["ad", "puan"], ["Ayşe", "1"], ["Çağrı", "2"]]


def test_invalid_json_raises_a_conversion_error(data_ctx, tmp_path):
    source = tmp_path / "broken.json"
    source.write_text("{not json", encoding="utf-8")
    with pytest.raises(errors.ConversionError) as info:
        run(data_ctx(tmp_path / "out.csv"), [source], "csv")
    assert info.value.kind == "input"


# --------------------------------------------------------------------------- #
# Workbooks: per-sheet 1:n, sheet selection, combining
# --------------------------------------------------------------------------- #

def test_xlsx_to_csv_per_sheet_is_one_to_many(fixture, data_ctx, tmp_path):
    ctx = data_ctx(directory=tmp_path / "sheets", stem="sample")
    outputs = run(ctx, [fixture("sample.xlsx")], "csv", sheet="all")
    assert len(outputs) == 2
    names = sorted(p.name for p in outputs)
    assert names[0].startswith("sample-Veriler") and names[1].startswith("sample-")
    veriler = next(p for p in outputs if "Veriler" in p.name)
    rows = read_csv(veriler)
    assert rows[0] == ["id", "ad", "şehir", "puan"]
    assert [row[1] for row in rows[1:6]] == NAMES


def test_xlsx_sheet_selection_and_default(fixture, data_ctx, tmp_path):
    out = run(data_ctx(tmp_path / "first.csv"), [fixture("sample.xlsx")], "csv")[0]
    assert read_csv(out)[0] == ["id", "ad", "şehir", "puan"]

    out = run(data_ctx(tmp_path / "second.csv"), [fixture("sample.xlsx")], "csv", sheet="Özet")[0]
    rows = read_csv(out)
    assert rows[0] == ["anahtar", "değer"]
    assert any("Türkçe" in cell for row in rows for cell in row)

    with pytest.raises(errors.ConversionError):
        run(data_ctx(tmp_path / "none.csv"), [fixture("sample.xlsx")], "csv", sheet="Yok")


def test_xlsx_keeps_every_sheet_when_written_as_a_workbook(fixture, data_ctx, tmp_path):
    from openpyxl import load_workbook

    db = run(data_ctx(tmp_path / "all.sqlite"), [fixture("sample.xlsx")], "sqlite")[0]
    connection = sqlite3.connect(str(db))
    try:
        tables = sorted(row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"))
    finally:
        connection.close()
    assert tables == ["Veriler", "Özet"]

    out = run(data_ctx(tmp_path / "merged.xlsx"), [fixture("sample.csv"), fixture("sample.xlsx")],
              "xlsx", op="merge")[0]
    book = load_workbook(str(out))
    assert book.sheetnames == ["sample", "Veriler", "Özet"]
    assert book["sample"].cell(row=2, column=2).value == "Ayşe"
    book.close()


def test_output_plan_downgrades_to_one_to_one_for_a_single_sheet(tmp_path):
    inputs = [tmp_path / "book.xlsx"]
    inputs[0].write_bytes(b"")
    policy = OutputPolicy()
    plan = CONVERTER.output_plan(PlanContext(inputs=inputs, source_format="xlsx", target="csv", op=None,
                                             arity=Arity.ONE_TO_MANY, policy=policy, options={"sheet": ""}))
    assert plan.arity is Arity.ONE_TO_ONE and plan.primary.name == "book.csv"

    plan = CONVERTER.output_plan(PlanContext(inputs=inputs, source_format="xlsx", target="csv", op=None,
                                             arity=Arity.ONE_TO_MANY, policy=policy,
                                             options={"sheet": "all"}))
    assert plan.arity is Arity.ONE_TO_MANY and plan.directory is not None


# --------------------------------------------------------------------------- #
# Unit level
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("text", "expected"), [
    ("42", 42), ("-7", -7), ("3.5", 3.5), ("007", "007"), ("", ""), ("abc", "abc"),
])
def test_value_typing(text, expected):
    assert M._convert_value(text, infer=True, decimal_comma=False, parse_dates=False) == expected


def test_delimiter_sniffing():
    assert M.resolve_delimiter("auto", "a;b;c\n1;2;3\n") == ";"
    assert M.resolve_delimiter("auto", "a\tb\n1\t2\n") == "\t"
    assert M.resolve_delimiter("semicolon", "") == ";"
    assert M.resolve_delimiter("|", "") == "|"


def test_capabilities_and_options_are_consistent():
    from offconv.core import formats as F

    for cap in DataTabularConverter.capabilities:
        assert F.is_known(cap.target)
        assert cap.op is not None or cap.target not in cap.sources
        assert not (cap.arity is Arity.ONE_TO_MANY and cap.hub)
    CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)


def test_full_chain_csv_xlsx_json_yaml_xml_keeps_the_values(fixture, data_ctx, tmp_path):
    """csv -> xlsx -> json -> yaml -> xml, the way the registry chains the two data converters."""
    import xmltodict
    import yaml

    from offconv.converters.data_tree import DataTreeConverter

    tree = DataTreeConverter()

    xlsx = run(data_ctx(tmp_path / "chain.xlsx"), [fixture("sample.csv")], "xlsx")[0]
    as_json = run(data_ctx(tmp_path / "chain.json"), [xlsx], "json")[0]
    records = json.loads(as_json.read_text(encoding="utf-8"))
    assert [r["name"] for r in records] == NAMES

    ctx = data_ctx(tmp_path / "chain.yaml")
    options = tree.options.validate({}, strict=True)
    as_yaml = Path(tree.convert(ctx, [as_json], "yaml", None, options).outputs[0])
    assert yaml.safe_load(as_yaml.read_text(encoding="utf-8")) == records

    ctx = data_ctx(tmp_path / "chain.xml")
    as_xml = Path(tree.convert(ctx, [as_yaml], "xml", None,
                               tree.options.validate({"xml_root": "kayitlar"}, strict=True)).outputs[0])
    parsed = xmltodict.parse(as_xml.read_text(encoding="utf-8"))["kayitlar"]
    assert [row["name"] for row in parsed["item"]] == NAMES
    assert parsed["item"][0]["city"] == "İstanbul, Kadıköy"


def test_an_unknown_sheet_is_reported_as_sheet_not_found() -> None:
    tables = [M.Table(name="Ocak", header=["a"], rows=[]), M.Table(name="Şubat", header=["a"], rows=[])]
    assert M.select_tables(tables, "şubat")[0].name == "Şubat"
    with pytest.raises(errors.ConversionError) as excinfo:
        M.select_tables(tables, "Mart")
    err = excinfo.value
    assert err.code == "sheet_not_found" and err.kind == "input"
    assert err.extra == {"option": "sheet", "value": "Mart"}
    assert "Ocak" in err.detail and "Mart" in err.message
