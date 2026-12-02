"""Archive converter tests (DESIGN 5.9): create, extract, repack, guards.

Round trips are byte-exact: what goes into the archive has to come out of it, Turkish file
names included.  The zip-slip guard and the 7z password path are checked explicitly.
"""
from __future__ import annotations

import os
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from offconv.converters import archives as M
from offconv.converters.archives import ArchivesConverter
from offconv.core import errors
from offconv.core.converter import Arity
from offconv.core.naming import OutputPlan, OutputPolicy, PlanContext

CONVERTER = ArchivesConverter()
TURKISH = "Merhaba dünya: şğüçöı ŞĞÜÇÖİ\n"
BSDTAR = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32" / "tar.exe"


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #

@pytest.fixture
def arc_ctx(app_settings, fake_backends, tmp_path):
    """``arc_ctx(final=...)`` / ``arc_ctx(directory=...)`` -> a real :class:`ConvertContext`."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    def _make(final: Path | None = None, *, directory: Path | None = None, extension: str = "",
              file_template: str = "{stem}_{index:03d}", job_id: str = "ARCJOB01") -> ConvertContext:
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        plan = None
        planned: list[Path] = []
        if directory is not None:
            plan = OutputPlan((directory,), Arity.ONE_TO_MANY, directory=directory,
                              file_template=file_template, extension=extension,
                              fields={"stem": "archive"})
            planned = [directory]
        elif final is not None:
            plan = OutputPlan((final,), Arity.ONE_TO_ONE, extension=final.suffix)
            planned = [final]
        return ConvertContext(job_id=job_id, step_index=0, step_count=1, cancel=CancelToken(),
                              log=applog.job_logger(job_id), tmpdir=work, settings=app_settings,
                              backends=fake_backends, planned_outputs=planned, output_plan=plan)

    return _make


def run(ctx, inputs, target, *, op=None, **opts) -> list[Path]:
    values = CONVERTER.options.validate(opts, strict=True)
    result = CONVERTER.convert(ctx, [Path(p) for p in inputs], target, op, values)
    assert result.outputs
    return [Path(p) for p in result.outputs]


def extract(ctx, source, **opts) -> tuple[Path, dict[str, bytes]]:
    """Run the extract op and return ``(folder, {relative name: content})``."""
    outputs = run(ctx, [source], "folder", op="extract", **opts)
    root = Path(ctx.temp_output(ctx.output_plan.directory))
    return root, {Path(p).relative_to(root).as_posix(): Path(p).read_bytes() for p in outputs}


@pytest.fixture
def tree(tmp_path) -> Path:
    """A small folder with Turkish names and a nested level."""
    root = tmp_path / "belgeler"
    (root / "alt").mkdir(parents=True)
    (root / "günlük.txt").write_bytes(TURKISH.encode("utf-8"))
    (root / "alt" / "veri.csv").write_bytes(b"ad,puan\n" + "Ayşe,91\n".encode())
    (root / "alt" / "gecici.tmp").write_bytes("atılacak".encode())
    return root


# --------------------------------------------------------------------------- #
# Creation
# --------------------------------------------------------------------------- #

def test_zip_create_and_extract_round_trip(tree, arc_ctx, tmp_path):
    archive = run(arc_ctx(tmp_path / "out.zip"), [tree], "zip")[0]
    with zipfile.ZipFile(archive) as zf:
        names = sorted(zf.namelist())
        assert names == ["belgeler/alt/gecici.tmp", "belgeler/alt/veri.csv", "belgeler/günlük.txt"]
        assert zf.read("belgeler/günlük.txt").decode("utf-8") == TURKISH
        assert zf.getinfo("belgeler/günlük.txt").compress_type == zipfile.ZIP_DEFLATED

    _root, files = extract(arc_ctx(directory=tmp_path / "unpacked"), archive)
    assert files["alt/veri.csv"].decode("utf-8") == "ad,puan\nAyşe,91\n"   # single root flattened
    assert files["günlük.txt"].decode("utf-8") == TURKISH


def test_zip_store_level_zero_and_include_exclude(tree, arc_ctx, tmp_path):
    archive = run(arc_ctx(tmp_path / "store.zip"), [tree], "zip", level=0, exclude="*.tmp")[0]
    with zipfile.ZipFile(archive) as zf:
        assert sorted(zf.namelist()) == ["belgeler/alt/veri.csv", "belgeler/günlük.txt"]
        assert zf.getinfo("belgeler/günlük.txt").compress_type == zipfile.ZIP_STORED

    archive = run(arc_ctx(tmp_path / "only.zip"), [tree], "zip", include="*.csv")[0]
    with zipfile.ZipFile(archive) as zf:
        assert zf.namelist() == ["belgeler/alt/veri.csv"]


def test_root_mode_controls_the_entry_names(tree, arc_ctx, tmp_path):
    archive = run(arc_ctx(tmp_path / "flat.zip"), [tree], "zip", root_mode="none")[0]
    with zipfile.ZipFile(archive) as zf:
        assert sorted(zf.namelist()) == ["gecici.tmp", "günlük.txt", "veri.csv"]


@pytest.mark.parametrize("target", ["tar", "tar.gz", "tar.bz2", "tar.xz"])
def test_tar_family_round_trip(target, tree, arc_ctx, tmp_path):
    archive = run(arc_ctx(tmp_path / f"out.{target}"), [tree], target)[0]
    with tarfile.open(archive) as tf:
        assert sorted(m.name for m in tf.getmembers()) == [
            "belgeler/alt/gecici.tmp", "belgeler/alt/veri.csv", "belgeler/günlük.txt"]
    _root, files = extract(arc_ctx(directory=tmp_path / f"unpacked-{target}"), archive)
    assert files["günlük.txt"].decode("utf-8") == TURKISH


def test_7z_round_trip_with_password(tree, arc_ctx, tmp_path):
    import py7zr

    archive = run(arc_ctx(tmp_path / "gizli.7z"), [tree], "7z", password="parola", level=1)[0]
    with py7zr.SevenZipFile(str(archive), "r", password="parola") as z:
        assert sorted(z.getnames()) == ["belgeler/alt/gecici.tmp", "belgeler/alt/veri.csv",
                                        "belgeler/günlük.txt"]

    _root, files = extract(arc_ctx(directory=tmp_path / "gizli"), archive, password="parola")
    assert files["günlük.txt"].decode("utf-8") == TURKISH

    with pytest.raises(errors.ConversionError) as info:
        extract(arc_ctx(directory=tmp_path / "nopass", job_id="ARCJOB02"), archive)
    assert info.value.code == "archive_password"


def test_7z_without_password_round_trip(tree, arc_ctx, tmp_path):
    archive = run(arc_ctx(tmp_path / "plain.7z"), [tree], "7z")[0]
    _root, files = extract(arc_ctx(directory=tmp_path / "plain"), archive)
    assert files["alt/veri.csv"].decode("utf-8").startswith("ad,puan")


def test_per_input_creates_one_archive_per_file(fixture, arc_ctx, tmp_path):
    inputs = [fixture("sample.csv"), fixture("sample.json")]
    ctx = arc_ctx(directory=tmp_path / "each", extension=".zip")
    outputs = run(ctx, inputs, "zip", per_input=True)
    assert sorted(p.name for p in outputs) == ["sample_001.zip", "sample_002.zip"]
    for path in outputs:
        with zipfile.ZipFile(path) as zf:
            assert len(zf.namelist()) == 1


# --------------------------------------------------------------------------- #
# Extraction of the fixture archives
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["sample.zip", "sample.7z", "sample.tar.gz"])
def test_fixture_archives_extract_to_the_same_files(name, fixture, arc_ctx, tmp_path):
    _root, files = extract(arc_ctx(directory=tmp_path / name.replace(".", "_")), fixture(name),
                           flatten_root=False)
    assert sorted(files) == ["nested/sample.csv", "sample.txt"]
    assert "şğüçöı" in files["sample.txt"].decode("utf-8")
    assert files["nested/sample.csv"].decode("utf-8").startswith("id,name,city")


def test_single_file_gzip_is_decompressed(fixture, arc_ctx, tmp_path):
    import gzip

    source = tmp_path / "not-a-tar.gz"
    with gzip.open(source, "wb") as handle:
        handle.write(TURKISH.encode("utf-8"))
    _root, files = extract(arc_ctx(directory=tmp_path / "single"), source)
    assert files == {"not-a-tar": TURKISH.encode("utf-8")}


# --------------------------------------------------------------------------- #
# Guards
# --------------------------------------------------------------------------- #

def test_zip_slip_entry_is_rejected(arc_ctx, tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("iyi.txt", "ok")
        zf.writestr("../kaçak.txt", "pwned")
    with pytest.raises(errors.ConversionError) as info:
        extract(arc_ctx(directory=tmp_path / "out"), evil)
    assert "unsafe" in info.value.detail
    assert not (tmp_path / "kaçak.txt").exists()


def test_absolute_entry_is_rejected(arc_ctx, tmp_path):
    evil = tmp_path / "abs.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("C:/Windows/Temp/pwned.txt", "no")
    with pytest.raises(errors.ConversionError):
        extract(arc_ctx(directory=tmp_path / "out2"), evil)


@pytest.mark.parametrize("name", ["../a.txt", "/etc/passwd", "C:/x.txt", "a/../../b", "", "."])
def test_safe_member_path_rejects(name):
    with pytest.raises(errors.ConversionError):
        M.safe_member_path(name)


def test_safe_member_path_normalises():
    assert M.safe_member_path("a\\b/./c.txt").as_posix() == "a/b/c.txt"


def test_cp437_names_are_repaired():
    original = "belgeler/günlük.txt"
    legacy = original.encode("cp1254").decode("cp437")     # what zipfile hands us for old archives
    assert M.repair_name(legacy, utf8_flag=False) == original
    assert M.repair_name(original, utf8_flag=True) == original


# --------------------------------------------------------------------------- #
# Repack
# --------------------------------------------------------------------------- #

def test_repack_7z_to_zip_keeps_entries(fixture, arc_ctx, tmp_path):
    out = run(arc_ctx(tmp_path / "repacked.zip"), [fixture("sample.7z")], "zip")[0]
    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["nested/sample.csv", "sample.txt"]
        assert "şğüçöı" in zf.read("sample.txt").decode("utf-8")


def test_repack_zip_to_cbz_is_a_hub_edge(fixture, arc_ctx, tmp_path):
    out = run(arc_ctx(tmp_path / "comic.cbz"), [fixture("sample.zip")], "cbz")[0]
    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["nested/sample.csv", "sample.txt"]
    cbz_edges = [cap for cap in ArchivesConverter.capabilities if cap.target == "cbz"]
    assert cbz_edges and all(cap.hub for cap in cbz_edges)
    assert any("cbr" in cap.sources and "bsdtar" in cap.requires for cap in cbz_edges)


def test_repack_targz_to_tarxz(fixture, arc_ctx, tmp_path):
    out = run(arc_ctx(tmp_path / "out.tar.xz"), [fixture("sample.tar.gz")], "tar.xz")[0]
    with tarfile.open(out) as tf:
        assert sorted(m.name for m in tf.getmembers()) == ["nested/sample.csv", "sample.txt"]


# --------------------------------------------------------------------------- #
# bsdtar
# --------------------------------------------------------------------------- #

@pytest.mark.bsdtar
def test_tar_zst_is_extracted_through_bsdtar(arc_ctx, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "günlük.txt").write_bytes(TURKISH.encode("utf-8"))
    archive = tmp_path / "veri.tar.zst"
    completed = subprocess.run([str(BSDTAR), "-a", "-c", "-f", str(archive), "günlük.txt"],
                               cwd=str(stage), capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    assert archive.stat().st_size > 0

    _root, files = extract(arc_ctx(directory=tmp_path / "zst"), archive)
    assert files["günlük.txt"].decode("utf-8") == TURKISH


@pytest.mark.bsdtar
def test_bsdtar_formats_declare_the_backend():
    for cap in ArchivesConverter.capabilities:
        if cap.sources & set(M.BSDTAR_READ):
            assert "bsdtar" in cap.requires


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

def test_extract_plan_uses_the_archive_name(tmp_path):
    source = tmp_path / "arşiv.zip"
    source.write_bytes(b"PK\x05\x06" + b"\0" * 18)
    plan = CONVERTER.output_plan(PlanContext(inputs=[source], source_format="zip", target="folder",
                                             op="extract", arity=Arity.ONE_TO_MANY,
                                             policy=OutputPolicy(), options={"into": "subfolder"}))
    assert plan.arity is Arity.ONE_TO_MANY and plan.directory == tmp_path / "arşiv"

    plan = CONVERTER.output_plan(PlanContext(inputs=[source], source_format="zip", target="folder",
                                             op="extract", arity=Arity.ONE_TO_MANY,
                                             policy=OutputPolicy(), options={"into": "here"}))
    assert plan.directory == tmp_path


def test_create_capabilities_exclude_archive_sources():
    create = [cap for cap in ArchivesConverter.capabilities
              if cap.op is None and cap.arity is Arity.MANY_TO_ONE]
    assert {cap.target for cap in create} == set(M.CREATE_TARGETS)
    for cap in create:
        assert not (cap.sources & M.ARCHIVE_FORMATS)
        assert "folder" in cap.sources and "png" in cap.sources
    CONVERTER.options.validate(CONVERTER.options.defaults(), strict=True)
