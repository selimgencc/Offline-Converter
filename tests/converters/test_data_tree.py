"""Structured data converter tests (DESIGN 5.7, "Structured" row).

The round trips below are exact: JSON -> YAML -> TOML -> JSON has to return the very same
Python object, Turkish keys and values included.
"""
from __future__ import annotations

import configparser
import json
import tomllib
from pathlib import Path

import pytest

from offconv.converters.data_tree import DataTreeConverter
from offconv.core import errors
from offconv.core.converter import Arity
from offconv.core.naming import OutputPlan

CONVERTER = DataTreeConverter()


@pytest.fixture
def tree_ctx(app_settings, fake_backends, tmp_path):
    """``tree_ctx(final)`` -> a real :class:`ConvertContext` writing next to *final*."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    def _make(final: Path, *, job_id: str = "TREEJOB1") -> ConvertContext:
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        plan = OutputPlan((final,), Arity.ONE_TO_ONE, extension=final.suffix)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=work, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan)

    return _make


def run(ctx, source, target, *, op=None, **opts) -> Path:
    values = CONVERTER.options.validate(opts, strict=True)
    result = CONVERTER.convert(ctx, [Path(source)], target, op, values)
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0
    return out


# --------------------------------------------------------------------------- #
# Round trips
# --------------------------------------------------------------------------- #

def test_json_yaml_toml_json_round_trip_is_lossless(fixture, tree_ctx, tmp_path):
    import yaml

    source = fixture("sample.json")
    original = json.loads(source.read_text(encoding="utf-8"))

    as_yaml = run(tree_ctx(tmp_path / "step.yaml"), source, "yaml")
    text = as_yaml.read_text(encoding="utf-8")
    assert "şğüçöı" in text                       # allow_unicode, not \\u escapes
    assert yaml.safe_load(text) == original

    as_toml = run(tree_ctx(tmp_path / "step.toml"), as_yaml, "toml")
    assert tomllib.loads(as_toml.read_text(encoding="utf-8")) == original

    back = run(tree_ctx(tmp_path / "back.json"), as_toml, "json")
    assert json.loads(back.read_text(encoding="utf-8")) == original


def test_json_to_xml_and_back_keeps_turkish_text(fixture, tree_ctx, tmp_path):
    import xmltodict

    source = fixture("sample.json")
    as_xml = run(tree_ctx(tmp_path / "step.xml"), source, "xml", xml_root="belge")
    text = as_xml.read_text(encoding="utf-8")
    assert text.startswith("<?xml") and "<belge>" in text
    parsed = xmltodict.parse(text)["belge"]
    assert parsed["türkçe"] == "şğüçöı"
    assert parsed["nested"]["inner"]["key"] == "değer"
    assert parsed["tags"] == ["a", "b", "ç"]

    back = run(tree_ctx(tmp_path / "back.json"), as_xml, "json")
    data = json.loads(back.read_text(encoding="utf-8"))
    assert data["belge"]["version"] == "1"        # XML has no types: everything comes back as text


def test_list_documents_get_a_single_xml_root(tree_ctx, tmp_path):
    import xmltodict

    source = tmp_path / "liste.json"
    source.write_text('[{"ad": "Ayşe"}, {"ad": "Ömer"}]', encoding="utf-8")
    out = run(tree_ctx(tmp_path / "liste.xml"), source, "xml", xml_root="kayitlar", xml_item="kayit")
    parsed = xmltodict.parse(out.read_text(encoding="utf-8"))
    assert [k["ad"] for k in parsed["kayitlar"]["kayit"]] == ["Ayşe", "Ömer"]


def test_yaml_and_toml_fixtures_convert_to_json(fixture, tree_ctx, tmp_path):
    expected = json.loads(fixture("sample.json").read_text(encoding="utf-8"))
    for name in ("sample.yaml", "sample.toml"):
        out = run(tree_ctx(tmp_path / f"{name}.json"), fixture(name), "json")
        assert json.loads(out.read_text(encoding="utf-8")) == expected


def test_xml_fixture_to_csv_records(fixture, tree_ctx, tmp_path):
    import csv as csv_module

    out = run(tree_ctx(tmp_path / "catalog.csv"), fixture("sample.xml"), "csv")
    with out.open(encoding="utf-8", newline="") as handle:
        rows = list(csv_module.reader(handle))
    assert rows[0] == ["@id", "name", "city", "score", "note"]
    assert [row[1] for row in rows[1:]] == ["Ayşe", "Çağrı", "Gökçe", "Şule", "Ömer"]
    assert rows[1][2] == "İstanbul, Kadıköy"


def test_jsonl_round_trip(fixture, tree_ctx, tmp_path):
    source = fixture("sample.json")
    lines = run(tree_ctx(tmp_path / "out.jsonl"), source, "jsonl").read_text(encoding="utf-8")
    records = [json.loads(line) for line in lines.splitlines() if line.strip()]
    assert records == [{"id": 1, "label": "bir"}, {"id": 2, "label": "iki"}]

    jsonl = tmp_path / "in.jsonl"
    jsonl.write_text('{"ad": "Ayşe"}\n{"ad": "Çağrı"}\n', encoding="utf-8")
    out = run(tree_ctx(tmp_path / "from_lines.json"), jsonl, "json")
    assert json.loads(out.read_text(encoding="utf-8")) == [{"ad": "Ayşe"}, {"ad": "Çağrı"}]


# --------------------------------------------------------------------------- #
# INI
# --------------------------------------------------------------------------- #

def test_ini_source_and_target(tree_ctx, tmp_path):
    ini = tmp_path / "ayarlar.ini"
    ini.write_text("[genel]\ndil = tr\nşehir = İstanbul\n\n[gelişmiş]\nseviye = 3\n", encoding="utf-8")

    as_json = run(tree_ctx(tmp_path / "ayarlar.json"), ini, "json")
    data = json.loads(as_json.read_text(encoding="utf-8"))
    assert data == {"genel": {"dil": "tr", "şehir": "İstanbul"}, "gelişmiş": {"seviye": "3"}}

    back = run(tree_ctx(tmp_path / "back.ini"), as_json, "ini")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(back.read_text(encoding="utf-8"))
    assert parser["genel"]["şehir"] == "İstanbul" and parser["gelişmiş"]["seviye"] == "3"


def test_flat_mapping_becomes_a_main_section(tree_ctx, tmp_path):
    source = tmp_path / "flat.json"
    source.write_text(json.dumps({"dil": "tr", "sayı": 3, "açık": True}, ensure_ascii=False),
                      encoding="utf-8")
    out = run(tree_ctx(tmp_path / "flat.ini"), source, "ini")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(out.read_text(encoding="utf-8"))
    assert parser["main"]["dil"] == "tr" and parser["main"]["açık"] == "true"


def test_ini_refuses_nested_documents(fixture, tree_ctx, tmp_path):
    with pytest.raises(errors.ConversionError) as info:
        run(tree_ctx(tmp_path / "bad.ini"), fixture("sample.json"), "ini")
    assert "INI" in info.value.detail


def test_toml_refuses_a_list_document(tree_ctx, tmp_path):
    source = tmp_path / "list.json"
    source.write_text('[{"a": 1}, {"a": 2}]', encoding="utf-8")
    with pytest.raises(errors.ConversionError) as info:
        run(tree_ctx(tmp_path / "bad.toml"), source, "toml")
    assert "TOML" in info.value.detail


# --------------------------------------------------------------------------- #
# reformat
# --------------------------------------------------------------------------- #

def test_reformat_minify_indent_and_sort(fixture, tree_ctx, tmp_path):
    source = fixture("sample.json")
    original = json.loads(source.read_text(encoding="utf-8"))

    minified = run(tree_ctx(tmp_path / "min.json"), source, "json", op="reformat", minify=True)
    text = minified.read_text(encoding="utf-8")
    assert "\n" not in text.strip() and ", " not in text
    assert json.loads(text) == original

    sorted_out = run(tree_ctx(tmp_path / "sorted.json"), source, "json", op="reformat",
                     sort_keys=True, indent=4)
    text = sorted_out.read_text(encoding="utf-8")
    assert list(json.loads(text)) == sorted(original)
    assert text.splitlines()[1].startswith("    ")

    ascii_out = run(tree_ctx(tmp_path / "ascii.json"), source, "json", op="reformat", ensure_ascii=True)
    raw = ascii_out.read_text(encoding="utf-8")
    assert "\\u" in raw and "şğüçöı" not in raw
    assert json.loads(raw) == original


def test_yaml_reformat_keeps_unicode_and_flow_style(fixture, tree_ctx, tmp_path):
    import yaml

    source = fixture("sample.yaml")
    out = run(tree_ctx(tmp_path / "flow.yaml"), source, "yaml", op="reformat", yaml_flow=True)
    text = out.read_text(encoding="utf-8")
    assert "{" in text and yaml.safe_load(text) == yaml.safe_load(source.read_text(encoding="utf-8"))


def test_invalid_documents_raise_input_errors(tree_ctx, tmp_path):
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("a:\n  - b\n c: [", encoding="utf-8")
    with pytest.raises(errors.ConversionError) as info:
        run(tree_ctx(tmp_path / "out.json"), bad_yaml, "json")
    assert info.value.kind == "input"

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("a = = 1", encoding="utf-8")
    with pytest.raises(errors.ConversionError):
        run(tree_ctx(tmp_path / "out2.json"), bad_toml, "json")


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

def test_capabilities_cover_every_pair():
    pairs = {(src, cap.target) for cap in DataTreeConverter.capabilities if cap.op is None
             for src in cap.sources}
    for source in ("json", "yaml", "toml", "xml", "ini", "jsonl"):
        for target in ("json", "yaml", "xml", "csv"):
            if source != target:
                assert (source, target) in pairs
    ops = {cap.op for cap in DataTreeConverter.capabilities if cap.op}
    assert ops == {"reformat"}
    CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)
