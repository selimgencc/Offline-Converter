"""CLI tests (DESIGN 7 and 9.6): every subcommand driven through ``main(argv)``, plus the renderers.

Two contexts are used:

* ``context`` - fake backends and two fake routes (``txt -> md``, ``txt -> docx`` needing Word); it
  keeps the read-only commands and the exit-code paths fast and deterministic;
* ``real_context`` - the real converter registry with Office and LibreOffice pinned unavailable, so
  the conversions below really run but never start a COM server (that is what the ``office`` marker
  is for).
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from offconv.cli import main as cli
from offconv.cli import render
from offconv.core.backends import BACKEND_IDS


@pytest.fixture(autouse=True)
def english():
    """Pin the CLI language so the asserted strings are stable."""
    from offconv import i18n

    previous = i18n.get_language()
    i18n.set_language("en")
    yield
    i18n.set_language(previous)


@pytest.fixture
def context(app_settings, fake_backends, fake_converters, settings_path):
    """A :class:`CliContext` with two fake routes: ``txt -> md`` and ``txt -> docx`` (needs Word)."""
    from offconv.core.registry import ConverterRegistry

    registry = ConverterRegistry(fake_backends)
    registry.register(fake_converters.make("demo_text", ["txt"], "md"))
    registry.register(fake_converters.make("demo_office", ["txt"], "docx", lane="office.word",
                                           requires=("office.word",)))
    fake_backends.force("office.word", False)
    return cli.CliContext(app_settings, fake_backends, registry, settings_path)


@pytest.fixture
def real_context(app_settings, settings_path):
    """The real registry with every Office backend pinned unavailable (no COM in the CLI tests)."""
    from offconv.core.backends import BackendRegistry
    from offconv.core.registry import ConverterRegistry

    backends = BackendRegistry(app_settings)
    for backend in ("office.word", "office.powerpoint", "office.excel", "libreoffice"):
        backends.force(backend, False)
    registry = ConverterRegistry(backends)
    registry.load()
    return cli.CliContext(app_settings, backends, registry, settings_path)


def run(argv, context=None) -> int:
    return cli.main(["--lang", "en", *argv], context=context)


def json_lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip().startswith("{")]


# --------------------------------------------------------------------------- #
# Parser basics
# --------------------------------------------------------------------------- #

def test_help_exits_zero(capsys) -> None:
    assert cli.main(["--help"]) == cli.EXIT_OK
    assert "usage" in capsys.readouterr().out.lower()


def test_version(capsys) -> None:
    assert cli.main(["--version"]) == cli.EXIT_OK
    assert "2.1.0" in capsys.readouterr().out


def test_no_command_prints_help(capsys) -> None:
    assert cli.main([]) == cli.EXIT_USAGE
    assert "usage" in capsys.readouterr().out.lower()


def test_unknown_command_is_a_usage_error(capsys) -> None:
    assert cli.main(["nosuchcommand"]) == cli.EXIT_USAGE
    assert "invalid choice" in capsys.readouterr().err.lower()


def test_every_section_7_subcommand_is_present() -> None:
    parser = cli.build_parser()
    actions = [a for a in parser._subparsers._group_actions if hasattr(a, "choices")]
    commands = set(actions[0].choices)
    assert commands == {"convert", "formats", "resolve", "doctor", "presets", "history", "pdf",
                        "shell", "self-test", "gui"}


def test_convert_accepts_the_full_flag_set() -> None:
    """Every Section 7 flag must keep parsing so scripts written against 2.0 keep working."""
    parser = cli.build_parser()
    args = parser.parse_args(["convert", "a.pptx", "b.pptx", "--to", "pdf", "--op", "merge",
                              "--preset", "lecture-pdf", "-o", "dpi=150", "-o", "quality=80",
                              "--out-dir", "out", "--template", "{stem}", "--on-exists", "skip",
                              "--no-recursive", "--combine", "--dry-run", "--json", "--quiet",
                              "--workers", "4", "--force-basic"])
    assert args.target == "pdf" and args.op == "merge" and args.preset == "lecture-pdf"
    assert args.options == ["dpi=150", "quality=80"]
    assert args.on_exists == "skip" and args.recursive is False
    assert args.combine and args.dry_run and args.json and args.quiet
    assert args.workers == 4 and args.force_basic


# --------------------------------------------------------------------------- #
# doctor
# --------------------------------------------------------------------------- #

def test_doctor_lists_paths_and_backends(context, capsys) -> None:
    assert run(["doctor"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Offline Converter 2.1.0" in out
    assert "Folders" in out and "Backends" in out and "Converters" in out
    for backend_id in ("ffmpeg", "pymupdf", "office.word", "bsdtar"):
        assert backend_id in out
    assert "demo_text" in out


def test_doctor_json(context, capsys) -> None:
    assert run(["doctor", "--json"], context) == cli.EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["app"]["version"] == "2.1.0"
    assert set(data["backends"]) == set(BACKEND_IDS)
    assert data["backends"]["office.word"]["available"] is False
    assert data["backends"]["office.word"]["hint"]
    assert set(data["paths"]) == {"settings", "presets", "history", "logs", "cache", "temp"}
    assert sorted(data["converters"]) == ["demo_office", "demo_text"]
    assert isinstance(data["python"]["store"], bool)


def test_doctor_builds_its_own_context(settings_path, capsys) -> None:
    """Without an injected context the CLI loads settings and probes the real machine."""
    assert cli.main(["--lang", "en", "doctor", "--json"]) == cli.EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["paths"]["settings"] == str(settings_path)
    assert data["backends"]["pymupdf"]["available"] is True


# --------------------------------------------------------------------------- #
# formats
# --------------------------------------------------------------------------- #

def test_formats_overview_groups_by_category(context, capsys) -> None:
    assert run(["formats"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "pdf" in out and "pptx" in out
    assert "Extensions" in out


def test_formats_from(context, capsys) -> None:
    assert run(["formats", "--from", "txt"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Targets reachable from TXT" in out
    assert "md" in out
    assert "docx" not in out          # the Word route is unavailable and --all was not given


def test_formats_from_all_includes_unavailable_routes(context, capsys) -> None:
    assert run(["formats", "--from", "txt", "--all"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "docx" in out and "office.word" in out and "missing" in out


def test_formats_to(context, capsys) -> None:
    assert run(["formats", "--to", "md"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Sources that can produce MD" in out and "txt" in out


def test_formats_accepts_an_extension(context, capsys) -> None:
    assert run(["formats", "--from", ".txt"], context) == cli.EXIT_OK
    assert "TXT" in capsys.readouterr().out


def test_formats_markdown(context, capsys) -> None:
    assert run(["formats", "--markdown"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("# ")
    assert "| Source | Target |" in out
    assert "| txt | md |" in out


def test_formats_rejects_an_unknown_format(context, capsys) -> None:
    assert run(["formats", "--from", "nosuchformat"], context) == cli.EXIT_USAGE
    assert "Unknown format" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# resolve
# --------------------------------------------------------------------------- #

def test_resolve_prints_the_route(context, capsys) -> None:
    assert run(["resolve", "txt", "md"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "TXT -> MD" in out
    assert "demo_text" in out
    assert "ok" in out


def test_resolve_reports_a_missing_backend(context, capsys) -> None:
    assert run(["resolve", "txt", "docx"], context) == cli.EXIT_BACKEND_MISSING
    out = capsys.readouterr().out
    assert "Missing backends: office.word" in out


def test_resolve_without_a_route(context, capsys) -> None:
    assert run(["resolve", "png", "xlsx"], context) == cli.EXIT_FAILED
    assert "no route" in capsys.readouterr().out


def test_resolve_rejects_unknown_formats(context, capsys) -> None:
    assert run(["resolve", "zzz", "pdf"], context) == cli.EXIT_USAGE
    assert run(["resolve", "pdf", "zzz"], context) == cli.EXIT_USAGE
    assert capsys.readouterr().err.count("Unknown format") == 2


def test_resolve_with_an_op(context, fake_converters, capsys) -> None:
    context.registry.register(fake_converters.make("demo_op", ["txt"], "txt", op="reencode"))
    assert run(["resolve", "txt", "txt", "--op", "reencode"], context) == cli.EXIT_OK
    assert "demo_op" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# convert
# --------------------------------------------------------------------------- #

def test_convert_really_converts_a_png(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out)],
               real_context) == cli.EXIT_OK
    text = capsys.readouterr().out
    assert "OK" in text and "sample.png -> sample.jpg" in text
    assert "Done: 1, failed: 0" in text
    produced = out / "sample.jpg"
    assert produced.is_file() and produced.stat().st_size > 0


def test_convert_leaves_no_temp_files(real_context, fixture, tmp_path) -> None:
    from offconv.core import naming

    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "webp", "--out-dir", str(out)],
               real_context) == cli.EXIT_OK
    assert naming.find_temp_paths(out) == []


def test_convert_dry_run_converts_nothing(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out),
                "--dry-run"], real_context) == cli.EXIT_OK
    text = capsys.readouterr().out
    assert "Dry run" in text
    assert "PNG -> JPG (images, native)" in text
    assert str(out / "sample.jpg") in text
    assert "1 file(s) would be converted, 0 skipped." in text
    assert not (out / "sample.jpg").exists()


def test_convert_dry_run_json_ends_with_batch_done(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out),
                "--dry-run", "--json"], real_context) == cli.EXIT_OK
    lines = json_lines(capsys.readouterr().out)
    assert lines[0]["event"] == "plan"
    assert lines[0]["target"] == "jpg" and lines[0]["route"].startswith("PNG -> JPG")
    assert lines[0]["outputs"] == [str(out / "sample.jpg")]
    assert lines[-1] == {"event": "batch_done", "dry_run": True, "done": 0, "failed": 0,
                         "cancelled": 0, "skipped": 0, "planned": 1, "jobs": [lines[0]["job"]]}


def test_convert_dry_run_reports_an_unroutable_input(real_context, fixture, tmp_path, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "xlsx", "--out-dir", str(tmp_path),
                "--dry-run"], real_context) == cli.EXIT_FAILED
    assert "skipped:" in capsys.readouterr().out


def test_convert_json_mirrors_the_job_events(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out),
                "--json"], real_context) == cli.EXIT_OK
    lines = json_lines(capsys.readouterr().out)
    kinds = [line["event"] for line in lines]
    assert kinds[0] == "added" and kinds[-1] == "batch_done"
    assert {"state", "progress", "batch_started"} <= set(kinds)
    progress = [line for line in lines if line["event"] == "progress"]
    assert progress and all(0.0 <= line["fraction"] <= 1.0 for line in progress)
    done = lines[-1]
    assert done["done"] == 1 and done["failed"] == 0 and done["skipped"] == 0
    assert done["outputs"] == [str(out / "sample.jpg")]


def test_convert_quiet_prints_nothing(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out),
                "--quiet"], real_context) == cli.EXIT_OK
    assert capsys.readouterr().out == ""
    assert (out / "sample.jpg").is_file()


def test_convert_honours_the_template_and_the_subdir(real_context, fixture, tmp_path, capsys) -> None:
    source = tmp_path / "kaynak" / "sample.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(fixture("sample.png").read_bytes())
    assert run(["convert", str(source), "--to", "jpg", "--subdir", "cikti",
                "--template", "{stem}_{target}"], real_context) == cli.EXIT_OK
    assert (source.parent / "cikti" / "sample_jpg.jpg").is_file()


def test_convert_on_exists_skip(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "sample.jpg").write_bytes(b"eski")
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out),
                "--on-exists", "skip"], real_context) == cli.EXIT_FAILED
    assert "SKIP" in capsys.readouterr().out
    assert (out / "sample.jpg").read_bytes() == b"eski"


def test_convert_combines_images_into_one_pdf(real_context, fixture, tmp_path, capsys) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    out = tmp_path / "out"
    first = tmp_path / "a.png"
    second = tmp_path / "b.png"
    first.write_bytes(fixture("sample.png").read_bytes())
    second.write_bytes(fixture("sample.png").read_bytes())
    assert run(["convert", str(first), str(second), "--to", "pdf", "--combine",
                "--out-dir", str(out)], real_context) == cli.EXIT_OK
    produced = list(out.glob("*.pdf"))
    assert len(produced) == 1
    with pymupdf.open(produced[0]) as doc:
        assert doc.page_count == 2


def test_convert_recurses_into_folders(real_context, fixture, tmp_path) -> None:
    tree = tmp_path / "tree" / "alt"
    tree.mkdir(parents=True)
    (tree / "sample.png").write_bytes(fixture("sample.png").read_bytes())
    out = tmp_path / "out"
    assert run(["convert", str(tmp_path / "tree"), "--to", "jpg", "--out-dir", str(out),
                "--recursive"], real_context) == cli.EXIT_OK
    assert (out / "alt" / "sample.jpg").is_file()          # mirror_tree keeps the sub-folder


def test_convert_no_recursive_finds_nothing_in_a_subfolder(real_context, fixture, tmp_path) -> None:
    tree = tmp_path / "tree" / "alt"
    tree.mkdir(parents=True)
    (tree / "sample.png").write_bytes(fixture("sample.png").read_bytes())
    out = tmp_path / "out"
    assert run(["convert", str(tmp_path / "tree"), "--to", "jpg", "--out-dir", str(out),
                "--no-recursive"], real_context) == cli.EXIT_OK
    assert not out.exists() or list(out.rglob("*.jpg")) == []


def test_convert_applies_a_preset_and_lets_dash_o_override_it(real_context, fixture, tmp_path,
                                                              capsys) -> None:
    """``--preset`` first, ``-o`` on top (Section 7)."""
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--preset", "web-image", "-o", "quality=55",
                "--out-dir", str(out), "--dry-run", "--json"], real_context) == cli.EXIT_OK
    plan = json_lines(capsys.readouterr().out)[0]
    options = plan["options"]["images"]
    assert plan["target"] == "webp"
    assert options["resize_mode"] == "long_edge"           # from the preset
    assert options["quality"] == 55                        # -o wins


def test_convert_rejects_an_unknown_preset(real_context, fixture, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--preset", "yok"], real_context) == cli.EXIT_USAGE
    assert "Unknown preset: yok" in capsys.readouterr().err


def test_convert_needs_a_target(real_context, fixture, capsys) -> None:
    assert run(["convert", str(fixture("sample.png"))], real_context) == cli.EXIT_USAGE
    assert "target format is required" in capsys.readouterr().err


def test_convert_rejects_an_unknown_target_format(real_context, fixture, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "zzz"], real_context) == cli.EXIT_USAGE
    assert "Unknown format: zzz" in capsys.readouterr().err


def test_convert_rejects_an_unknown_option(real_context, fixture, tmp_path, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "-o", "nosuch=1",
                "--out-dir", str(tmp_path / "out")], real_context) == cli.EXIT_USAGE
    assert "Unknown option for this route: nosuch" in capsys.readouterr().err
    assert not (tmp_path / "out" / "sample.jpg").exists()


def test_convert_rejects_an_out_of_range_option_value(real_context, fixture, tmp_path, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "-o", "quality=500",
                "--out-dir", str(tmp_path / "out")], real_context) == cli.EXIT_USAGE
    err = capsys.readouterr().err
    assert "[images]" in err and "quality" in err


def test_convert_rejects_a_malformed_option_pair(real_context, fixture, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "-o", "quality"],
               real_context) == cli.EXIT_USAGE
    assert "-o expects key=value" in capsys.readouterr().err


def test_a_converter_scoped_option_is_accepted(real_context, fixture, tmp_path, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "-o", "images.quality=55",
                "--out-dir", str(tmp_path / "out"), "--dry-run", "--json"],
               real_context) == cli.EXIT_OK
    plan = json_lines(capsys.readouterr().out)[0]
    assert plan["options"]["images"]["quality"] == 55


def test_convert_without_a_route_exits_one(real_context, fixture, tmp_path, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "xlsx", "--out-dir", str(tmp_path)],
               real_context) == cli.EXIT_FAILED
    out = capsys.readouterr().out
    assert "SKIP" in out and "skipped: 1" in out


def test_convert_reports_a_missing_input(real_context, tmp_path, capsys) -> None:
    assert run(["convert", str(tmp_path / "yok.png"), "--to", "jpg", "--out-dir", str(tmp_path)],
               real_context) == cli.EXIT_FAILED
    assert "SKIP" in capsys.readouterr().out


def test_convert_exits_three_when_the_backend_is_missing(context, tmp_path, capsys) -> None:
    """Nothing could run because Word is not installed - Section 7 exit code 3."""
    source = tmp_path / "not.txt"
    source.write_text("merhaba", encoding="utf-8")
    assert run(["convert", str(source), "--to", "docx", "--out-dir", str(tmp_path / "out")],
               context) == cli.EXIT_BACKEND_MISSING
    out = capsys.readouterr().out
    assert "SKIP" in out and "Microsoft Word" in out


def test_force_basic_prefers_the_office_free_route(real_context, fixture, tmp_path, capsys) -> None:
    real_context.backends.force("office.powerpoint", True)
    assert real_context.registry.resolve("pptx", "pdf").converter_ids == ("office_powerpoint",)
    assert run(["convert", str(fixture("sample.pptx")), "--to", "pdf", "--out-dir", str(tmp_path),
                "--dry-run", "--force-basic"], real_context) == cli.EXIT_OK
    assert "office_mupdf" in capsys.readouterr().out


def test_workers_is_not_written_back_to_settings(real_context, fixture, tmp_path) -> None:
    before = real_context.settings_path.read_text(encoding="utf-8") if \
        real_context.settings_path.is_file() else ""
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--workers", "3",
                "--out-dir", str(tmp_path / "out")], real_context) == cli.EXIT_OK
    after = real_context.settings_path.read_text(encoding="utf-8") if \
        real_context.settings_path.is_file() else ""
    assert after == before


def test_ctrl_c_during_a_batch_returns_130(real_context, fixture, tmp_path, monkeypatch, capsys) -> None:
    from offconv.core import naming

    def interrupt(self, timeout=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(render.TextSink, "wait", interrupt)
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out)],
               real_context) == cli.EXIT_INTERRUPTED
    assert "Cancelled" in capsys.readouterr().err
    assert not out.exists() or naming.find_temp_paths(out) == []


def test_turkish_output_uses_the_cli_fragment(real_context, fixture, tmp_path, capsys) -> None:
    assert cli.main(["--lang", "tr", "convert", str(fixture("sample.png")), "--to", "jpg",
                     "--out-dir", str(tmp_path / "out"), "--dry-run"],
                    context=real_context) == cli.EXIT_OK
    assert "Deneme çalıştırması" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# presets
# --------------------------------------------------------------------------- #

def test_presets_list(real_context, capsys) -> None:
    assert run(["presets", "list"], real_context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "lecture-pdf" in out and "built-in" in out and "Categories" in out


def test_presets_defaults_to_list(real_context, capsys) -> None:
    assert run(["presets"], real_context) == cli.EXIT_OK
    assert "avi-mp4" in capsys.readouterr().out


def test_presets_show(real_context, capsys) -> None:
    assert run(["presets", "show", "avi-mp4"], real_context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "avi-mp4" in out and "mp4" in out
    assert "media_video" in out and '"crf": 23' in out


def test_presets_show_rejects_an_unknown_id(real_context, capsys) -> None:
    assert run(["presets", "show", "yok"], real_context) == cli.EXIT_USAGE
    assert "Unknown preset: yok" in capsys.readouterr().err


def test_presets_export_import_delete_round_trip(real_context, tmp_path, capsys) -> None:
    exported = tmp_path / "dis" / "web-image.json"
    assert run(["presets", "export", "web-image", str(exported)], real_context) == cli.EXIT_OK
    assert json.loads(exported.read_text(encoding="utf-8"))["id"] == "web-image"

    data = json.loads(exported.read_text(encoding="utf-8"))
    data["id"] = "benim-onayarim"
    data["name"] = {"tr": "Benim ön ayarım", "en": "My preset"}
    mine = tmp_path / "benim.json"
    mine.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    real_context.preset_store = None                       # a fresh store, like a new process
    assert run(["presets", "import", str(mine)], real_context) == cli.EXIT_OK
    assert (real_context.settings_path.parent / "presets" / "benim-onayarim.json").is_file()

    real_context.preset_store = None
    assert run(["presets", "list"], real_context) == cli.EXIT_OK
    assert "benim-onayarim" in capsys.readouterr().out

    assert run(["presets", "delete", "benim-onayarim"], real_context) == cli.EXIT_OK
    assert not (real_context.settings_path.parent / "presets" / "benim-onayarim.json").exists()


def test_presets_delete_refuses_a_builtin(real_context, capsys) -> None:
    assert run(["presets", "delete", "avi-mp4"], real_context) == cli.EXIT_FAILED
    assert "built-in preset" in capsys.readouterr().err


def test_presets_import_reports_a_broken_file(real_context, tmp_path, capsys) -> None:
    bad = tmp_path / "bozuk.json"
    bad.write_text("{ not json", encoding="utf-8")
    assert run(["presets", "import", str(bad)], real_context) == cli.EXIT_USAGE
    assert "could not be imported" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# history
# --------------------------------------------------------------------------- #

def test_history_is_empty_at_first(real_context, capsys) -> None:
    assert run(["history"], real_context) == cli.EXIT_OK
    assert "The history is empty." in capsys.readouterr().out


def test_history_records_a_conversion(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out)],
               real_context) == cli.EXIT_OK
    capsys.readouterr()
    assert run(["history"], real_context) == cli.EXIT_OK
    text = capsys.readouterr().out
    assert "sample.png" in text and "sample.jpg" in text and "done" in text


def test_history_json_and_query_and_clear(real_context, fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(out)],
               real_context) == cli.EXIT_OK
    capsys.readouterr()

    assert run(["history", "--json", "--limit", "5"], real_context) == cli.EXIT_OK
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["target"] == "jpg" and rows[0]["status"] == "done"
    assert rows[0]["outputs"] == [str(out / "sample.jpg")]

    assert run(["history", "--query", "hicbiryerde", "--json"], real_context) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == []

    assert run(["history", "clear"], real_context) == cli.EXIT_OK
    assert "1 history record(s) removed." in capsys.readouterr().out
    assert run(["history"], real_context) == cli.EXIT_OK
    assert "The history is empty." in capsys.readouterr().out


def test_a_dry_run_is_not_recorded(real_context, fixture, tmp_path, capsys) -> None:
    assert run(["convert", str(fixture("sample.png")), "--to", "jpg", "--out-dir", str(tmp_path),
                "--dry-run"], real_context) == cli.EXIT_OK
    capsys.readouterr()
    assert run(["history"], real_context) == cli.EXIT_OK
    assert "The history is empty." in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# pdf shortcuts
# --------------------------------------------------------------------------- #

def test_pdf_without_an_action_is_a_usage_error(real_context, capsys) -> None:
    assert run(["pdf"], real_context) == cli.EXIT_USAGE
    assert "Choose an operation" in capsys.readouterr().err


def test_pdf_merge(real_context, fixture, tmp_path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    source = fixture("sample.pdf")
    with pymupdf.open(source) as doc:
        pages = doc.page_count
    first, second = tmp_path / "a.pdf", tmp_path / "b.pdf"
    first.write_bytes(source.read_bytes())
    second.write_bytes(source.read_bytes())
    merged = tmp_path / "birlesik.pdf"
    assert run(["pdf", "merge", str(first), str(second), "-o", str(merged)],
               real_context) == cli.EXIT_OK
    assert merged.is_file()
    with pymupdf.open(merged) as doc:
        assert doc.page_count == 2 * pages


def test_pdf_split_every(real_context, fixture, tmp_path, capsys) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    source = tmp_path / "a.pdf"
    source.write_bytes(fixture("sample.pdf").read_bytes())
    with pymupdf.open(source) as doc:
        pages = doc.page_count
    assert run(["pdf", "split", str(source), "--every", "2"], real_context) == cli.EXIT_OK
    parts = sorted((tmp_path / "a_pdf").glob("*.pdf"))
    assert len(parts) == (pages + 1) // 2


def test_pdf_split_pages(real_context, fixture, tmp_path) -> None:
    pytest.importorskip("pymupdf")
    source = tmp_path / "a.pdf"
    source.write_bytes(fixture("sample.pdf").read_bytes())
    assert run(["pdf", "split", str(source), "--pages", "1,2"], real_context) == cli.EXIT_OK
    assert len(sorted((tmp_path / "a_pdf").glob("*.pdf"))) == 2


def test_pdf_rotate_compress_protect_unlock(real_context, fixture, tmp_path) -> None:
    """A same-format op names itself after what it did instead of colliding with its input."""
    pymupdf = pytest.importorskip("pymupdf")
    source = tmp_path / "a.pdf"
    source.write_bytes(fixture("sample.pdf").read_bytes())
    assert run(["pdf", "rotate", str(source), "--angle", "90"], real_context) == cli.EXIT_OK
    assert run(["pdf", "compress", str(source), "--level", "email"], real_context) == cli.EXIT_OK
    assert run(["pdf", "protect", str(source), "--user", "gizli"], real_context) == cli.EXIT_OK
    rotated = tmp_path / "a_rotated.pdf"
    compressed = tmp_path / "a_compressed.pdf"
    protected = tmp_path / "a_protected.pdf"
    assert rotated.is_file() and compressed.is_file() and protected.is_file()
    assert not list(tmp_path.glob("a (*.pdf")), "the input must never be shadowed by 'a (1).pdf'"
    with pymupdf.open(rotated) as doc:
        assert doc[0].rotation == 90
    with pymupdf.open(protected) as doc:
        assert doc.needs_pass
    assert run(["pdf", "unlock", str(protected), "--password", "gizli"],
               real_context) == cli.EXIT_OK
    assert (tmp_path / "a_protected_unlocked.pdf").is_file()


def test_pdf_actions_accept_an_output_location(real_context, fixture, tmp_path) -> None:
    """Every pdf action takes the same --out-dir/-o flags as convert, not only merge."""
    pymupdf = pytest.importorskip("pymupdf")
    source = tmp_path / "a.pdf"
    source.write_bytes(fixture("sample.pdf").read_bytes())
    exact = tmp_path / "kucuk.pdf"
    assert run(["pdf", "compress", str(source), "--level", "email", "-o", str(exact)],
               real_context) == cli.EXIT_OK
    assert exact.is_file()

    out_dir = tmp_path / "cikti"
    assert run(["pdf", "rotate", str(source), "--angle", "180", "--out-dir", str(out_dir)],
               real_context) == cli.EXIT_OK
    produced = sorted(out_dir.glob("*.pdf"))
    assert len(produced) == 1
    with pymupdf.open(produced[0]) as doc:
        assert doc[0].rotation == 180

    pages_dir = tmp_path / "sayfalar"
    assert run(["pdf", "to-images", str(source), "--dpi", "72", "--out-dir", str(pages_dir)],
               real_context) == cli.EXIT_OK
    assert list(pages_dir.rglob("*.png"))

    assert run(["pdf", "compress", str(source), "--template", "{stem}-kucuk",
                "--out-dir", str(out_dir)], real_context) == cli.EXIT_OK
    assert (out_dir / "a-kucuk.pdf").is_file()


def test_pdf_to_text_and_to_images(real_context, fixture, tmp_path) -> None:
    pytest.importorskip("pymupdf")
    source = tmp_path / "a.pdf"
    source.write_bytes(fixture("sample.pdf").read_bytes())
    assert run(["pdf", "to-text", str(source)], real_context) == cli.EXIT_OK
    assert (tmp_path / "a.txt").is_file()
    assert run(["pdf", "to-images", str(source), "--dpi", "72"], real_context) == cli.EXIT_OK
    assert sorted((tmp_path / "a_png").glob("*.png"))


def test_pdf_to_images_rejects_an_unknown_format(real_context, fixture, tmp_path, capsys) -> None:
    source = tmp_path / "a.pdf"
    source.write_bytes(fixture("sample.pdf").read_bytes())
    assert run(["pdf", "to-images", str(source), "--format", "zzz"], real_context) == cli.EXIT_USAGE
    assert "Unknown format" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# shell integration (against the real offconv.gui.integration)
# --------------------------------------------------------------------------- #

@pytest.fixture
def shell_env(tmp_path, monkeypatch):
    """The real integration module pointed at ``tmp_path`` and a throw-away ``HKCU`` subkey.

    ``default_locations`` and the ``IShellLink`` writer are replaced, so neither the real Start Menu,
    Desktop and Send To folders nor the real ``Software\\Classes`` keys are ever touched.
    """
    import uuid

    from offconv import paths
    from offconv.gui import integration

    root = rf"Software\OfflineConverterTest\{uuid.uuid4().hex}"
    locations = integration.Locations(
        start_menu=tmp_path / "StartMenu",
        desktop=tmp_path / "Desktop",
        send_to=tmp_path / "SendTo",
        classes_key=rf"{root}\Classes",
        app_paths_key=rf"{root}\AppPaths",
        record=tmp_path / "integration.json",
    )
    written: list[dict] = []

    def writer(path, launcher, *, arguments="", description="", app_id=""):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"LNK")
        written.append({"path": path, "arguments": arguments, "description": description})
        return path

    monkeypatch.setattr(integration, "default_locations", lambda: locations)
    monkeypatch.setattr(integration, "write_shortcut", writer)
    monkeypatch.setattr(paths, "writes_are_redirected", lambda: False)
    env = types.SimpleNamespace(module=integration, locations=locations, root=root, written=written)
    try:
        yield env
    finally:
        integration._delete_tree(root)


def _shell_files(env) -> list[Path]:
    loc = env.locations
    return sorted(p for folder in (loc.start_menu, loc.desktop, loc.send_to) if folder.exists()
                  for p in folder.rglob("*") if p.is_file())


def test_shell_without_an_action_is_a_usage_error(context, capsys) -> None:
    assert run(["shell"], context) == cli.EXIT_USAGE
    assert "install" in capsys.readouterr().err


def test_shell_reports_a_missing_integration_module(context, monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "offconv.gui.integration", None)
    assert run(["shell", "install", "--all"], context) == cli.EXIT_BACKEND_MISSING
    assert "Desktop integration is not available" in capsys.readouterr().err


def test_the_shell_flags_map_onto_integration_item_ids() -> None:
    from offconv.gui import integration

    assert set(cli.SHELL_ITEMS) == set(integration.ITEMS)
    parser = cli.build_parser()
    for flag in ("--sendto", "--send-to"):
        args = parser.parse_args(["shell", "install", flag])
        assert cli._shell_items(args) == ["send_to"]
    args = parser.parse_args(["shell", "install", "--preset-send-to", "--app-paths"])
    assert cli._shell_items(args) == ["preset_send_to", "app_paths"]
    assert cli._shell_items(parser.parse_args(["shell", "install"])) == list(cli.SHELL_ITEMS)


def test_shell_install_all_installs_every_item(context, shell_env, capsys) -> None:
    assert run(["shell", "install", "--all"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    loc = shell_env.locations
    for folder in (loc.start_menu, loc.desktop, loc.send_to):
        assert (folder / shell_env.module.SHORTCUT_NAME).is_file()
    status = shell_env.module.status()
    assert all(status[item] for item in ("start_menu", "desktop", "send_to", "context_menu", "app_paths"))
    assert "Installed: Desktop shortcut" in out and "0 failed" in out
    record = shell_env.module.load_record(loc.record)
    assert {"start_menu", "desktop", "send_to", "context_menu", "app_paths"} <= set(record.items)


def test_shell_install_selects_only_the_given_items(context, shell_env, capsys) -> None:
    assert run(["shell", "install", "--desktop", "--send-to"], context) == cli.EXIT_OK
    assert [p.parent.name for p in _shell_files(shell_env)] == ["Desktop", "SendTo"]
    status = shell_env.module.status()
    assert status["desktop"] and status["send_to"]
    assert not status["context_menu"] and not status["app_paths"] and not status["start_menu"]


def test_shell_install_gives_the_pinned_presets_their_entries(real_context, shell_env) -> None:
    import winreg

    real_context.settings.pinned_presets = ["lecture-pdf", "avi-mp4"]
    assert run(["shell", "install", "--preset-send-to", "--context-menu"], real_context) == cli.EXIT_OK
    arguments = sorted(call["arguments"] for call in shell_env.written)
    assert any("--preset lecture-pdf --start" in a for a in arguments)
    assert any("--preset avi-mp4 --start" in a for a in arguments)
    root = rf"{shell_env.locations.classes_key}\*\shell\OfflineConverter\shell"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as key:
        subkeys = {winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])}
    assert any(name.endswith("lecture-pdf") for name in subkeys)
    assert any(name.endswith("avi-mp4") for name in subkeys)


def test_shell_install_dry_run_writes_nothing(context, shell_env, capsys) -> None:
    assert run(["shell", "install", "--all", "--dry-run"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    loc = shell_env.locations
    assert str(loc.desktop / shell_env.module.SHORTCUT_NAME) in out
    assert rf"HKCU\{loc.classes_key}\*\shell\OfflineConverter" in out
    assert rf"HKCU\{loc.app_paths_key}\OfflineConverter.exe" in out
    assert "Dry run" in out
    assert _shell_files(shell_env) == [] and shell_env.written == []
    assert not loc.record.exists()
    assert not shell_env.module.key_exists(shell_env.root)


def test_shell_skips_the_appdata_items_on_a_store_python(context, shell_env, monkeypatch, capsys) -> None:
    """Store-Python rule: registry items and the Desktop shortcut work, Start Menu / Send To do not."""
    from offconv import paths

    monkeypatch.setattr(paths, "writes_are_redirected", lambda: True)
    assert run(["shell", "install", "--all"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Skipped for this interpreter" in out and "Start Menu shortcut" in out
    assert [p.parent.name for p in _shell_files(shell_env)] == ["Desktop"]
    status = shell_env.module.status()
    assert status["context_menu"] and status["app_paths"] and not status["start_menu"]


def test_shell_on_a_store_python_with_only_blocked_items_installs_nothing(context, shell_env, monkeypatch,
                                                                          capsys) -> None:
    from offconv import paths

    monkeypatch.setattr(paths, "writes_are_redirected", lambda: True)
    assert run(["shell", "install", "--start-menu", "--sendto"], context) == cli.EXIT_FAILED
    assert "Nothing left to install" in capsys.readouterr().out
    assert _shell_files(shell_env) == []


def test_shell_install_exits_non_zero_when_an_item_fails(context, shell_env, monkeypatch, capsys) -> None:
    def broken(path, launcher, **kw):
        if path.parent == shell_env.locations.desktop:
            raise OSError("desktop is read-only")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"LNK")
        return path

    monkeypatch.setattr(shell_env.module, "write_shortcut", broken)
    assert run(["shell", "install", "--desktop", "--start-menu"], context) == cli.EXIT_FAILED
    captured = capsys.readouterr()
    assert "Failed: Desktop shortcut: desktop is read-only" in captured.err
    assert "Installed: Start Menu shortcut" in captured.out and "1 failed" in captured.out


def test_shell_reports_an_integration_that_raises(context, shell_env, monkeypatch, capsys) -> None:
    def boom(items, **kw):
        raise OSError("registry is read-only")

    monkeypatch.setattr(shell_env.module, "install", boom)
    assert run(["shell", "install", "--all"], context) == cli.EXIT_FAILED
    assert "registry is read-only" in capsys.readouterr().err


def test_shell_uninstall_dry_run_lists_the_record(context, shell_env, capsys) -> None:
    assert run(["shell", "uninstall", "--dry-run"], context) == cli.EXIT_OK
    assert "Nothing is registered" in capsys.readouterr().out
    assert run(["shell", "install", "--desktop", "--app-paths"], context) == cli.EXIT_OK
    capsys.readouterr()
    assert run(["shell", "uninstall", "--dry-run"], context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Would remove 2 registration(s)" in out
    assert str(shell_env.locations.desktop / shell_env.module.SHORTCUT_NAME) in out
    assert shell_env.module.status()["desktop"] and shell_env.module.status()["app_paths"]


def test_shell_install_then_uninstall_leaves_nothing_behind(real_context, shell_env, capsys) -> None:
    """End to end: every file and every key ``install --all`` created is gone after ``uninstall``."""
    real_context.settings.pinned_presets = ["lecture-pdf"]
    assert run(["shell", "install", "--all"], real_context) == cli.EXIT_OK
    assert _shell_files(shell_env)
    assert shell_env.module.key_exists(shell_env.locations.classes_key)
    capsys.readouterr()

    assert run(["shell", "uninstall"], real_context) == cli.EXIT_OK
    assert "Removed" in capsys.readouterr().out
    assert _shell_files(shell_env) == []
    loc = shell_env.locations
    for scope in ("*", "Directory"):
        assert not shell_env.module.key_exists(rf"{loc.classes_key}\{scope}\shell\OfflineConverter")
    assert not shell_env.module.key_exists(rf"{loc.app_paths_key}\OfflineConverter.exe")
    assert not any(shell_env.module.status().values())
    record = shell_env.module.load_record(loc.record)
    assert record.items == [] and record.shortcuts == [] and record.keys == []


# --------------------------------------------------------------------------- #
# self-test
# --------------------------------------------------------------------------- #

def test_self_test_quick(real_context, capsys) -> None:
    assert run(["self-test", "--quick"], real_context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Self test" in out
    for case in ("pillow", "pymupdf", "markup", "data-tree"):
        assert case in out
    assert "0 failed" in out
    assert "ffmpeg" not in out                              # --quick leaves the slow cases out


def test_self_test_keeps_its_files_with_out(real_context, tmp_path, capsys) -> None:
    target = tmp_path / "kendi-sinama"
    assert run(["self-test", "--quick", "--out", str(target)], real_context) == cli.EXIT_OK
    assert (target / "input" / "selftest.png").is_file()
    assert (target / "output" / "selftest.jpg").is_file()
    assert str(target) in capsys.readouterr().out


def test_self_test_reports_a_route_that_is_missing_here(real_context, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "SELF_TEST_CASES", (
        cli.SelfTestCase("nope", "x.txt", "txt", "mp4", cli._write_text("x"), quick=True),))
    assert run(["self-test", "--quick"], real_context) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "no route on this machine" in out and "1 skipped" in out


# --------------------------------------------------------------------------- #
# gui
# --------------------------------------------------------------------------- #

def test_gui_reports_a_missing_package(context, monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "offconv.gui.app", None)
    assert run(["gui"], context) == cli.EXIT_USAGE
    assert "graphical interface cannot be started" in capsys.readouterr().err


def test_gui_forwards_the_arguments(context, monkeypatch) -> None:
    seen = {}

    def gui_main(argv):
        seen["argv"] = list(argv)
        return 0

    module = types.ModuleType("offconv.gui.app")
    module.main = gui_main
    monkeypatch.setitem(sys.modules, "offconv.gui", types.ModuleType("offconv.gui"))
    monkeypatch.setitem(sys.modules, "offconv.gui.app", module)
    assert run(["gui", "a.pptx", "--preset", "lecture-pdf", "--to", "pdf", "--start"],
               context) == cli.EXIT_OK
    assert seen["argv"] == ["a.pptx", "--preset", "lecture-pdf", "--to", "pdf", "--start"]


def test_gui_reports_a_module_without_main(context, monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "offconv.gui", types.ModuleType("offconv.gui"))
    monkeypatch.setitem(sys.modules, "offconv.gui.app", types.ModuleType("offconv.gui.app"))
    assert run(["gui"], context) == cli.EXIT_USAGE
    assert "main()" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Interruption and error handling
# --------------------------------------------------------------------------- #

def test_ctrl_c_returns_130(context, monkeypatch, capsys) -> None:
    def boom(args, ctx):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "cmd_doctor", boom)
    monkeypatch.setattr(cli, "build_parser", _parser_with(boom))
    assert run(["doctor"], context) == cli.EXIT_INTERRUPTED
    assert "Cancelled" in capsys.readouterr().err


def test_a_backend_error_returns_three(context, monkeypatch, capsys) -> None:
    from offconv.core import errors

    def boom(args, ctx):
        raise errors.backend_missing("ffmpeg")

    monkeypatch.setattr(cli, "build_parser", _parser_with(boom))
    assert run(["doctor"], context) == cli.EXIT_BACKEND_MISSING
    err = capsys.readouterr().err
    assert "Error:" in err and "ffmpeg" in err


def _parser_with(handler):
    """A parser whose ``doctor`` subcommand calls *handler* (keeps the rest intact)."""
    original = cli.build_parser

    def build():
        parser = original()
        for action in parser._subparsers._group_actions:
            if hasattr(action, "choices") and "doctor" in action.choices:
                action.choices["doctor"].set_defaults(handler=handler)
        return parser

    return build


# --------------------------------------------------------------------------- #
# Module and console-script entry points
# --------------------------------------------------------------------------- #

def test_python_dash_m_offconv_cli_runs() -> None:
    completed = subprocess.run([sys.executable, "-m", "offconv.cli", "--version"],
                               capture_output=True, text=True, timeout=120, check=False)
    assert completed.returncode == 0, completed.stderr
    assert "2.1.0" in completed.stdout


def test_console_script_points_at_main() -> None:
    from importlib.metadata import entry_points

    scripts = {ep.name: ep.value for ep in entry_points(group="console_scripts")}
    assert scripts.get("offconv") == "offconv.cli.main:main"


def test_the_cli_package_does_not_shadow_the_main_module() -> None:
    """``offconv.cli.main`` must resolve to the module the console script points at."""
    import types as _types

    from offconv import cli as cli_package

    assert isinstance(cli_package.main, _types.ModuleType)
    assert callable(cli_package.main.main)


# --------------------------------------------------------------------------- #
# render helpers
# --------------------------------------------------------------------------- #

def test_human_size_and_duration() -> None:
    assert render.human_size(0) == "0 B"
    assert render.human_size(1536) == "1.5 KB"
    assert render.human_size(5 * 1024 * 1024) == "5.0 MB"
    assert render.human_duration(1.24) == "1.2 s"
    assert render.human_duration(75) == "1m 15s"
    assert render.human_duration(3725) == "1h 02m"


def test_table_alignment() -> None:
    text = render.table([["a", "1"], ["bbb", "22"]], ["name", "n"])
    lines = text.splitlines()
    assert lines[0].startswith("name")
    assert set(lines[1]) <= {"-", " "}
    assert lines[2].startswith("a  ")
    assert render.table([]) == ""


def test_markdown_table() -> None:
    text = render.markdown_table([["a", "b"]], ["x", "y"])
    assert text.splitlines() == ["| x | y |", "|---|---|", "| a | b |"]


def test_output_summary_collapses_long_lists() -> None:
    assert render.output_summary([]) == "-"
    assert render.output_summary([Path("a.png")]) == "a.png"
    many = [Path(f"p{i}.png") for i in range(10)]
    assert render.output_summary(many) == "p0.png, p1.png, p2.png (+7)"


def test_colours_only_on_a_tty() -> None:
    plain = io.StringIO()
    assert render.supports_color(plain) is False
    assert render.colorize("OK", render.OK_MARK, enabled=False) == "OK"
    assert render.colorize("OK", render.OK_MARK, enabled=True).startswith("\033[32m")


def test_sinks_render_engine_events(engine, fake_converters, tmp_path) -> None:
    engine.registry.register(fake_converters.make("demo_text", ["txt"], "md"))
    source = tmp_path / "note.txt"
    source.write_text("merhaba", encoding="utf-8")
    snapshots = engine.run([source], "md")
    assert snapshots[0].state.value == "done"

    text_stream, json_stream = io.StringIO(), io.StringIO()
    text_sink = render.TextSink(text_stream, show_progress=True)
    json_sink = render.JsonSink(json_stream)
    for event in engine.events:
        text_sink(event)
        json_sink(event)

    text = text_stream.getvalue()
    assert "OK" in text and "note.txt" in text and "note.md" in text
    assert "Done: 1" in text
    assert text_sink.batch["done"] == 1
    assert text_sink.finished.is_set() and json_sink.finished.is_set()

    lines = [json.loads(line) for line in json_stream.getvalue().splitlines() if line.strip()]
    kinds = {line["event"] for line in lines}
    assert {"added", "state", "batch_done"} <= kinds
    progress = [line for line in lines if line["event"] == "progress"]
    assert progress and all(0.0 <= line["fraction"] <= 1.0 for line in progress)
    assert json_sink.batch["done"] == 1


def test_text_sink_reports_a_failure(engine, fake_converters, tmp_path) -> None:
    engine.registry.register(fake_converters.make("demo_text", ["txt"], "md"))
    source = tmp_path / "note.txt"
    source.write_text("merhaba", encoding="utf-8")
    engine.run([source], "md", options={"demo_text": {"fail_times": 3}})

    stream = io.StringIO()
    sink = render.TextSink(stream)
    for event in engine.events:
        sink(event)
    text = stream.getvalue()
    assert "FAIL" in text and "note.txt" in text
    assert "failed: 1" in text


def test_event_to_dict_is_json_safe(engine, fake_converters, tmp_path) -> None:
    engine.registry.register(fake_converters.make("demo_text", ["txt"], "md"))
    source = tmp_path / "note.txt"
    source.write_text("merhaba", encoding="utf-8")
    engine.run([source], "md")
    for event in engine.events:
        payload = render.event_to_dict(event)
        json.dumps(payload)          # must never raise
        assert payload["event"] == event.kind


# --------------------------------------------------------------------------- #
# Console encoding: redirected output is UTF-8, real consoles are left alone
# --------------------------------------------------------------------------- #

TURKISH = "Dönüştürücüler: çığ, şöyle, İstanbul → \U0001f600"     # arrow and emoji: not in cp1254


class _ConsoleWrapper(io.TextIOWrapper):
    """A cp1254 stream that claims to be an interactive console."""

    def isatty(self) -> bool:
        return True


def _cp1254_stream(cls=io.TextIOWrapper):
    return cls(io.BytesIO(), encoding="cp1254", errors="strict", newline="\n")


def _written(stream) -> bytes:
    stream.flush()
    return stream.buffer.getvalue()


def test_redirected_stream_is_switched_to_utf8(monkeypatch) -> None:
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    stream = _cp1254_stream()
    cli._harden_console(stream)
    assert stream.encoding.lower().replace("_", "-") == "utf-8"
    assert stream.errors == "replace"
    stream.write(TURKISH + "\n")
    assert _written(stream).decode("utf-8") == TURKISH + "\n"


def test_real_console_keeps_its_encoding(monkeypatch) -> None:
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    stream = _cp1254_stream(_ConsoleWrapper)
    cli._harden_console(stream)
    assert stream.encoding == "cp1254"
    assert stream.errors == "replace"
    stream.write("ş →\n")          # the arrow is not in cp1254: replaced, not raised
    assert _written(stream).decode("cp1254") == "ş ?\n"


def test_explicit_pythonioencoding_is_respected(monkeypatch) -> None:
    monkeypatch.setenv("PYTHONIOENCODING", "cp1254")
    stream = _cp1254_stream()
    cli._harden_console(stream)
    assert stream.encoding == "cp1254"
    assert stream.errors == "replace"


def test_harden_console_tolerates_missing_streams(monkeypatch) -> None:
    """The windowed build has ``sys.stdout is None``; neither that nor a StringIO may break it."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._harden_console()
    cli._harden_console(None, io.StringIO())


def test_redirected_doctor_output_is_utf8(context, monkeypatch) -> None:
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    out, err = _cp1254_stream(), _cp1254_stream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    assert cli.main(["--lang", "tr", "doctor"], context=context) == cli.EXIT_OK
    text = _written(out).decode("utf-8")
    assert "Klasörler" in text and "Dönüştürücüler" in text


def test_redirected_json_output_is_utf8(context, monkeypatch) -> None:
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    out = _cp1254_stream()
    monkeypatch.setattr(sys, "stdout", out)
    assert cli.main(["--lang", "tr", "doctor", "--json"], context=context) == cli.EXIT_OK
    data = json.loads(_written(out).decode("utf-8"))
    assert data["app"]["version"] == "2.1.0"


def test_piped_process_output_is_utf8() -> None:
    """A real child process whose stdout is a pipe (the ANSI code page by default) writes UTF-8."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    code = ("import sys; from offconv.cli.main import _harden_console; _harden_console(); "
            f"print({TURKISH!r}); print({TURKISH!r}, file=sys.stderr)")
    completed = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env,
                               timeout=120, check=False)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.decode("utf-8").strip() == TURKISH
    assert completed.stderr.decode("utf-8").strip() == TURKISH
