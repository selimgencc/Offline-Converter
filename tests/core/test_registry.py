"""Registry and route resolution tests (DESIGN 4.5 / 9.2).

The real converters do not exist yet, so the resolution rules are exercised with synthetic
converters registered into a fresh :class:`ConverterRegistry`.  Everything that can be checked
generically (unique ids, known formats, valid option defaults) is also asserted against the
registry produced by ``load()`` so it keeps holding once the real converters land.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from offconv.core import formats as F
from offconv.core.converter import Arity, Capability, Fidelity
from offconv.core.formats import FOLDER
from offconv.core.history import History
from offconv.core.jobs import Job, JobState, new_job_id
from offconv.core.naming import OutputPolicy
from offconv.core.options import OptionSpec, OptionsSchema
from offconv.core.registry import (
    CATEGORY_DEFAULTS,
    FORMAT_DEFAULTS,
    ConverterRegistry,
    RegistryError,
    default_target,
)
from offconv.core.routes import HUBS


@pytest.fixture
def registry(fake_backends) -> ConverterRegistry:
    return ConverterRegistry(fake_backends)


def add(registry, factory, converter_id, sources, target, **kw):
    return registry.register(factory.make(converter_id, sources, target, **kw))


def keys(infos) -> list[tuple[str, str | None]]:
    return [i.key for i in infos]


def done_snapshot(source: str, target: str, op: str | None = None):
    """A DONE snapshot good enough for ``History.add`` (bumps ``target_counts``)."""
    job = Job(id=new_job_id(), inputs=[Path(f"sample.{source}")], source_format=source,
              category=F.category_of(source), target=target, op=op, route=None,  # type: ignore[arg-type]
              options={}, output_policy=OutputPolicy(), preset_id=None, planned_outputs=[])
    job.state = JobState.DONE
    job.queued_at = 1.0
    job.started_at = 1.0
    job.finished_at = 2.0
    return job.snapshot()


# --------------------------------------------------------------------------- #
# Registration rules
# --------------------------------------------------------------------------- #

def test_duplicate_converter_ids_are_rejected(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    with pytest.raises(RegistryError, match="duplicate converter id"):
        add(registry, fake_converters, "images", ["gif"], "png")


def test_unknown_source_format_is_rejected(registry, fake_converters) -> None:
    with pytest.raises(RegistryError, match="unknown source format"):
        add(registry, fake_converters, "bad", ["not-a-format"], "png")


def test_unknown_target_format_is_rejected(registry, fake_converters) -> None:
    with pytest.raises(RegistryError, match="unknown target format"):
        add(registry, fake_converters, "bad", ["png"], "not-a-format")


def test_one_to_many_edge_cannot_be_a_hub(registry, fake_converters) -> None:
    with pytest.raises(RegistryError, match="ONE_TO_MANY edge cannot be a hub"):
        add(registry, fake_converters, "bad", ["pdf"], "png", arity=Arity.ONE_TO_MANY, hub=True)


def test_option_defaults_must_validate_against_their_own_schema(registry, fake_converters) -> None:
    broken = OptionsSchema([OptionSpec("quality", "int", 500, "opt.quality", min=1, max=100)])
    with pytest.raises(RegistryError, match="invalid option defaults"):
        add(registry, fake_converters, "bad", ["png"], "jpg", options=broken)


def test_chain_option_defaults_must_validate_too(registry, fake_converters) -> None:
    broken = OptionsSchema([OptionSpec("mode", "choice", "nope", "opt.mode",
                                       choices=(("crf", "opt.mode.crf"), ("bitrate", "opt.mode.bitrate")))])
    with pytest.raises(RegistryError, match="invalid option defaults"):
        add(registry, fake_converters, "bad", ["png"], "jpg", chain_options=broken)


def test_registered_converters_are_reachable(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png", "gif"], "jpg")
    assert registry.has("images") is True
    assert registry.ids() == ("images",)
    assert registry.get("images").id == "images"
    assert set(registry.sources()) == {"png", "gif"}
    assert [cid for cid, _cap in registry.edges_from("png")] == ["images"]
    assert len(registry.capabilities()) == 1


def test_unregister_removes_every_edge(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    registry.unregister("images")
    assert registry.has("images") is False
    assert registry.sources() == ()
    assert registry.resolve("png", "jpg") is None


# --------------------------------------------------------------------------- #
# Structural invariants that must hold for the real registry as well
# --------------------------------------------------------------------------- #

def test_loaded_registry_invariants(fake_backends) -> None:
    """Ids unique, every capability format known, every option default valid (DESIGN 9.2)."""
    registry = ConverterRegistry(fake_backends)
    registry.load()   # ``register`` raises on a duplicate id / unknown format / bad default
    ids = [c.id for c in registry.converters()]
    assert len(ids) == len(set(ids))
    for cid, cap in registry.capabilities():
        assert cap.sources, f"{cid}: capability without sources"
        for src in cap.sources:
            assert F.is_known(src), f"{cid}: unknown source {src}"
        assert F.is_known(cap.target), f"{cid}: unknown target {cap.target}"
        assert not (cap.arity is Arity.ONE_TO_MANY and cap.hub), f"{cid}: 1:n edge marked hub"
    for converter in registry.converters():
        converter.options.validate(converter.options.defaults(), strict=True)
        converter.chain_options.validate(converter.chain_options.defaults(), strict=True)


def test_every_hub_edge_targets_a_hub_format(registry, fake_converters) -> None:
    """A hub edge only helps when its target is one of ``HUBS`` (chain step 1 looks there)."""
    add(registry, fake_converters, "text_markup", ["md"], "html", hub=True)
    for _cid, cap in registry.capabilities():
        if cap.hub:
            assert cap.target in HUBS


# --------------------------------------------------------------------------- #
# resolve(): direct edges
# --------------------------------------------------------------------------- #

def test_direct_edge_is_returned_as_a_single_step(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    route = registry.resolve("png", "jpg")
    assert route is not None
    assert len(route.steps) == 1
    assert route.converter_ids == ("images",)
    assert route.available is True


def test_resolve_is_case_insensitive(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    assert registry.resolve("PNG", "JPG") is not None


def test_higher_fidelity_wins_among_direct_edges(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", fidelity=Fidelity.NATIVE)
    add(registry, fake_converters, "office_mupdf", ["docx"], "pdf", fidelity=Fidelity.BASIC)
    assert registry.resolve("docx", "pdf").converter_ids == ("office_word",)


def test_priority_breaks_a_fidelity_tie(registry, fake_converters) -> None:
    add(registry, fake_converters, "low", ["docx"], "pdf", fidelity=Fidelity.GOOD, priority=1)
    add(registry, fake_converters, "high", ["docx"], "pdf", fidelity=Fidelity.GOOD, priority=5)
    assert registry.resolve("docx", "pdf").converter_ids == ("high",)


def test_direct_route_beats_a_chain(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png")
    add(registry, fake_converters, "direct", ["docx"], "png", fidelity=Fidelity.BASIC)
    route = registry.resolve("docx", "png")
    assert route.converter_ids == ("direct",)
    assert route.is_chain is False


def test_unknown_target_has_no_route(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    assert registry.resolve("png", "mp4") is None
    assert registry.resolve("mp4", "png") is None


# --------------------------------------------------------------------------- #
# resolve(): ops
# --------------------------------------------------------------------------- #

def test_an_op_only_matches_a_direct_edge_with_the_same_op(registry, fake_converters) -> None:
    add(registry, fake_converters, "pdf_ops", ["pdf"], "pdf", op="compress")
    route = registry.resolve("pdf", "pdf", op="compress")
    assert route is not None and route.op == "compress"
    assert registry.resolve("pdf", "pdf", op="protect") is None


def test_ops_are_never_chained(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_ops", ["pdf"], "pdf", op="compress")
    assert registry.resolve("docx", "pdf", op="compress") is None


def test_same_format_without_op_resolves_to_reencode(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["jpg"], "jpg", op="reencode")
    route = registry.resolve("jpg", "jpg")
    assert route is not None
    assert route.op == "reencode"


def test_same_format_without_a_reencode_edge_stays_unresolved(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["jpg"], "png")
    assert registry.resolve("jpg", "jpg") is None


# --------------------------------------------------------------------------- #
# resolve(): chains
# --------------------------------------------------------------------------- #

def test_chain_uses_a_hub_first_step_and_two_steps_at_most(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png")
    route = registry.resolve("docx", "png")
    assert route is not None
    assert len(route.steps) == 2
    assert route.converter_ids == ("office_word", "pdf_render")
    assert route.steps[0].capability.hub is True
    assert route.steps[0].target in HUBS


def test_a_non_hub_first_step_never_starts_a_chain(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=False)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png")
    assert registry.resolve("docx", "png") is None


def test_three_hops_are_never_resolved(registry, fake_converters) -> None:
    add(registry, fake_converters, "a", ["docx"], "html", hub=True)
    add(registry, fake_converters, "b", ["html"], "pdf", hub=True)
    add(registry, fake_converters, "c", ["pdf"], "png")
    assert registry.resolve("docx", "png") is None
    assert len(registry.resolve("docx", "pdf").steps) == 2


def test_chain_fidelity_is_the_minimum_of_its_steps(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True, fidelity=Fidelity.BASIC)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png", fidelity=Fidelity.NATIVE)
    assert registry.resolve("docx", "png").fidelity is Fidelity.BASIC


def test_hub_order_breaks_a_chain_tie(registry, fake_converters) -> None:
    """``pdf`` comes before ``png`` in ``HUBS`` so it wins an otherwise equal race."""
    add(registry, fake_converters, "to_pdf", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "to_png", ["docx"], "png", hub=True)
    add(registry, fake_converters, "pdf_md", ["pdf"], "md")
    add(registry, fake_converters, "png_md", ["png"], "md")
    assert registry.resolve("docx", "md").converter_ids == ("to_pdf", "pdf_md")


def test_higher_chain_fidelity_beats_the_hub_order(registry, fake_converters) -> None:
    add(registry, fake_converters, "to_pdf", ["docx"], "pdf", hub=True, fidelity=Fidelity.BASIC)
    add(registry, fake_converters, "to_png", ["docx"], "png", hub=True, fidelity=Fidelity.NATIVE)
    add(registry, fake_converters, "pdf_md", ["pdf"], "md", fidelity=Fidelity.BASIC)
    add(registry, fake_converters, "png_md", ["png"], "md", fidelity=Fidelity.NATIVE)
    assert registry.resolve("docx", "md").converter_ids == ("to_png", "png_md")


def test_a_many_to_one_edge_never_starts_a_chain(registry, fake_converters) -> None:
    """A n:1 edge may finish a chain but never start one (DESIGN 9.2)."""
    add(registry, fake_converters, "merge_to_pdf", ["docx"], "pdf", hub=True, arity=Arity.MANY_TO_ONE)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png")
    assert registry.resolve("docx", "png") is None


def test_a_many_to_one_edge_may_close_a_chain(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_png", ["pdf"], "png", arity=Arity.MANY_TO_ONE)
    route = registry.resolve("docx", "png")
    assert route.converter_ids == ("office_word", "pdf_png")
    assert route.steps[0].capability.arity is Arity.ONE_TO_ONE
    assert route.arity is Arity.MANY_TO_ONE


def test_one_to_many_edges_may_close_a_chain(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png", arity=Arity.ONE_TO_MANY)
    route = registry.resolve("docx", "png")
    assert route.arity is Arity.ONE_TO_MANY


# --------------------------------------------------------------------------- #
# Availability
# --------------------------------------------------------------------------- #

def test_an_unavailable_backend_excludes_the_route(registry, fake_converters, fake_backends) -> None:
    add(registry, fake_converters, "media_video", ["mkv"], "mp4", requires=("ffmpeg",))
    assert registry.resolve("mkv", "mp4") is not None
    fake_backends.force("ffmpeg", False)
    assert registry.resolve("mkv", "mp4") is None


def test_include_unavailable_explains_why(registry, fake_converters, fake_backends) -> None:
    add(registry, fake_converters, "media_video", ["mkv"], "mp4", requires=("ffmpeg",))
    fake_backends.force("ffmpeg", False)
    route = registry.resolve("mkv", "mp4", include_unavailable=True)
    assert route is not None
    assert route.available is False
    assert route.missing_backends == ("ffmpeg",)


def test_an_available_alternative_wins_over_a_better_unavailable_one(registry, fake_converters,
                                                                    fake_backends) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", fidelity=Fidelity.NATIVE,
        requires=("office.word",))
    add(registry, fake_converters, "office_mupdf", ["docx"], "pdf", fidelity=Fidelity.BASIC,
        requires=("pymupdf",))
    fake_backends.force("office.word", False)
    route = registry.resolve("docx", "pdf")
    assert route.converter_ids == ("office_mupdf",)
    assert route.fidelity is Fidelity.BASIC
    assert route.available is True


def test_include_unavailable_collects_the_missing_backends_of_a_chain(registry, fake_converters,
                                                                     fake_backends) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True, requires=("office.word",))
    add(registry, fake_converters, "pdf_render", ["pdf"], "png", requires=("pymupdf",))
    fake_backends.force("office.word", False)
    fake_backends.force("pymupdf", False)
    route = registry.resolve("docx", "png", include_unavailable=True)
    assert route.missing_backends == ("office.word", "pymupdf")
    assert route.available is False


# --------------------------------------------------------------------------- #
# targets_for / common_targets
# --------------------------------------------------------------------------- #

def test_targets_for_lists_direct_and_chained_targets(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png")
    add(registry, fake_converters, "pdf_ops", ["pdf"], "pdf", op="compress")
    infos = registry.targets_for("docx")
    assert ("pdf", None) in keys(infos)
    assert ("png", None) in keys(infos)
    # ops of the hub format are not offered on the source format
    assert ("pdf", "compress") not in keys(infos)


def test_targets_for_never_lists_the_source_itself_without_an_op(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg", hub=False)
    add(registry, fake_converters, "back", ["jpg"], "png")
    assert ("png", None) not in keys(registry.targets_for("png"))


def test_targets_for_keeps_unavailable_entries_with_their_reason(registry, fake_converters,
                                                                 fake_backends) -> None:
    add(registry, fake_converters, "media_video", ["mkv"], "mp4", requires=("ffmpeg",))
    fake_backends.force("ffmpeg", False)
    infos = registry.targets_for("mkv")
    assert keys(infos) == [("mp4", None)]
    assert infos[0].available is False
    assert infos[0].missing_backends == ("ffmpeg",)


def test_targets_are_sorted_available_first(registry, fake_converters, fake_backends) -> None:
    add(registry, fake_converters, "media_video", ["mkv"], "mp4", requires=("ffmpeg",))
    add(registry, fake_converters, "still", ["mkv"], "png")
    fake_backends.force("ffmpeg", False)
    infos = registry.targets_for("mkv")
    assert [i.available for i in infos] == [True, False]


def test_common_targets_is_the_intersection(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    add(registry, fake_converters, "img_pdf", ["png"], "pdf")
    add(registry, fake_converters, "office_word", ["docx"], "pdf")
    add(registry, fake_converters, "doc_txt", ["docx"], "txt")
    assert keys(registry.common_targets(["png", "docx"])) == [("pdf", None)]
    assert keys(registry.common_targets(["png"])) == keys(registry.targets_for("png"))
    assert registry.common_targets([]) == []


def test_common_targets_downgrades_availability_and_fidelity(registry, fake_converters,
                                                             fake_backends) -> None:
    add(registry, fake_converters, "images", ["png"], "pdf", fidelity=Fidelity.NATIVE)
    add(registry, fake_converters, "office_word", ["docx"], "pdf", fidelity=Fidelity.BASIC,
        requires=("office.word",))
    fake_backends.force("office.word", False)
    infos = registry.common_targets(["png", "docx"])
    assert keys(infos) == [("pdf", None)]
    assert infos[0].available is False
    assert infos[0].fidelity is Fidelity.BASIC
    assert infos[0].missing_backends == ("office.word",)


def test_common_targets_of_an_incompatible_group_is_empty(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    add(registry, fake_converters, "media_audio", ["mp3"], "wav")
    assert registry.common_targets(["png", "mp3"]) == []


# --------------------------------------------------------------------------- #
# default_target / suggest
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("source", "expected"), [
    ("docx", ("pdf", None)),
    ("pptx", ("pdf", None)),
    ("xlsx", ("csv", None)),
    ("pdf", ("pdf", "compress")),
    ("epub", ("pdf", None)),
    ("heic", ("jpg", None)),
    ("jpg", ("png", None)),
    ("mp3", ("m4a", None)),
    ("wav", ("mp3", None)),
    ("mp4", ("mp4", "compress")),
    ("mkv", ("mp4", None)),
    ("srt", ("vtt", None)),
    ("vtt", ("srt", None)),
    ("csv", ("xlsx", None)),
    ("json", ("yaml", None)),
    ("yaml", ("json", None)),
    ("zip", (FOLDER, "extract")),
    ("ttf", ("woff2", None)),
    ("woff2", ("ttf", None)),
])
def test_default_target_table(source: str, expected: tuple[str, str | None]) -> None:
    assert default_target(source) == expected


def test_default_target_of_an_unknown_format_is_pdf() -> None:
    assert default_target("not-a-format") == ("pdf", None)


def test_every_default_target_is_a_known_format() -> None:
    for target, _op in list(CATEGORY_DEFAULTS.values()) + list(FORMAT_DEFAULTS.values()):
        assert F.is_known(target), target


def test_suggest_starts_with_the_category_default(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["jpg"], "png")
    add(registry, fake_converters, "img_webp", ["jpg"], "webp")
    assert keys(registry.suggest("jpg", None))[0] == ("png", None)


def test_suggest_puts_history_favourites_after_the_default(registry, fake_converters, tmp_path) -> None:
    add(registry, fake_converters, "images", ["jpg"], "png")
    add(registry, fake_converters, "img_webp", ["jpg"], "webp")
    add(registry, fake_converters, "img_pdf", ["jpg"], "pdf")
    history = History(tmp_path / "history.db")
    try:
        for _ in range(3):
            history.add(done_snapshot("jpg", "webp"))
        history.add(done_snapshot("jpg", "pdf"))
        assert history.top_targets("jpg", 4) == [("webp", None, 3), ("pdf", None, 1)]
        assert keys(registry.suggest("jpg", history)) == [("png", None), ("webp", None), ("pdf", None)]
    finally:
        history.close()


def test_suggest_never_offers_an_unavailable_target(registry, fake_converters, fake_backends,
                                                    tmp_path) -> None:
    add(registry, fake_converters, "images", ["jpg"], "png")
    add(registry, fake_converters, "img_webp", ["jpg"], "webp", requires=("pillow_jxl",))
    fake_backends.force("pillow_jxl", False)
    history = History(tmp_path / "history.db")
    try:
        history.add(done_snapshot("jpg", "webp"))
        assert keys(registry.suggest("jpg", history)) == [("png", None)]
    finally:
        history.close()


def test_suggest_returns_at_most_four_entries(registry, fake_converters) -> None:
    add(registry, fake_converters, "images", ["png"], "jpg")
    add(registry, fake_converters, "a", ["png"], "webp")
    add(registry, fake_converters, "b", ["png"], "pdf")
    add(registry, fake_converters, "c", ["png"], "bmp")
    add(registry, fake_converters, "d", ["png"], "tiff")
    assert len(registry.suggest("png", None)) <= 4


def test_suggest_offers_merge_for_a_group_of_pdfs(registry, fake_converters) -> None:
    add(registry, fake_converters, "pdf_ops", ["pdf"], "pdf", op="compress")
    add(registry, fake_converters, "pdf_merge", ["pdf"], "pdf", op="merge", arity=Arity.MANY_TO_ONE)
    assert keys(registry.suggest("pdf", None, count=1)) == [("pdf", "compress")]
    assert keys(registry.suggest("pdf", None, count=2))[:2] == [("pdf", "compress"), ("pdf", "merge")]


def test_suggest_survives_a_broken_history(registry, fake_converters) -> None:
    class Broken:
        def top_targets(self, source_format, n):
            raise RuntimeError("database is locked")

    add(registry, fake_converters, "images", ["jpg"], "png")
    assert keys(registry.suggest("jpg", Broken())) == [("png", None)]


# --------------------------------------------------------------------------- #
# matrix()
# --------------------------------------------------------------------------- #

def test_matrix_has_one_row_per_reachable_pair(registry, fake_converters) -> None:
    add(registry, fake_converters, "office_word", ["docx"], "pdf", hub=True)
    add(registry, fake_converters, "pdf_render", ["pdf"], "png")
    rows = registry.matrix()
    pairs = {(r.source, r.target, r.op) for r in rows}
    assert ("docx", "pdf", None) in pairs
    assert ("docx", "png", None) in pairs
    assert ("pdf", "png", None) in pairs
    chained = next(r for r in rows if r.source == "docx" and r.target == "png")
    assert chained.chain is True
    assert chained.converter_id == "pdf_render"
    assert "->" in chained.route_text


def test_matrix_marks_unavailable_rows(registry, fake_converters, fake_backends) -> None:
    add(registry, fake_converters, "media_video", ["mkv"], "mp4", requires=("ffmpeg",))
    fake_backends.force("ffmpeg", False)
    row = registry.matrix()[0]
    assert row.available is False
    assert row.requires == ("ffmpeg",)


def test_capability_lane_must_be_known() -> None:
    with pytest.raises(ValueError, match="unknown lane"):
        Capability(frozenset({"png"}), "jpg", lane="gpu")
