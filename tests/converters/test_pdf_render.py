"""Tests for the ``pdf_render`` converter (DESIGN 5.2 "Render", test plan 9.3).

The sample PDF is three A4 pages (595 x 842 pt), so every DPI assertion is exact:
150 dpi -> 1240 x 1755 px, 72 dpi -> 595 x 842 px.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from offconv.converters.pdf_render import MULTIPAGE_OP, PdfRenderConverter
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.errors import Cancelled, ConversionError
from offconv.core.jobs import CancelToken
from offconv.core.naming import OutputMode, OutputPlan, OutputPolicy

CONVERTER = PdfRenderConverter()
PASSWORD = "test123"          # sample_encrypted.pdf
A4_AT_150 = (1240, 1755)
A4_AT_72 = (595, 842)


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(final, arity=...)`` -> :class:`ConvertContext`."""
    from offconv import log as applog

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, arity: Arity = Arity.ONE_TO_MANY, extension: str = ".png",
              stem: str = "sample", cancel: CancelToken | None = None,
              job_id: str = "PDFRND01") -> ConvertContext:
        final = Path(final)
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        plan = None
        if arity is Arity.ONE_TO_MANY:
            plan = OutputPlan((final,), Arity.ONE_TO_MANY, directory=final,
                              file_template="{stem}_{index:03d}", extension=extension,
                              fields={"stem": stem})
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress          # type: ignore[attr-defined]
    return _make


@pytest.fixture
def render(make_ctx, tmp_path):
    """``render(source, target, **options)`` -> list of produced files."""
    def _render(source: Path, target: str = "png", *, op: str | None = None,
                cancel: CancelToken | None = None, **options):
        extension = ".tiff" if target == "tiff" else f".{target}"
        arity = Arity.ONE_TO_ONE if op == MULTIPAGE_OP else Arity.ONE_TO_MANY
        final = tmp_path / (f"out{extension}" if arity is Arity.ONE_TO_ONE else f"pages_{target}")
        ctx = make_ctx(final, arity=arity, extension=extension, cancel=cancel)
        values = CONVERTER.options.validate(options, strict=True)
        return CONVERTER.convert(ctx, [Path(source)], target, op, values).outputs

    return _render


# --------------------------------------------------------------------------- #
# Capabilities and options
# --------------------------------------------------------------------------- #

def test_capabilities_cover_the_render_row_of_the_design() -> None:
    edges = {(cap.target, cap.op): cap for cap in CONVERTER.capabilities}
    for target in ("png", "jpg", "webp", "tiff", "bmp", "svg"):
        assert (target, None) in edges, target
        assert edges[(target, None)].arity is Arity.ONE_TO_MANY
    multipage = edges[("tiff", MULTIPAGE_OP)]
    assert multipage.arity is Arity.ONE_TO_ONE
    for cap in CONVERTER.capabilities:
        assert cap.sources == frozenset({"pdf"}) and cap.fidelity is Fidelity.NATIVE
        assert cap.lane == "cpu" and not cap.hub and cap.label.startswith("pdf.label.")
        assert "pymupdf" in cap.requires


def test_option_defaults_follow_the_shared_vocabulary() -> None:
    defaults = CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)
    assert defaults["dpi"] == 150 and defaults["quality"] == 85
    assert defaults["grayscale"] is False and defaults["alpha"] is False
    spec = CONVERTER.options.get("dpi")
    assert spec is not None and spec.min == 72 and spec.max == 600


# --------------------------------------------------------------------------- #
# Raster targets
# --------------------------------------------------------------------------- #

def test_png_writes_one_numbered_file_per_page_at_the_wanted_dpi(fixture, render) -> None:
    outputs = render(fixture("sample.pdf"), "png", dpi=150)
    assert [p.name for p in outputs] == ["sample_001.png", "sample_002.png", "sample_003.png"]
    for path in outputs:
        with Image.open(path) as image:
            assert image.format == "PNG"
            assert image.size == A4_AT_150
            assert image.mode == "RGB"


def test_the_dpi_option_changes_the_pixel_size(fixture, render) -> None:
    outputs = render(fixture("sample.pdf"), "png", dpi=72, pages="1")
    with Image.open(outputs[0]) as image:
        assert image.size == A4_AT_72


def test_the_page_range_limits_the_rendered_pages(fixture, render) -> None:
    outputs = render(fixture("sample.pdf"), "png", dpi=72, pages="2-3")
    assert len(outputs) == 2
    assert [p.name for p in outputs] == ["sample_001.png", "sample_002.png"]


def test_grayscale_renders_a_single_channel_image(fixture, render) -> None:
    outputs = render(fixture("sample.pdf"), "png", dpi=72, grayscale=True, pages="1")
    with Image.open(outputs[0]) as image:
        assert image.mode == "L"


def test_alpha_is_kept_for_png_and_dropped_for_jpg(fixture, render) -> None:
    png = render(fixture("sample.pdf"), "png", dpi=72, alpha=True, pages="1")
    with Image.open(png[0]) as image:
        assert image.mode == "RGBA"
    jpg = render(fixture("sample.pdf"), "jpg", dpi=72, alpha=True, pages="1")
    with Image.open(jpg[0]) as image:
        assert image.mode == "RGB" and image.format == "JPEG"


@pytest.mark.parametrize(("target", "pil_format"), [("jpg", "JPEG"), ("webp", "WEBP"),
                                                    ("bmp", "BMP"), ("tiff", "TIFF")])
def test_every_raster_target_is_written_in_its_own_format(fixture, render, target, pil_format) -> None:
    outputs = render(fixture("sample.pdf"), target, dpi=72)
    assert len(outputs) == 3
    for path in outputs:
        assert path.stat().st_size > 0
        with Image.open(path) as image:
            assert image.format == pil_format
            assert image.size == A4_AT_72


def test_a_lower_jpeg_quality_makes_a_smaller_file(fixture, render, tmp_path) -> None:
    good = render(fixture("sample.pdf"), "jpg", dpi=100, quality=95, pages="1")[0].stat().st_size
    small = render(fixture("sample.pdf"), "jpg", dpi=100, quality=20, pages="1")[0].stat().st_size
    assert small < good


def test_multipage_tiff_is_a_single_file_with_every_page(fixture, render) -> None:
    outputs = render(fixture("sample.pdf"), "tiff", op=MULTIPAGE_OP, dpi=72)
    assert len(outputs) == 1
    with Image.open(outputs[0]) as image:
        assert image.format == "TIFF"
        assert image.n_frames == 3
        assert image.size == A4_AT_72


# --------------------------------------------------------------------------- #
# SVG
# --------------------------------------------------------------------------- #

def test_svg_writes_one_vector_file_per_page(fixture, render) -> None:
    outputs = render(fixture("sample.pdf"), "svg")
    assert [p.name for p in outputs] == ["sample_001.svg", "sample_002.svg", "sample_003.svg"]
    body = outputs[0].read_text(encoding="utf-8")
    assert body.startswith("<svg") and "</svg>" in body
    assert 'width="595' in body and 'height="842' in body


# --------------------------------------------------------------------------- #
# Encrypted input, cancellation and progress
# --------------------------------------------------------------------------- #

def test_an_encrypted_pdf_needs_its_password(fixture, render) -> None:
    with pytest.raises(ConversionError) as excinfo:
        render(fixture("sample_encrypted.pdf"), "png", dpi=72, pages="1")
    assert excinfo.value.code == "pdf_encrypted"

    outputs = render(fixture("sample_encrypted.pdf"), "png", dpi=72, pages="1", password=PASSWORD)
    with Image.open(outputs[0]) as image:
        assert image.size == A4_AT_72


def test_preflight_warns_when_the_password_is_missing(fixture) -> None:
    assert CONVERTER.preflight([fixture("sample_encrypted.pdf")], "png", None, {}) == [
        "pdf.warn.encrypted_input"]


def test_rendering_stops_on_cancel(fixture, render) -> None:
    cancel = CancelToken()
    cancel.trip("cancel")
    with pytest.raises(Cancelled):
        render(fixture("sample.pdf"), "png", dpi=72, cancel=cancel)


def test_progress_walks_from_zero_to_one(fixture, render, make_ctx) -> None:
    render(fixture("sample.pdf"), "png", dpi=72)
    reports = [fraction for fraction, _message in make_ctx.progress if fraction is not None]
    assert reports[0] == pytest.approx(0.0) and reports[-1] == pytest.approx(1.0)
    assert reports == sorted(reports)
    assert any("2" in message for _fraction, message in make_ctx.progress if message)


# --------------------------------------------------------------------------- #
# End to end through the engine (planning, commit and verification)
# --------------------------------------------------------------------------- #

def test_the_engine_commits_one_folder_of_pages(engine, fixture, tmp_path) -> None:
    """A ONE_TO_MANY job lands in ``<stem>_png/`` and leaves no temp files behind."""
    engine.registry.register(PdfRenderConverter)
    destination = tmp_path / "rendered"
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=destination)
    jobs = engine.run([fixture("sample.pdf")], "png", output_policy=policy,
                      options={"pdf_render": {"dpi": 72}})
    assert [job.state.value for job in jobs] == ["done"]
    outputs = sorted(path.name for path in jobs[0].outputs)
    assert outputs == ["sample_001.png", "sample_002.png", "sample_003.png"]
    assert all(path.is_file() for path in jobs[0].outputs)
    assert jobs[0].outputs[0].parent == destination / "sample_png"
    assert engine.temp_leftovers(destination) == []
    with Image.open(jobs[0].outputs[0]) as image:
        assert image.size == A4_AT_72
