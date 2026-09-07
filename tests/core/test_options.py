"""Options schema: coercion, validation, projections (Section 4.2)."""
from __future__ import annotations

import argparse

import pytest

from offconv.core.options import OptionError, OptionSpec, OptionsSchema, make_spec, parse_pages


def schema() -> OptionsSchema:
    return OptionsSchema([
        OptionSpec("quality", "int", 85, "opt.quality", min=1, max=100, unit="%"),
        OptionSpec("scale", "float", 1.0, "opt.percent", min=0.1, max=10.0),
        OptionSpec("lossless", "bool", False, "opt.lossless"),
        OptionSpec("mode", "choice", "crf", "opt.mode",
                   choices=(("crf", "opt.mode.crf"), ("bitrate", "opt.mode.bitrate"), ("size", "opt.mode.size"))),
        OptionSpec("crf", "int", 23, "opt.crf", min=0, max=51, visible_if={"mode": "crf"}),
        OptionSpec("dpi", "choice", 150, "opt.dpi", choices=((72, "a"), (150, "b"), (300, "c"))),
        OptionSpec("sizes", "multichoice", [16, 32], "opt.width", choices=((16, "a"), (32, "b"), (48, "c"))),
        OptionSpec("out", "dir", "", "opt.level", group="advanced"),
        OptionSpec("background", "color", "#ffffff", "opt.background", group="advanced"),
        OptionSpec("pages", "pages", "", "opt.pages"),
        OptionSpec("size", "size", (0, 0), "opt.width", group="advanced"),
        OptionSpec("encoding", "encoding", "auto", "opt.encoding", group="advanced"),
        OptionSpec("title", "str", "", "opt.level", group="advanced"),
    ])


def test_defaults_and_coercion():
    s = schema()
    values = s.validate({"quality": "90", "scale": "1,5", "lossless": "yes", "mode": "BITRATE", "crf": 18.0,
                         "dpi": "300", "sizes": "16,48", "out": "C:/tmp", "background": "FFF", "pages": "1-3, 7,10-",
                         "size": "640x480", "encoding": "UTF8", "title": 5})
    assert values["quality"] == 90 and isinstance(values["quality"], int)
    assert values["scale"] == 1.5
    assert values["lossless"] is True
    assert values["mode"] == "bitrate"
    assert values["crf"] == 18
    assert values["dpi"] == 300 and isinstance(values["dpi"], int)
    assert values["sizes"] == [16, 48]
    assert values["out"] == "C:/tmp"
    assert values["background"] == "#ffffff"
    assert values["pages"] == "1-3,7,10-"
    assert values["size"] == (640, 480)
    assert values["encoding"] == "utf-8"
    assert values["title"] == "5"
    assert s.defaults()["sizes"] == [16, 32]
    assert s.validate(None) == s.defaults()


def test_range_and_choice_violations_fall_back_or_raise():
    s = schema()
    values, warnings = s.check({"quality": 500, "mode": "nope", "dpi": 99, "background": "not a colour",
                                "pages": "a-b", "encoding": "klingon"})
    assert values["quality"] == 85 and values["mode"] == "crf" and values["dpi"] == 150
    assert values["background"] == "#ffffff" and values["pages"] == "" and values["encoding"] == "auto"
    assert len(warnings) == 6
    with pytest.raises(OptionError):
        s.validate({"quality": 0}, strict=True)
    with pytest.raises(OptionError):
        s.validate({"mode": "x"}, strict=True)


def test_unknown_keys_dropped_or_rejected():
    s = schema()
    values, warnings = s.check({"quality": 50, "bogus": 1})
    assert "bogus" not in values and any("bogus" in w for w in warnings)
    assert "bogus" not in s.validate({"bogus": 1})
    with pytest.raises(OptionError):
        s.validate({"bogus": 1}, strict=True)


def test_visible_if():
    crf = schema().get("crf")
    assert crf is not None
    assert crf.is_visible({"mode": "crf"})
    assert not crf.is_visible({"mode": "bitrate"})
    spec = OptionSpec("x", "int", 1, "opt.quality", visible_if={"mode": ["crf", "size"]})
    assert spec.is_visible({"mode": "size"}) and not spec.is_visible({"mode": "bitrate"})


def test_argparse_projection_round_trip():
    s = schema()
    parser = argparse.ArgumentParser()
    s.add_to_argparse(parser)
    ns = parser.parse_args(["--quality", "70", "--no-lossless", "--mode", "size", "--dpi", "72", "--sizes", "32,48",
                            "--background", "#000000", "--pages", "2-4", "--size", "800x600", "--encoding", "cp1254"])
    given = s.from_namespace(ns)
    assert set(given) == {"quality", "lossless", "mode", "dpi", "sizes", "background", "pages", "size", "encoding"}
    values = s.validate(given)
    assert values["quality"] == 70 and values["lossless"] is False and values["mode"] == "size"
    assert values["dpi"] == 72 and values["sizes"] == [32, 48] and values["size"] == (800, 600)
    assert values["encoding"] == "cp1254"
    assert values["scale"] == 1.0  # untouched default
    prefixed = argparse.ArgumentParser()
    s.add_to_argparse(prefixed, prefix="pdf-render")
    ns2 = prefixed.parse_args(["--pdf-render-quality", "10"])
    assert s.from_namespace(ns2, prefix="pdf-render") == {"quality": 10}
    with pytest.raises(SystemExit):
        parser.parse_args(["--mode", "invalid"])


def test_diff_from_defaults_and_merge_and_form_model():
    s = schema()
    assert s.diff_from_defaults({"quality": 85, "mode": "bitrate", "size": [0, 0]}) == {"mode": "bitrate"}
    assert s.diff_from_defaults(None) == {}
    other = OptionsSchema([OptionSpec("quality", "int", 1, "x"), OptionSpec("extra", "bool", True, "opt.lossless")])
    merged = s.merge(other)
    assert merged.get("quality").default == 85  # first wins
    assert "extra" in merged and merged.keys()[-1] == "extra"
    groups = s.to_form_model()
    assert [g.key for g in groups] == ["basic", "advanced"]
    assert groups[0].label == "opt.group.basic"
    assert {spec.key for spec in groups[1].specs} == {"out", "background", "size", "encoding", "title"}


def test_spec_validation_errors():
    with pytest.raises(ValueError):
        OptionSpec("Bad-Key", "int", 1, "x")
    with pytest.raises(ValueError):
        OptionSpec("k", "choice", 1, "x")
    with pytest.raises(ValueError):
        OptionSpec("k", "weird", 1, "x")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        OptionsSchema([OptionSpec("k", "int", 1, "x"), OptionSpec("k", "int", 2, "x")])
    spec = make_spec("quality", "int", 80, min=1, max=100)
    assert spec.label == "opt.quality" and spec.help == "opt.quality.help" and spec.cli_flag == "--quality"
    assert OptionSpec("audio_bitrate_kbps", "int", 1, "x").cli_flag == "--audio-bitrate-kbps"


def test_parse_pages():
    assert parse_pages("", 5) == [0, 1, 2, 3, 4]
    assert parse_pages("1-3,7,10-", 12) == [0, 1, 2, 6, 9, 10, 11]
    assert parse_pages("2-", 3) == [1, 2]
    assert parse_pages("3,1,1", 5) == [2, 0]
    with pytest.raises(ValueError):
        parse_pages("0-2", 5)
    with pytest.raises(ValueError):
        parse_pages("9-12", 5)
    with pytest.raises(ValueError):
        parse_pages("a", 5)
