"""CLI tests (DESIGN 7 and 9.6): doctor / formats / resolve, exit codes and the renderers."""
from __future__ import annotations

import io
import json
import subprocess
import sys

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


NOT_IMPLEMENTED = [
    ["convert", "a.txt", "--to", "pdf"],
    ["presets", "list"],
    ["history"],
    ["pdf", "to-text", "a.pdf"],
    ["shell", "install", "--all", "--dry-run"],
    ["self-test", "--quick"],
    ["gui"],
]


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


def run(argv, context=None) -> int:
    return cli.main(["--lang", "en", *argv], context=context)


# --------------------------------------------------------------------------- #
# Parser basics
# --------------------------------------------------------------------------- #

def test_help_exits_zero(capsys) -> None:
    assert cli.main(["--help"]) == cli.EXIT_OK
    assert "usage" in capsys.readouterr().out.lower()


def test_version(capsys) -> None:
    assert cli.main(["--version"]) == cli.EXIT_OK
    assert "2.0.0" in capsys.readouterr().out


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


@pytest.mark.parametrize("argv", NOT_IMPLEMENTED)
def test_the_later_subcommands_exit_with_the_usage_code(argv, context, capsys) -> None:
    assert run(argv, context) == cli.EXIT_USAGE
    assert "not implemented" in capsys.readouterr().err.lower()


def test_convert_accepts_the_full_flag_set() -> None:
    """The skeleton must already parse every Section 7 flag so scripts keep working."""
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
    assert "Offline Converter 2.0.0" in out
    assert "Folders" in out and "Backends" in out and "Converters" in out
    for backend_id in ("ffmpeg", "pymupdf", "office.word", "bsdtar"):
        assert backend_id in out
    assert "demo_text" in out


def test_doctor_json(context, capsys) -> None:
    assert run(["doctor", "--json"], context) == cli.EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["app"]["version"] == "2.0.0"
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
    assert "2.0.0" in completed.stdout


def test_console_script_points_at_main() -> None:
    from importlib.metadata import entry_points

    scripts = {ep.name: ep.value for ep in entry_points(group="console_scripts")}
    assert scripts.get("offconv") == "offconv.cli.main:main"


def test_the_cli_package_does_not_shadow_the_main_module() -> None:
    """``offconv.cli.main`` must resolve to the module the console script points at."""
    import types

    from offconv import cli as cli_package

    assert isinstance(cli_package.main, types.ModuleType)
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
