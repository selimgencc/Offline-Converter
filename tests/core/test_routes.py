"""Route model tests (DESIGN 4.5): hubs, step/route properties, options schema, describe()."""
from __future__ import annotations

import dataclasses

import pytest

from offconv.core.converter import Arity, Capability, Fidelity
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.core.registry import ConverterRegistry
from offconv.core.routes import HUBS, MatrixRow, Route, Step, TargetInfo, make_route


def cap(target: str, sources=("docx",), **kw) -> Capability:
    return Capability(frozenset(sources), target, **kw)


def step(converter_id: str, source: str, target: str, **kw) -> Step:
    return Step(converter_id, cap(target, (source,), **kw), source, target)


# --------------------------------------------------------------------------- #
# Hubs
# --------------------------------------------------------------------------- #

def test_hubs_match_the_design_list() -> None:
    assert HUBS == ("pdf", "png", "html", "csv", "json", "wav", "cbz")


def test_hubs_are_known_formats() -> None:
    from offconv.core import formats as F

    assert all(F.is_known(h) for h in HUBS)


# --------------------------------------------------------------------------- #
# Step
# --------------------------------------------------------------------------- #

def test_step_exposes_op_and_lane() -> None:
    s = step("office_word", "docx", "pdf", op=None, lane="office.word")
    assert s.op is None
    assert s.lane == "office.word"
    assert step("pdf_ops", "pdf", "pdf", op="merge").op == "merge"


def test_step_is_hashable_and_frozen() -> None:
    s = step("images", "png", "jpg")
    assert {s, s} == {s}
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.source = "gif"  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# Route
# --------------------------------------------------------------------------- #

def test_single_step_route_properties() -> None:
    route = make_route([step("images", "png", "jpg")], [])
    assert route.source == "png"
    assert route.target == "jpg"
    assert route.op is None
    assert route.is_chain is False
    assert route.converter_ids == ("images",)
    assert route.available is True
    assert route.missing_backends == ()
    assert route.last is route.steps[-1]
    assert route.arity is Arity.ONE_TO_ONE


def test_chain_route_properties_and_fidelity_is_the_minimum() -> None:
    first = step("office_word", "docx", "pdf", fidelity=Fidelity.NATIVE, hub=True, requires=("office.word",))
    second = step("pdf_render", "pdf", "png", fidelity=Fidelity.GOOD, requires=("pymupdf",))
    route = make_route([first, second], [])
    assert route.is_chain is True
    assert route.source == "docx"
    assert route.target == "png"
    assert route.fidelity is Fidelity.GOOD
    assert route.converter_ids == ("office_word", "pdf_render")
    assert route.requires == ("office.word", "pymupdf")


def test_requires_is_deduplicated_in_route_order() -> None:
    first = step("a", "docx", "pdf", requires=("pymupdf", "office.word"), hub=True)
    second = step("b", "pdf", "png", requires=("pymupdf",))
    assert make_route([first, second], []).requires == ("pymupdf", "office.word")


def test_missing_backends_make_a_route_unavailable_and_are_deduplicated() -> None:
    route = make_route([step("a", "mkv", "mp3", requires=("ffmpeg",))], ["ffmpeg", "ffmpeg"])
    assert route.missing_backends == ("ffmpeg",)
    assert route.available is False


def test_route_arity_comes_from_the_last_step() -> None:
    first = step("a", "png", "pdf", hub=True)
    second = step("b", "pdf", "pdf", op="merge", arity=Arity.MANY_TO_ONE)
    assert make_route([first, second], []).arity is Arity.MANY_TO_ONE


def test_describe_names_every_hop() -> None:
    first = step("office_word", "docx", "pdf", hub=True)
    second = step("pdf_render", "pdf", "png", fidelity=Fidelity.GOOD)
    text = make_route([first, second], []).describe()
    assert text == "DOCX -> PDF (office_word, native) -> PNG (pdf_render, good)"


def test_describe_shows_the_op() -> None:
    route = make_route([step("pdf_ops", "pdf", "pdf", op="compress")], [])
    assert route.describe() == "PDF -> PDF [compress] (pdf_ops, native)"


def test_to_dict_is_json_friendly() -> None:
    route = make_route([step("a", "docx", "pdf", hub=True, requires=("office.word",)),
                        step("b", "pdf", "png")], ["office.word"])
    data = route.to_dict()
    assert [s["converter"] for s in data["steps"]] == ["a", "b"]
    assert data["steps"][0]["requires"] == ["office.word"]
    assert data["steps"][0]["lane"] == "cpu"
    assert data["missing_backends"] == ["office.word"]
    assert data["fidelity"] == "native"
    assert data["text"] == route.describe()


# --------------------------------------------------------------------------- #
# Options schema of a route
# --------------------------------------------------------------------------- #

def test_options_schema_is_the_last_step_schema(fake_converters, fake_backends) -> None:
    registry = ConverterRegistry(fake_backends)
    last = OptionsSchema([OptionSpec("dpi", "int", 150, "opt.dpi", min=1, max=1200)])
    registry.register(fake_converters.make("first", ["docx"], "pdf", hub=True))
    registry.register(fake_converters.make("second", ["pdf"], "png", options=last))
    route = make_route([step("first", "docx", "pdf", hub=True), step("second", "pdf", "png")], [])
    schema = route.options_schema(registry)
    assert schema.keys() == ("dpi",)


def test_options_schema_merges_the_chain_options_of_step_zero(fake_converters, fake_backends) -> None:
    registry = ConverterRegistry(fake_backends)
    chain = OptionsSchema([OptionSpec("pages", "pages", "", "opt.pages")])
    last = OptionsSchema([OptionSpec("dpi", "int", 150, "opt.dpi", min=1, max=1200)])
    registry.register(fake_converters.make("first", ["docx"], "pdf", hub=True, chain_options=chain))
    registry.register(fake_converters.make("second", ["pdf"], "png", options=last))
    route = make_route([step("first", "docx", "pdf", hub=True), step("second", "pdf", "png")], [])
    assert set(route.options_schema(registry).keys()) == {"dpi", "pages"}
    # a single-step route never picks up chain options
    single = make_route([step("second", "pdf", "png")], [])
    assert single.options_schema(registry).keys() == ("dpi",)


# --------------------------------------------------------------------------- #
# TargetInfo / MatrixRow
# --------------------------------------------------------------------------- #

def test_target_info_key() -> None:
    route = make_route([step("pdf_ops", "pdf", "pdf", op="compress")], [])
    info = TargetInfo("pdf", "compress", route, True, Fidelity.NATIVE, (), "PDF")
    assert info.key == ("pdf", "compress")


def test_matrix_row_fields() -> None:
    route = make_route([step("images", "png", "jpg")], [])
    row = MatrixRow("png", "jpg", None, "images", Fidelity.NATIVE, ("pillow",), True, False, route.describe())
    assert row.source == "png" and row.target == "jpg" and row.chain is False
    assert row.route_text == "PNG -> JPG (images, native)"


def test_route_is_frozen() -> None:
    route: Route = make_route([step("images", "png", "jpg")], [])
    with pytest.raises(dataclasses.FrozenInstanceError):
        route.steps = ()  # type: ignore[misc]
