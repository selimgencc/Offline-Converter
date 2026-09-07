"""Office-free fallback tests: ``office_mupdf`` (DESIGN 5.1, 9.3).

Nothing here needs Microsoft Office - that is the whole point of the converter: it is the tier-3
route that keeps ``docx`` / ``xlsx`` / ``pptx -> pdf`` working (with the "basic" badge) on a machine
where no Office is installed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from offconv import log as applog
from offconv.converters.office_mupdf import OfficeMupdfConverter
from offconv.core.backends import BUILTIN_BACKENDS, BackendRegistry, ProbeResult
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.jobs import CancelToken
from offconv.core.registry import ConverterRegistry


@pytest.fixture
def converter() -> OfficeMupdfConverter:
    return OfficeMupdfConverter()


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(planned) -> ConvertContext`` writing under ``tmp_path``."""
    progress: list[tuple[float | None, str]] = []

    def _make(planned: list[Path] | None = None, *, job_id: str = "MUPDFJOB") -> ConvertContext:
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=list(planned or []),
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress          # type: ignore[attr-defined]
    return _make


def _pdf(path: Path):
    import pymupdf

    return pymupdf.open(str(path))


def _text(path: Path) -> str:
    doc = _pdf(path)
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# Declaration
# --------------------------------------------------------------------------- #

def test_the_converter_is_declared_as_the_basic_tier(converter) -> None:
    (cap,) = converter.capabilities
    assert cap.target == "pdf"
    assert {"docx", "xlsx", "pptx"} <= cap.sources
    assert cap.fidelity is Fidelity.BASIC          # this is what shows the "basic" badge
    assert cap.priority == 0 and cap.lane == "cpu"
    assert cap.requires == ("pymupdf",)
    assert cap.hub is True and cap.arity is Arity.ONE_TO_ONE


def test_option_defaults_validate(converter) -> None:
    values = converter.options.validate(converter.options.defaults(), strict=True)
    assert values == {"page_size": "a4", "orientation": "auto", "font_size": 11.0}


def test_it_is_loaded_by_the_registry(fake_backends) -> None:
    registry = ConverterRegistry(fake_backends)
    registry.load()
    assert registry.has("office_mupdf")


def test_without_office_the_docx_route_is_the_basic_one(app_settings) -> None:
    """DESIGN 4.5: ``docx->pdf`` without Office = office_mupdf (BASIC) and the row shows "basic"."""
    backends = BackendRegistry(app_settings)
    for backend in BUILTIN_BACKENDS:
        backends.force(backend.id, ProbeResult(backend.id != "office.word", version="fake"))
    registry = ConverterRegistry(backends)
    registry.load()
    route = registry.resolve("docx", "pdf")
    assert route is not None
    assert [step.converter_id for step in route.steps] == ["office_mupdf"]
    assert route.fidelity is Fidelity.BASIC

    backends.force("office.word", ProbeResult(True, version="fake"))
    native = registry.resolve("docx", "pdf")
    assert [step.converter_id for step in native.steps] == ["office_word"]
    assert native.fidelity is Fidelity.NATIVE


# --------------------------------------------------------------------------- #
# Conversions (PyMuPDF only)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(("name", "marker"), [
    ("sample.docx", "Türkçe"),
    ("sample.pptx", "Maddeler"),
    ("sample.xlsx", "91.5"),
])
def test_office_documents_render_to_pdf(converter, make_ctx, fixture, tmp_path, name, marker) -> None:
    source = fixture(name)
    planned = tmp_path / "out" / f"{source.stem}.pdf"
    ctx = make_ctx([planned])
    result = converter.convert(ctx, [source], "pdf", None, converter.options.defaults())

    assert len(result.outputs) == 1
    out = Path(result.outputs[0])
    assert out.is_file() and out.stat().st_size > 0
    doc = _pdf(out)
    try:
        assert doc.page_count >= 1
        assert doc.page_count == result.info["pages"]        # the engine verifies this number
        text = "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()
    assert marker in text


def test_turkish_characters_survive(converter, make_ctx, fixture, tmp_path) -> None:
    source = fixture("sample.docx")
    ctx = make_ctx([tmp_path / "out" / "doc.pdf"])
    result = converter.convert(ctx, [source], "pdf", None, converter.options.defaults())
    text = _text(Path(result.outputs[0]))
    for word in ("şğüçöı", "ŞĞÜÇÖİ", "İkinci"):
        assert word in text


def test_page_size_and_orientation_reach_the_pdf(converter, make_ctx, fixture, tmp_path) -> None:
    source = fixture("sample.docx")
    opts = dict(converter.options.defaults(), page_size="a5")
    result = converter.convert(make_ctx([tmp_path / "out" / "a5.pdf"]), [source], "pdf", None, opts)
    doc = _pdf(Path(result.outputs[0]))
    try:
        rect = doc[0].rect
    finally:
        doc.close()
    assert round(rect.width) == 420 and round(rect.height) == 595      # A5 portrait

    opts = dict(converter.options.defaults(), page_size="a5", orientation="landscape")
    result = converter.convert(make_ctx([tmp_path / "out" / "a5l.pdf"], job_id="MUPDFJOB2"), [source], "pdf",
                               None, opts)
    doc = _pdf(Path(result.outputs[0]))
    try:
        landscape = doc[0].rect
    finally:
        doc.close()
    assert landscape.width > landscape.height


def test_progress_is_reported_and_monotonic(converter, make_ctx, fixture, tmp_path) -> None:
    ctx = make_ctx([tmp_path / "out" / "p.pdf"])
    converter.convert(ctx, [fixture("sample.docx")], "pdf", None, converter.options.defaults())
    fractions = [f for f, _ in make_ctx.progress if f is not None]
    assert fractions and fractions == sorted(fractions) and fractions[-1] == 1.0


def test_a_cancelled_job_stops_before_writing(converter, make_ctx, fixture, tmp_path) -> None:
    from offconv.core.errors import Cancelled

    ctx = make_ctx([tmp_path / "out" / "c.pdf"])
    ctx.cancel.trip("cancel")
    with pytest.raises(Cancelled):
        converter.convert(ctx, [fixture("sample.docx")], "pdf", None, converter.options.defaults())


def test_a_broken_document_fails_with_a_conversion_error(converter, make_ctx, tmp_path) -> None:
    from offconv.core.errors import ConversionError

    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"PK\x03\x04 not really a document")
    with pytest.raises(ConversionError):
        converter.convert(make_ctx([tmp_path / "out" / "b.pdf"]), [broken], "pdf", None,
                          converter.options.defaults())
