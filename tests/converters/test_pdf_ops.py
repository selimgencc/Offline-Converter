"""Tests for the ``pdf_ops`` converter (DESIGN 5.2, test plan 9.3).

Every assertion opens the produced file with PyMuPDF and checks what is actually inside it:
page counts, page order, rotation, bookmarks, encryption, metadata and file size.  No external
tool is involved, so the whole module runs in the millisecond range.
"""
from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from offconv.converters.pdf_ops import PdfOpsConverter
from offconv.core.converter import Arity, ConvertContext, Fidelity
from offconv.core.errors import Cancelled, ConversionError
from offconv.core.jobs import CancelToken
from offconv.core.naming import OutputPlan, OutputPolicy, PlanContext

CONVERTER = PdfOpsConverter()
PASSWORD = "test123"          # sample_encrypted.pdf


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(final)`` -> :class:`ConvertContext`; ``make_ctx.progress`` records the reports."""
    from offconv import log as applog

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path, *, arity: Arity = Arity.ONE_TO_ONE, extension: str = ".pdf",
              file_template: str = "{stem}_{index:03d}", stem: str = "sample",
              cancel: CancelToken | None = None, job_id: str = "PDFOPS01") -> ConvertContext:
        final = Path(final)
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        plan = None
        if arity is Arity.ONE_TO_MANY:
            plan = OutputPlan((final,), Arity.ONE_TO_MANY, directory=final, file_template=file_template,
                              extension=extension, fields={"stem": stem})
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings,
                              backends=fake_backends, planned_outputs=[final], output_plan=plan,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress          # type: ignore[attr-defined]
    return _make


@pytest.fixture
def run_op(make_ctx, tmp_path):
    """``run_op(op, inputs, **options)`` -> (ConvertResult, ConvertContext)."""
    def _run(op: str, inputs, *, arity: Arity = Arity.ONE_TO_ONE, out: str = "out.pdf",
             cancel: CancelToken | None = None, **options):
        inputs = [Path(p) for p in inputs]
        final = tmp_path / out
        ctx = make_ctx(final, arity=arity, cancel=cancel)
        values = CONVERTER.options.validate(options, strict=True)
        return CONVERTER.convert(ctx, inputs, "pdf", op, values), ctx

    return _run


def opened(path: Path, password: str = "") -> pymupdf.Document:
    doc = pymupdf.open(str(path))
    if doc.needs_pass and password:
        doc.authenticate(password)
    return doc


def page_count(path: Path, password: str = "") -> int:
    doc = opened(path, password)
    try:
        return doc.page_count
    finally:
        doc.close()


def text_of(path: Path, index: int = 0, password: str = "") -> str:
    doc = opened(path, password)
    try:
        return doc[index].get_text()
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# Capabilities and options
# --------------------------------------------------------------------------- #

def test_capabilities_cover_every_operation_of_the_design() -> None:
    caps = {cap.op: cap for cap in CONVERTER.capabilities}
    assert set(caps) == {"merge", "split", "pages", "rotate", "compress", "protect", "unlock",
                         "metadata", "flatten"}
    assert "stamp" not in caps, "stamp is v2.1 and must not be offered yet"
    for op, cap in caps.items():
        assert cap.sources == frozenset({"pdf"}) and cap.target == "pdf", op
        assert cap.requires == ("pymupdf",) and cap.lane == "cpu" and cap.fidelity is Fidelity.NATIVE
        assert cap.timeout_s and cap.label.startswith("pdf.label."), op
        assert not cap.hub, "an op edge is never a chain step"
    assert caps["merge"].arity is Arity.MANY_TO_ONE
    assert caps["split"].arity is Arity.ONE_TO_MANY
    assert all(caps[op].arity is Arity.ONE_TO_ONE
               for op in ("pages", "rotate", "compress", "protect", "unlock", "metadata", "flatten"))


def test_option_defaults_are_valid_and_reuse_the_shared_keys() -> None:
    defaults = CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)
    assert defaults["level"] == "ebook" and defaults["angle"] == 90
    assert defaults["permissions"] == ["print", "copy"]
    for shared in ("pages", "dpi", "level", "grayscale", "keep_metadata", "password"):
        assert shared in CONVERTER.options, shared


def test_unknown_operation_is_reported_as_a_missing_route(fixture, run_op) -> None:
    with pytest.raises(ConversionError) as excinfo:
        run_op("stamp", [fixture("sample.pdf")])
    assert excinfo.value.code == "no_route"


# --------------------------------------------------------------------------- #
# merge
# --------------------------------------------------------------------------- #

def test_merge_concatenates_and_bookmarks_every_source(fixture, run_op) -> None:
    pdf = fixture("sample.pdf")
    result, _ctx = run_op("merge", [pdf, pdf])
    out = result.outputs[0]
    assert result.info == {"pages": 6, "sources": 2}
    doc = opened(out)
    try:
        assert doc.page_count == 6
        assert [entry[2] for entry in doc.get_toc()] == [1, 4]
        assert "Türkçe" in doc[3].get_text()
    finally:
        doc.close()


def test_merge_accepts_an_image_next_to_the_pdfs(fixture, run_op) -> None:
    result, _ctx = run_op("merge", [fixture("sample.pdf"), fixture("sample.png")])
    doc = opened(result.outputs[0])
    try:
        assert doc.page_count == 4
        titles = [entry[1] for entry in doc.get_toc()]
        assert titles == ["sample", "sample"]
        assert round(doc[3].rect.width) == 240 and round(doc[3].rect.height) == 150
    finally:
        doc.close()


def test_merge_without_bookmarks_writes_no_outline(fixture, run_op) -> None:
    result, _ctx = run_op("merge", [fixture("sample.pdf"), fixture("sample.pdf")], bookmarks=False)
    doc = opened(result.outputs[0])
    try:
        assert doc.get_toc() == []
    finally:
        doc.close()


def test_merge_rejects_a_file_that_is_no_document(fixture, run_op, tmp_path) -> None:
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf at all")
    with pytest.raises(ConversionError) as excinfo:
        run_op("merge", [fixture("sample.pdf"), junk])
    assert excinfo.value.code in ("unknown_format", "generic")


# --------------------------------------------------------------------------- #
# split
# --------------------------------------------------------------------------- #

def test_split_every_page_writes_one_file_per_page(fixture, run_op, tmp_path) -> None:
    result, _ctx = run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts",
                          split_mode="pages")
    assert len(result.outputs) == 3
    assert [p.name for p in result.outputs] == ["sample_001.pdf", "sample_002.pdf", "sample_003.pdf"]
    assert [page_count(p) for p in result.outputs] == [1, 1, 1]
    assert "sayfa 2/3" in text_of(result.outputs[1])


def test_split_every_n_pages_groups_the_pages(fixture, run_op) -> None:
    result, _ctx = run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts",
                          split_mode="every", every=2)
    assert [page_count(p) for p in result.outputs] == [2, 1]


def test_split_by_ranges_uses_one_file_per_range(fixture, run_op) -> None:
    result, _ctx = run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts",
                          split_mode="ranges", pages="1-2,3")
    assert [page_count(p) for p in result.outputs] == [2, 1]


def test_split_by_bookmarks_cuts_at_the_top_level_entries(run_op, tmp_path, fixture) -> None:
    source = tmp_path / "outlined.pdf"
    doc = pymupdf.open(str(fixture("sample.pdf")))
    doc.set_toc([[1, "Birinci bölüm", 1], [2, "Alt başlık", 2], [1, "İkinci bölüm", 3]])
    doc.save(str(source))
    doc.close()
    result, _ctx = run_op("split", [source], arity=Arity.ONE_TO_MANY, out="parts",
                          split_mode="bookmarks")
    assert [page_count(p) for p in result.outputs] == [2, 1]


def test_split_by_bookmarks_without_an_outline_warns_and_keeps_one_piece(fixture, run_op) -> None:
    result, _ctx = run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts",
                          split_mode="bookmarks")
    assert result.warnings == ["pdf.warn.no_bookmarks"]
    assert len(result.outputs) == 1 and page_count(result.outputs[0]) == 3


def test_split_parts_are_named_after_their_page_range(fixture, make_ctx, tmp_path) -> None:
    """``output_plan`` swaps in ``{stem}_p{first}-{last}`` for the split op (DESIGN 5.2)."""
    source = fixture("sample.pdf")
    policy = OutputPolicy(base_dir=tmp_path)
    plan_ctx = PlanContext(inputs=[source], source_format="pdf", target="pdf", op="split",
                           arity=Arity.ONE_TO_MANY, policy=policy)
    plan = CONVERTER.output_plan(plan_ctx)
    assert plan.file_template == "{stem}_p{first}-{last}"

    ctx = make_ctx(plan.directory, arity=Arity.ONE_TO_MANY, file_template=plan.file_template)
    values = CONVERTER.options.validate({"split_mode": "every", "every": 2}, strict=True)
    result = CONVERTER.convert(ctx, [source], "pdf", "split", values)
    assert [p.name for p in result.outputs] == ["sample_p1-2.pdf", "sample_p3-3.pdf"]


def test_split_honours_cancellation(fixture, run_op) -> None:
    cancel = CancelToken()
    cancel.trip("cancel")
    with pytest.raises(Cancelled):
        run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts", cancel=cancel)


# --------------------------------------------------------------------------- #
# pages / rotate
# --------------------------------------------------------------------------- #

def test_pages_extract_keeps_only_the_selection(fixture, run_op) -> None:
    result, _ctx = run_op("pages", [fixture("sample.pdf")], page_mode="extract", pages="2-3")
    assert result.info["pages"] == 2
    assert "sayfa 2/3" in text_of(result.outputs[0], 0)


def test_pages_delete_removes_the_selection(fixture, run_op) -> None:
    result, _ctx = run_op("pages", [fixture("sample.pdf")], page_mode="delete", pages="2")
    assert result.info["pages"] == 2
    assert "sayfa 3/3" in text_of(result.outputs[0], 1)


def test_pages_reorder_follows_the_given_order(fixture, run_op) -> None:
    result, _ctx = run_op("pages", [fixture("sample.pdf")], page_mode="reorder", pages="3,1,2")
    assert "sayfa 3/3" in text_of(result.outputs[0], 0)
    assert "sayfa 1/3" in text_of(result.outputs[0], 1)


def test_pages_reverse_turns_the_document_around(fixture, run_op) -> None:
    result, _ctx = run_op("pages", [fixture("sample.pdf")], page_mode="reverse")
    assert result.info["pages"] == 3
    assert "sayfa 3/3" in text_of(result.outputs[0], 0)


def test_pages_refuses_to_delete_everything(fixture, run_op) -> None:
    with pytest.raises(ConversionError) as excinfo:
        run_op("pages", [fixture("sample.pdf")], page_mode="delete", pages="1-3")
    assert excinfo.value.kind == "input"


def test_an_impossible_page_range_is_an_input_error(fixture, run_op) -> None:
    with pytest.raises(ConversionError) as excinfo:
        run_op("pages", [fixture("sample.pdf")], pages="9-12")
    assert excinfo.value.kind == "input" and "9-12" in excinfo.value.message
    assert excinfo.value.code == "bad_page_range"
    assert excinfo.value.extra == {"option": "pages", "value": "9-12"}


def test_a_bad_split_range_is_bad_page_range(fixture, run_op) -> None:
    with pytest.raises(ConversionError) as excinfo:
        run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts",
               split_mode="ranges", pages="1-2,7-9")
    assert excinfo.value.code == "bad_page_range"


def test_rotate_turns_every_page(fixture, run_op) -> None:
    result, _ctx = run_op("rotate", [fixture("sample.pdf")], angle=90)
    doc = opened(result.outputs[0])
    try:
        assert [page.rotation for page in doc] == [90, 90, 90]
        assert doc[0].rect.width > doc[0].rect.height, "a rotated A4 page reads as landscape"
    finally:
        doc.close()


def test_rotate_can_be_limited_to_one_page(fixture, run_op) -> None:
    result, ctx = run_op("rotate", [fixture("sample.pdf")], angle=180, pages="2")
    doc = opened(result.outputs[0])
    try:
        assert [page.rotation for page in doc] == [0, 180, 0]
    finally:
        doc.close()
    assert result.info["rotated"] == 1
    assert ctx.last_progress == pytest.approx(1.0)


def test_rotate_can_be_limited_to_one_page_shape(fixture, run_op) -> None:
    result, _ctx = run_op("rotate", [fixture("sample.pdf")], angle=90, rotate_only="landscape")
    assert result.info["rotated"] == 0, "the fixture has portrait pages only"
    doc = opened(result.outputs[0])
    try:
        assert [page.rotation for page in doc] == [0, 0, 0]
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# compress
# --------------------------------------------------------------------------- #

def test_compress_shrinks_the_sample_pdf_and_keeps_the_pages(fixture, run_op) -> None:
    source = fixture("sample.pdf")
    result, _ctx = run_op("compress", [source], level="email")
    out = result.outputs[0]
    assert out.stat().st_size < source.stat().st_size
    assert result.info["size_after"] < result.info["size_before"]
    assert page_count(out) == 3
    assert "Türkçe" in text_of(out)
    assert result.warnings == []


@pytest.mark.parametrize("level", ["email", "screen", "ebook", "print", "lossless"])
def test_every_compress_level_produces_a_readable_pdf(fixture, run_op, level) -> None:
    result, _ctx = run_op("compress", [fixture("sample.pdf")], level=level, out=f"{level}.pdf")
    assert page_count(result.outputs[0]) == 3


def test_compress_can_drop_the_metadata(fixture, run_op) -> None:
    result, _ctx = run_op("compress", [fixture("sample.pdf")], level="screen", keep_metadata=False)
    doc = opened(result.outputs[0])
    try:
        assert not doc.metadata.get("title")
    finally:
        doc.close()


def test_compress_does_not_offer_linearisation(fixture, run_op) -> None:
    """MuPDF 1.28 dropped linear saves, so the option must not exist at all."""
    assert "linearize" not in CONVERTER.options
    with pytest.raises(Exception, match="unknown option"):
        CONVERTER.options.validate({"linearize": True}, strict=True)


def test_compress_grayscale_still_renders(fixture, run_op) -> None:
    result, _ctx = run_op("compress", [fixture("sample.pdf")], level="email", grayscale=True)
    assert page_count(result.outputs[0]) == 3


# --------------------------------------------------------------------------- #
# protect / unlock
# --------------------------------------------------------------------------- #

def test_protect_then_unlock_round_trip(fixture, run_op) -> None:
    protected, _ctx = run_op("protect", [fixture("sample.pdf")], user_password="gizli",
                             owner_password="sahip", permissions=["print"], out="locked.pdf")
    doc = pymupdf.open(str(protected.outputs[0]))
    try:
        assert doc.needs_pass
        assert not doc.authenticate("yanlis"), "the wrong password must be rejected"
        assert doc.authenticate("gizli")
        assert doc.page_count == 3
    finally:
        doc.close()

    unlocked, _ctx = run_op("unlock", [protected.outputs[0]], password="gizli", out="open.pdf")
    doc = pymupdf.open(str(unlocked.outputs[0]))
    try:
        assert not doc.needs_pass and doc.page_count == 3
        assert "Türkçe" in doc[0].get_text()
    finally:
        doc.close()


def test_unlock_with_a_wrong_password_fails_cleanly(fixture, run_op) -> None:
    protected, _ctx = run_op("protect", [fixture("sample.pdf")], user_password="gizli", out="locked.pdf")
    with pytest.raises(ConversionError) as excinfo:
        run_op("unlock", [protected.outputs[0]], password="yanlis", out="open.pdf")
    assert excinfo.value.code == "pdf_encrypted"
    assert excinfo.value.kind == "input"


def test_protect_needs_at_least_one_password(fixture, run_op) -> None:
    with pytest.raises(ConversionError) as excinfo:
        run_op("protect", [fixture("sample.pdf")])
    assert excinfo.value.kind == "input"


def test_unlocking_an_open_pdf_warns_instead_of_failing(fixture, run_op) -> None:
    result, _ctx = run_op("unlock", [fixture("sample.pdf")])
    assert result.warnings == ["pdf.warn.not_encrypted"]
    assert page_count(result.outputs[0]) == 3


def test_the_encrypted_fixture_needs_its_password(fixture, run_op) -> None:
    encrypted = fixture("sample_encrypted.pdf")
    with pytest.raises(ConversionError) as excinfo:
        run_op("compress", [encrypted])
    assert excinfo.value.code == "pdf_encrypted"

    result, _ctx = run_op("unlock", [encrypted], password=PASSWORD, out="clear.pdf")
    doc = pymupdf.open(str(result.outputs[0]))
    try:
        assert not doc.needs_pass and doc.page_count == 3
    finally:
        doc.close()


def test_preflight_warns_about_an_encrypted_input(fixture) -> None:
    encrypted = [fixture("sample_encrypted.pdf")]
    assert CONVERTER.preflight(encrypted, "pdf", "compress", {}) == ["pdf.warn.encrypted_input"]
    assert CONVERTER.preflight(encrypted, "pdf", "compress", {"password": PASSWORD}) == []
    assert CONVERTER.preflight([fixture("sample.pdf")], "pdf", "compress", {}) == []


# --------------------------------------------------------------------------- #
# metadata / flatten
# --------------------------------------------------------------------------- #

def test_metadata_writes_the_turkish_fields(fixture, run_op) -> None:
    result, _ctx = run_op("metadata", [fixture("sample.pdf")], title="Öğrenci Çıktısı",
                          author="Selim Genç", subject="Şablon", keywords="pdf,dönüşüm")
    doc = opened(result.outputs[0])
    try:
        assert doc.metadata["title"] == "Öğrenci Çıktısı"
        assert doc.metadata["author"] == "Selim Genç"
        assert doc.metadata["subject"] == "Şablon"
        assert doc.metadata["keywords"] == "pdf,dönüşüm"
    finally:
        doc.close()


def test_metadata_can_strip_everything(fixture, run_op) -> None:
    result, _ctx = run_op("metadata", [fixture("sample.pdf")], strip_metadata=True, title="ignored")
    doc = opened(result.outputs[0])
    try:
        assert not doc.metadata.get("title") and not doc.metadata.get("author")
    finally:
        doc.close()


def test_flatten_bake_keeps_the_text_layer(fixture, run_op) -> None:
    result, _ctx = run_op("flatten", [fixture("sample.pdf")], flatten_mode="bake")
    assert page_count(result.outputs[0]) == 3
    assert "Türkçe" in text_of(result.outputs[0])


def test_flatten_render_turns_the_pages_into_pictures(fixture, run_op) -> None:
    result, _ctx = run_op("flatten", [fixture("sample.pdf")], flatten_mode="render", dpi=72)
    doc = opened(result.outputs[0])
    try:
        assert doc.page_count == 3
        assert doc[0].get_text().strip() == "", "a rendered page has no text layer left"
        assert len(doc[0].get_images()) == 1
        assert round(doc[0].rect.width) == 595 and round(doc[0].rect.height) == 842
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# progress
# --------------------------------------------------------------------------- #

def test_progress_is_reported_monotonically(fixture, run_op, make_ctx) -> None:
    run_op("split", [fixture("sample.pdf")], arity=Arity.ONE_TO_MANY, out="parts")
    reports = [fraction for fraction, _message in make_ctx.progress if fraction is not None]
    assert reports and reports == sorted(reports)
    assert reports[-1] == pytest.approx(1.0)
