"""PowerPoint converter tests (DESIGN 5.1 / 9.5).

This is the workflow the application exists for: a folder of lecture decks turned into PDFs - slides,
6-up handouts or notes pages.  The Office tests build a seven-slide deck (one of them hidden, all of
them with speaker notes) so the page counts are unambiguous:

* slides            -> one page per exported slide (6 without the hidden one, 7 with it);
* handouts 6/page   -> ``ceil(slides / 6)`` pages;
* notes             -> one page per exported slide;
* a slide range     -> exactly the slides of the range;
* png               -> one file per exported slide.
"""
from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest

from offconv import log as applog
from offconv.converters.office_powerpoint import OfficePowerPointConverter, handout_pages
from offconv.core import naming
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.jobs import CancelToken
from offconv.core.registry import ConverterRegistry

SLIDES = 7
HIDDEN_SLIDE = 5          # 1-based; outside the 2-4 range used by the slide-range test
VISIBLE = SLIDES - 1


@pytest.fixture
def converter() -> OfficePowerPointConverter:
    return OfficePowerPointConverter()


def _capability(converter: OfficePowerPointConverter, source: str, target: str):
    cap = converter.capability_for(source, target)
    assert cap is not None, f"{source} -> {target} is not offered"
    return cap


# --------------------------------------------------------------------------- #
# Declaration (no Office needed)
# --------------------------------------------------------------------------- #

def test_the_presentation_family_reaches_every_designed_target(converter) -> None:
    for target in ("pdf", "xps", "ppt", "ppsx", "odp", "png", "jpg"):
        cap = _capability(converter, "pptx", target)
        assert cap.lane == "office.powerpoint" and cap.requires == ("office.powerpoint",)
        assert cap.fidelity is Fidelity.NATIVE and cap.priority == 10 and cap.timeout_s == 300
    for source in ("pptm", "ppsx", "ppsm", "potx", "ppt", "pps", "pot", "odp"):
        assert _capability(converter, source, "pdf") is not None
    assert converter.capability_for("pptx", "pptx") is None       # no identity conversion
    assert converter.capability_for("pptx", "mp4") is None        # video is v2.1


def test_images_are_one_to_many_and_the_pdf_edge_is_a_hub(converter) -> None:
    assert _capability(converter, "pptx", "png").arity is Arity.ONE_TO_MANY
    assert _capability(converter, "pptx", "jpg").arity is Arity.ONE_TO_MANY
    assert _capability(converter, "pptx", "png").hub is False      # 1:n edges may never be hubs
    assert _capability(converter, "pptx", "pdf").hub is True


def test_option_defaults_and_the_builtin_presets_validate(converter) -> None:
    values = converter.options.validate(converter.options.defaults(), strict=True)
    assert values["layout"] == "slides" and values["intent"] == "print"
    assert values["handout_slides"] == 6 and values["handout_order"] == "horizontal"
    assert values["hidden_slides"] is False and values["frame_slides"] is False
    for preset in ({"layout": "slides", "intent": "print", "hidden_slides": False},
                   {"layout": "handouts", "handout_slides": 6, "frame_slides": True,
                    "handout_order": "horizontal", "intent": "print"},
                   {"layout": "notes", "intent": "print"}):
        cleaned, problems = converter.options.check(preset)
        assert not problems, problems
        assert cleaned["layout"] == preset["layout"]


def test_handout_page_arithmetic() -> None:
    assert handout_pages(7, 6) == 2 and handout_pages(6, 6) == 1 and handout_pages(13, 6) == 3
    assert handout_pages(7, 2) == 4 and handout_pages(7, 1) == 7


def test_the_registry_prefers_powerpoint_for_decks(fake_backends) -> None:
    registry = ConverterRegistry(fake_backends)
    registry.load()
    for target in ("pdf", "png"):
        route = registry.resolve("pptx", target)
        assert [step.converter_id for step in route.steps] == ["office_powerpoint"]


def test_office_is_required_on_the_matching_lane(converter, app_settings, fake_backends, tmp_path) -> None:
    from offconv.core.errors import ConversionError

    ctx = ConvertContext(job_id="NOLANE", step_index=0, step_count=1, cancel=CancelToken(),
                         log=applog.job_logger("NOLANE"), tmpdir=tmp_path, settings=app_settings,
                         backends=fake_backends, planned_outputs=[tmp_path / "out.pdf"])
    with pytest.raises(ConversionError) as excinfo:
        converter.convert(ctx, [tmp_path / "deck.pptx"], "pdf", None, converter.options.defaults())
    assert excinfo.value.kind == "backend_missing"


# --------------------------------------------------------------------------- #
# Real PowerPoint (OFFCONV_TEST_OFFICE=1)
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def lecture_deck(tmp_path_factory, fixture_paths) -> Path:
    """A seven-slide deck with Turkish text, speaker notes and one hidden slide."""
    source = fixture_paths.get("sample.pptx")
    if source is None or not Path(source).is_file():
        pytest.skip("sample.pptx could not be generated on this machine")
    from pptx import Presentation

    presentation = Presentation(str(source))
    layout = presentation.slide_layouts[1]
    while len(presentation.slides) < SLIDES:
        number = len(presentation.slides) + 1
        slide = presentation.slides.add_slide(layout)
        slide.shapes.title.text = f"Ek slayt {number}"
        slide.placeholders[1].text_frame.text = f"Şablon içeriği {number}: şğüçöı"
    for index, slide in enumerate(presentation.slides, start=1):
        slide.notes_slide.notes_text_frame.text = f"Konuşmacı notu {index}: Türkçe açıklama"
    presentation.slides[HIDDEN_SLIDE - 1]._element.set("show", "0")
    out = tmp_path_factory.mktemp("decks") / "ders sunumu.pptx"
    presentation.save(str(out))
    return out


@pytest.fixture(scope="module")
def powerpoint_lane(tmp_path_factory):
    """One PowerPoint instance for the whole module (DESIGN 4.10 rule 4: reused by the batch)."""
    from offconv import paths
    from offconv.backends import office
    from offconv.core.lanes import StaLane
    from offconv.core.settings import AppSettings

    paths.set_override_root(tmp_path_factory.mktemp("appdata"))
    paths.ensure_dirs()
    settings = AppSettings(language="en")
    settings.minimize_office_windows = True
    lane = StaLane("office.powerpoint")
    holder = office.attach_lane(lane, "powerpoint", settings)
    try:
        yield lane, holder, settings
    finally:
        try:
            lane.shutdown(wait=True)
        finally:
            holder.force_kill()
            paths.set_override_root(None)


@pytest.fixture
def run_ppt(powerpoint_lane, tmp_path):
    """``run_ppt(converter, deck, target, opts) -> ConvertResult`` executed on the STA lane."""
    from offconv.backends import office
    from offconv.core.backends import BackendRegistry

    lane, holder, settings = powerpoint_lane
    backends = BackendRegistry(settings)
    counter = itertools.count(1)

    def _run(converter, source, target, opts=None, *, timeout=240):
        job_id = f"PPT{next(counter):03d}"
        tmpdir = tmp_path / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        outdir = tmp_path / "out" / job_id
        outdir.mkdir(parents=True, exist_ok=True)
        cap = converter.capability_for("pptx", target)
        assert cap is not None
        plan = None
        if cap.arity is Arity.ONE_TO_MANY:
            policy = naming.OutputPolicy(mode=naming.OutputMode.FIXED_DIR, base_dir=outdir)
            plan = naming.PlanContext(inputs=[Path(source)], source_format="pptx", target=target, op=None,
                                      arity=Arity.ONE_TO_MANY, policy=policy).default_plan()
            planned = list(plan.outputs)
        else:
            planned = [outdir / f"{Path(source).stem}.{target}"]
        ctx = ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                             log=applog.job_logger(job_id), tmpdir=tmpdir, settings=settings,
                             backends=backends, planned_outputs=planned, output_plan=plan,
                             office_provider=lane.hooks.provider, lane="office.powerpoint",
                             timeout_s=timeout)
        values = converter.options.validate(opts or {}, strict=True)
        return lane.run_now(lambda: converter.convert(ctx, [Path(source)], target, None, values),
                            timeout + 120)

    _run.lane = lane
    _run.holder = holder
    _run.office = office
    return _run


def _pdf_pages(path: Path) -> int:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        return doc.page_count
    finally:
        doc.close()


def _pdf_text(path: Path) -> str:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


@pytest.mark.office
def test_the_deck_exports_slides_one_page_each(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "pdf")
    out = Path(result.outputs[0])
    assert out.is_file()
    assert _pdf_pages(out) == VISIBLE, "hidden slides stay out of the default export"
    assert result.info["slides"] == SLIDES
    text = _pdf_text(out)
    assert "şğüçöı" in text and "Maddeler" in text


@pytest.mark.office
def test_hidden_slides_can_be_included(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "pdf", {"hidden_slides": True})
    assert _pdf_pages(Path(result.outputs[0])) == SLIDES


@pytest.mark.office
@pytest.mark.parametrize("per_page", [6, 2])
def test_handouts_pack_several_slides_per_page(converter, run_ppt, lecture_deck, per_page) -> None:
    result = run_ppt(converter, lecture_deck, "pdf",
                     {"layout": "handouts", "handout_slides": per_page, "hidden_slides": True,
                      "frame_slides": True, "handout_order": "horizontal"})
    out = Path(result.outputs[0])
    assert _pdf_pages(out) == math.ceil(SLIDES / per_page) == handout_pages(SLIDES, per_page)
    assert result.info["handout_slides"] == per_page


@pytest.mark.office
def test_handouts_leave_hidden_slides_out_by_default(converter, run_ppt, lecture_deck) -> None:
    """One slide per handout page makes the hidden-slide filter countable on the export path."""
    result = run_ppt(converter, lecture_deck, "pdf", {"layout": "handouts", "handout_slides": 1})
    assert _pdf_pages(Path(result.outputs[0])) == VISIBLE
    assert result.info["route_note"] == "powerpoint.fixed.pdf"


@pytest.mark.office
def test_the_plain_slide_export_uses_the_fast_path(converter, run_ppt, lecture_deck) -> None:
    """DESIGN 4.10: plain slides go through ``SaveAs(..., 32)``, anything else through the export."""
    plain = run_ppt(converter, lecture_deck, "pdf")
    assert plain.info["route_note"] == "powerpoint.saveas.pdf"
    framed = run_ppt(converter, lecture_deck, "pdf", {"frame_slides": True})
    assert framed.info["route_note"] == "powerpoint.fixed.pdf"
    assert _pdf_pages(Path(framed.outputs[0])) == VISIBLE


@pytest.mark.office
def test_the_outline_layout_exports_the_titles(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "pdf", {"layout": "outline"})
    out = Path(result.outputs[0])
    assert _pdf_pages(out) >= 1
    assert "Maddeler" in _pdf_text(out)


@pytest.mark.office
def test_notes_pages_carry_the_speaker_notes(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "pdf", {"layout": "notes", "hidden_slides": True})
    out = Path(result.outputs[0])
    assert _pdf_pages(out) == SLIDES
    assert "Konuşmacı notu" in _pdf_text(out)


@pytest.mark.office
def test_a_slide_range_exports_only_those_slides(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "pdf", {"pages": "2-4"})
    out = Path(result.outputs[0])
    assert _pdf_pages(out) == 3
    assert result.info["slide_range"] == "2-4"


def test_a_bad_slide_range_is_bad_page_range() -> None:
    from offconv.converters.office_powerpoint import _parse_slides
    from offconv.core.errors import ConversionError

    assert _parse_slides("2-4", SLIDES) == [2, 3, 4]
    with pytest.raises(ConversionError) as excinfo:
        _parse_slides("40-50", SLIDES)
    err = excinfo.value
    assert err.code == "bad_page_range" and err.kind == "input"
    assert err.extra == {"option": "pages", "value": "40-50"} and str(SLIDES) in err.hint


@pytest.mark.office
def test_an_impossible_slide_range_fails_cleanly(converter, run_ppt, lecture_deck) -> None:
    from offconv.core.errors import ConversionError

    with pytest.raises(ConversionError) as excinfo:
        run_ppt(converter, lecture_deck, "pdf", {"pages": "40-50"})
    assert excinfo.value.kind == "input"


@pytest.mark.office
def test_screen_intent_grayscale_and_frames_still_export(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "pdf",
                     {"intent": "screen", "color": "grayscale", "frame_slides": True,
                      "hidden_slides": True})
    assert _pdf_pages(Path(result.outputs[0])) == SLIDES


@pytest.mark.office
def test_one_png_per_slide(converter, run_ppt, lecture_deck) -> None:
    from PIL import Image

    result = run_ppt(converter, lecture_deck, "png", {"hidden_slides": True})
    assert len(result.outputs) == SLIDES
    for path in result.outputs:
        image = Image.open(str(path))
        try:
            assert image.width > 0 and image.height > 0 and image.format == "PNG"
        finally:
            image.close()
    assert result.info["exported"] == SLIDES


@pytest.mark.office
def test_png_export_skips_hidden_slides_and_says_so(converter, run_ppt, lecture_deck) -> None:
    result = run_ppt(converter, lecture_deck, "png")
    assert len(result.outputs) == VISIBLE
    assert "office.warn.hidden_slides_skipped" in result.warnings


@pytest.mark.office
def test_image_size_can_be_requested(converter, run_ppt, lecture_deck) -> None:
    from PIL import Image

    result = run_ppt(converter, lecture_deck, "jpg", {"pages": "1", "width": 800, "height": 600})
    assert len(result.outputs) == 1
    image = Image.open(str(result.outputs[0]))
    try:
        assert (image.width, image.height) == (800, 600)
    finally:
        image.close()


@pytest.mark.office
@pytest.mark.parametrize("target", ["ppsx", "odp", "ppt", "xps"])
def test_the_save_as_matrix(converter, run_ppt, lecture_deck, target) -> None:
    result = run_ppt(converter, lecture_deck, target)
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0 and out.suffix == f".{target}"


@pytest.mark.office
def test_the_instance_is_reused_and_gone_afterwards(converter, run_ppt, lecture_deck) -> None:
    office = run_ppt.office
    run_ppt(converter, lecture_deck, "pdf")
    first = run_ppt.holder.owned_pid
    run_ppt(converter, lecture_deck, "pdf", {"layout": "notes"})
    assert run_ppt.holder.owned_pid == first, "a batch must reuse one PowerPoint instance"
    if first is None:
        pytest.skip("PowerPoint was already running: this session attached instead of owning it")
    assert office.pid_alive(first)
    run_ppt.lane.run_now(run_ppt.holder.shutdown, 60)
    assert not office.pid_alive(first), "our PowerPoint process must be gone after the batch"
