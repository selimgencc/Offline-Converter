"""bsdtar backend tests (``C:/Windows/System32/tar.exe``)."""
from __future__ import annotations

import pytest

from offconv.backends import bsdtar
from offconv.core import errors
from offconv.core.jobs import CancelToken


def test_tar_exe_is_the_system32_binary() -> None:
    exe = bsdtar.tar_exe()
    assert exe.name.lower() == "tar.exe"
    assert exe.parent.name.lower() == "system32"
    assert exe.is_absolute()


def test_probe_reports_missing_when_the_exe_is_absent(monkeypatch, tmp_path, app_settings) -> None:
    monkeypatch.setattr(bsdtar, "tar_exe", lambda: tmp_path / "no-tar.exe")
    result = bsdtar.probe(app_settings)
    assert result.available is False and result.reason == "backend.missing.bsdtar"
    with pytest.raises(errors.ConversionError) as excinfo:
        bsdtar.require(app_settings)
    assert excinfo.value.code == "backend_missing"


def test_probe_rejects_a_tar_that_is_not_bsdtar(monkeypatch, app_settings, tmp_path) -> None:
    fake = tmp_path / "tar.exe"
    fake.write_bytes(b"")
    monkeypatch.setattr(bsdtar, "tar_exe", lambda: fake)

    class Completed:
        stdout = "tar (GNU tar) 1.34"
        stderr = ""

    monkeypatch.setattr(bsdtar.procs, "run", lambda *a, **kw: Completed())
    assert bsdtar.probe(app_settings).available is False


@pytest.mark.bsdtar
def test_probe_finds_bsdtar(app_settings) -> None:
    result = bsdtar.probe(app_settings)
    assert result.available
    assert result.version and result.version[0].isdigit()
    assert result.extra["libarchive"]
    assert bsdtar.available()


@pytest.mark.bsdtar
def test_list_entries(fixture) -> None:
    entries = bsdtar.list_entries(fixture("sample.zip"))
    assert entries
    assert any(name.endswith(".txt") for name in entries)


@pytest.mark.bsdtar
def test_extract_zip_and_targz(fixture, tmp_path) -> None:
    for name in ("sample.zip", "sample.tar.gz"):
        archive = fixture(name)
        dest = tmp_path / name.replace(".", "_")
        bsdtar.extract(archive, dest)
        extracted = [p for p in dest.rglob("*") if p.is_file()]
        assert extracted, f"{name} produced no files"
        assert sum(p.stat().st_size for p in extracted) > 0


@pytest.mark.bsdtar
def test_extract_creates_the_destination(fixture, tmp_path) -> None:
    dest = tmp_path / "deep" / "target"
    assert bsdtar.extract(fixture("sample.zip"), dest) == dest
    assert dest.is_dir()


@pytest.mark.bsdtar
def test_extract_of_a_broken_archive_is_mapped(tmp_path) -> None:
    junk = tmp_path / "broken.zip"
    junk.write_bytes(b"not an archive at all")
    with pytest.raises(errors.ConversionError):
        bsdtar.extract(junk, tmp_path / "out")


@pytest.mark.bsdtar
def test_a_tripped_token_cancels_before_the_process_starts(fixture, tmp_path) -> None:
    token = CancelToken()
    token.trip("cancel")
    with pytest.raises(errors.Cancelled):
        bsdtar.extract(fixture("sample.zip"), tmp_path / "cancelled", cancel=token)
    assert not any((tmp_path / "cancelled").iterdir())


@pytest.mark.bsdtar
def test_list_entries_of_a_missing_archive(tmp_path) -> None:
    with pytest.raises(errors.ConversionError):
        bsdtar.list_entries(tmp_path / "missing.tar")
