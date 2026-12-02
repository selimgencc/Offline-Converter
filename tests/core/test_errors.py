"""Error mapping: HRESULTs, ffmpeg stderr, OS errors (Section 4.9)."""
from __future__ import annotations

import errno

import pytest

from offconv import i18n
from offconv.core import errors
from offconv.core.errors import Cancelled, ConversionError, ProcessError, ProcessTimeout


@pytest.fixture(autouse=True)
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("tr")


class FakeCOMError(Exception):
    """Mimics comtypes.COMError (hresult, text, details)."""

    def __init__(self, hresult, text="", details=None):
        super().__init__(hresult, text, details)
        self.hresult = hresult
        self.text = text
        self.details = details


class BareCOMError(Exception):
    """comtypes raises COMError(hresult, text, (description, source, helpfile, helpctx, scode))."""

    def __init__(self, hresult, text="", details=None):
        super().__init__(hresult, text, details)


@pytest.mark.parametrize("hresult, retryable, needle", [
    (-2147023170, True, "stopped responding"),
    (-2147023174, True, "closed unexpectedly"),
    (-2147417848, True, "closed unexpectedly"),
    (-2147418111, True, "busy"),
    (-2147188160, False, "PowerPoint rejected"),
    (-2146827284, False, "Excel could not save"),
])
def test_hresult_map(hresult, retryable, needle):
    err = errors.map_exception(FakeCOMError(hresult, "boom"), backend="office.powerpoint")
    assert isinstance(err, ConversionError)
    assert err.retryable is retryable
    assert needle in err.message
    assert "HRESULT" in err.detail and "boom" in err.detail


def test_hresult_unsigned_and_app_label():
    err = errors.map_hresult(0x800706BE, backend="office.word")  # -2147023170 unsigned
    assert err.retryable and err.message.startswith("Word")
    assert errors.map_hresult(-2147023170, backend="office.excel").message.startswith("Excel")
    unknown = errors.map_hresult(-2147000000, "weird", backend="office.word")
    assert not unknown.retryable and "Word" in unknown.message and unknown.code == "com_generic"


def test_com_error_is_duck_typed():
    """The Office backend imports comtypes lazily, so the mapper recognises COM errors by shape."""
    bare = BareCOMError(-2147023170, "boom", ("Call was rejected", "Word.Application", None, 0, 0))
    err = errors.map_exception(bare, backend="office.word")
    assert err.code == "com_rpc_failed" and err.retryable
    assert "boom" in err.detail and "Word.Application" in err.detail
    assert errors.com_hresult(bare) == -2147023170
    assert errors.com_hresult(ValueError("nope")) is None


def test_password_in_description_wins():
    err = errors.map_exception(FakeCOMError(-2147352567, "The password is incorrect"), backend="office.word")
    assert err.code == "office_password" and "password" in err.message.lower() and err.hint
    # a password mentioned in the details tuple beats a mapped HRESULT: it is the actionable cause
    details = errors.map_exception(FakeCOMError(-2146827284, "", ("Password required", "Excel", None, 0, 0)),
                                   backend="office.excel")
    assert details.code == "office_password" and not details.retryable


@pytest.mark.parametrize("stderr, code, retryable", [
    ("Invalid data found when processing input", "ffmpeg_invalid_media", False),
    ("[mov] moov atom not found", "ffmpeg_invalid_media", False),
    ("Unknown encoder 'libx265'", "ffmpeg_missing_encoder", False),
    ("Encoder libsvtav1 not found", "ffmpeg_missing_encoder", False),
    ("Cannot load nvcuda.dll", "ffmpeg_hw_unavailable", True),
    ("No capable devices found", "ffmpeg_hw_unavailable", True),
    ("out.mp4: Permission denied", "output_locked", False),
    ("No space left on device", "disk_full", False),
    ("something else went wrong", "process_failed", False),
])
def test_stderr_patterns(stderr, code, retryable):
    err = errors.map_exception(ProcessError(["ffmpeg", "-i", "x"], 1, stderr), backend="ffmpeg")
    assert err.code == code and err.retryable is retryable
    assert stderr in err.detail
    if code == "ffmpeg_missing_encoder":
        assert "libx265" in err.message or "libsvtav1" in err.message
        assert "winget install Gyan.FFmpeg" in err.hint


def test_os_errors():
    assert errors.map_exception(PermissionError(13, "denied")).code == "output_locked"
    assert errors.map_exception(FileNotFoundError(2, "missing")).code == "input_missing"
    nospc = OSError(errno.ENOSPC, "no space")
    assert errors.map_exception(nospc).code == "disk_full"
    win112 = OSError(28, "disk full")
    win112.winerror = 112  # type: ignore[attr-defined]
    assert errors.map_exception(win112).code == "disk_full"
    locked = OSError(13, "sharing violation")
    locked.winerror = 32  # type: ignore[attr-defined]
    assert errors.map_exception(locked).code == "output_locked"


def test_cancel_timeout_and_generic():
    cancelled = errors.map_exception(Cancelled("cancel"))
    assert cancelled.kind == "cancelled"
    timed = errors.map_exception(ProcessTimeout(["ffmpeg"], 12.0), backend="ffmpeg")
    assert timed.kind == "timeout" and "ffmpeg" in timed.message and "12" in timed.message
    office = errors.timeout("PowerPoint", 300, backend="office.powerpoint")
    assert office.kind == "timeout" and office.message.startswith("PowerPoint") and "300" in office.message
    generic = errors.map_exception(ValueError("kaboom"))
    assert generic.kind == "generic" and "ValueError" in generic.detail and generic.hint
    pdf = errors.map_exception(RuntimeError("cannot open PDF: needs password"))
    assert pdf.code == "pdf_encrypted"
    already = ConversionError("x", kind="verify")
    assert errors.map_exception(already) is already


def test_factories_and_serialisation():
    missing = errors.backend_missing("ffmpeg")
    assert missing.kind == "backend_missing" and "ffmpeg" in missing.message and "winget" in missing.hint
    route = errors.no_route("docx", "mp3")
    assert "DOCX" in route.message and "MP3" in route.message
    verify = errors.verify_failed("empty")
    assert verify.kind == "verify" and "empty" in verify.message
    data = verify.to_dict()
    again = ConversionError.from_dict(data)
    assert again.message == verify.message and again.kind == "verify" and str(again) == verify.message
    assert isinstance(again, Exception)
    with pytest.raises(ConversionError):
        raise errors.input_missing("x")


def test_code_and_kind_are_one_contract():
    """``kind`` is the coarse bucket of 4.9, ``code`` the stable name of the mapped case."""
    produced = [
        errors.backend_missing("ffmpeg"), errors.timeout("Word", 10), errors.cancelled(),
        errors.verify_failed("empty"), errors.input_missing("x"), errors.unknown_format("x"),
        errors.no_route("docx", "mp3"), errors.output_exists("x"), errors.output_locked(),
        errors.disk_full(), errors.encrypted_pdf(), errors.office_password(), errors.generic(),
        errors.archive_password(), errors.bad_page_range("9-"), errors.sheet_not_found("Sayfa1"),
        errors.remux_incompatible(), errors.no_such_stream(),
        *(errors.map_hresult(h, backend="office.word") for h in errors.HRESULT_MAP),
        errors.map_hresult(-2147000000, backend="office.word"),
        *(errors.map_stderr(text) for text in ("moov atom not found", "Unknown encoder 'x'",
                                               "Cannot load nvcuda", "Permission denied",
                                               "No space left on device", "No such file or directory", "?")),
        errors.map_exception(MemoryError()),
    ]
    for err in produced:
        assert err.code in errors.CODES, err
        assert err.kind in errors.KINDS, err
    assert {e.code for e in produced} == set(errors.CODES)


def test_the_option_codes_name_the_offending_option():
    """The codes the GUI uses to highlight an option carry that option in ``extra``."""
    pages = errors.bad_page_range("12-4", detail="out of range")
    assert pages.code == "bad_page_range" and pages.kind == "input"
    assert "12-4" in pages.message and pages.hint and pages.detail == "out of range"
    assert pages.extra == {"option": "pages", "value": "12-4"}
    assert errors.bad_page_range("1", option="slides").extra["option"] == "slides"

    sheet = errors.sheet_not_found("Bütçe")
    assert sheet.code == "sheet_not_found" and "Bütçe" in sheet.message
    assert sheet.extra["option"] == "sheet"

    archive = errors.archive_password(detail="7z: PasswordRequired")
    assert archive.code == "archive_password" and archive.kind == "input"
    assert archive.extra["option"] == "password" and archive.hint
    assert archive.code != errors.office_password().code

    remux = errors.remux_incompatible(detail="hevc/ac3 -> avi")
    assert remux.code == "remux_incompatible" and remux.extra["option"] == "codec"

    stream = errors.no_such_stream(detail="no subtitles")
    assert stream.code == "no_such_stream" and stream.extra["option"] == "stream"


def test_a_converter_may_keep_its_own_message_and_hint():
    """Converters own their wording; the factory only fixes ``code`` / ``kind`` / ``extra``."""
    err = errors.bad_page_range("5-1", message="Slayt aralığı geçersiz.", hint="1-12 arası yazın.")
    assert err.message == "Slayt aralığı geçersiz." and err.hint == "1-12 arası yazın."
    assert err.code == "bad_page_range"
    assert errors.no_such_stream(message="No subtitle stream.").message == "No subtitle stream."


def test_new_codes_are_translated_in_turkish():
    i18n.set_language("tr")
    try:
        assert "şifre" in errors.archive_password().message
        assert "aralığı" in errors.bad_page_range("1-").message
        assert "sayfa" in errors.sheet_not_found("Ocak").message
        assert "kapsayıcı" in errors.remux_incompatible().message
        assert "akış" in errors.no_such_stream().message
    finally:
        i18n.set_language("en")


def test_turkish_messages_exist():
    i18n.set_language("tr")
    err = errors.map_hresult(-2147023170, backend="office.powerpoint")
    assert "PowerPoint" in err.message and "yanıt" in err.message


# --------------------------------------------------------------------------- #
# Codes wired through the central classifiers
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("stderr, code, option", [
    ("[mp4 @ 0x1] Could not find tag for codec vp8 in stream #0, codec not currently supported in container",
     "remux_incompatible", "codec"),
    ("Stream map '0:s:3' matches no streams.", "no_such_stream", "stream"),
    ("Output file #0 does not contain any stream", "no_such_stream", "stream"),
    ("tar.exe: gizli.txt: Passphrase required for this entry", "archive_password", "password"),
    ("tar.exe: Incorrect passphrase", "archive_password", "password"),
    ("tar.exe: Encrypted file is unsupported", "archive_password", "password"),
])
def test_stderr_maps_stream_and_archive_failures(stderr, code, option):
    err = errors.map_stderr(stderr)
    assert err.code == code and err.kind == "input" and not err.retryable
    assert err.extra["option"] == option and err.hint


def test_hardware_words_inside_a_file_name_do_not_win():
    """``amf`` / ``qsv`` inside a path must not turn a locked output into a hardware failure."""
    assert errors.map_stderr(r"C:\Users\x\Teamfoto\out.mp4: Permission denied").code == "output_locked"
    assert errors.map_stderr(r"D:\camfiles\clip.mp4: No space left on device").code == "disk_full"
    assert errors.map_stderr("Error while opening encoder h264_nvenc").code == "ffmpeg_hw_unavailable"
    assert errors.map_stderr("something about a qsvideo file").code == "process_failed"


def test_memory_error_maps_to_out_of_memory_with_a_hint():
    err = errors.map_exception(MemoryError())
    assert err.code == "out_of_memory" and err.hint and not err.retryable


def test_handle_disk_full_is_disk_full():
    full = OSError(errno.EIO, "The disk is full")
    full.winerror = 39
    err = errors.map_exception(full)
    assert err.code == "disk_full" and err.kind == "output"


def test_office_password_names_the_option():
    assert errors.office_password().extra == {"option": "password"}
    ppt = errors.office_password(hint="Remove it in PowerPoint.", option="")
    assert ppt.extra == {} and ppt.hint == "Remove it in PowerPoint."


def test_a_turkish_office_password_description_is_recognised():
    err = errors.map_exception(FakeCOMError(-2147352567, "", ("Parola yanlış. Word belgenizi açamıyor.",
                                                              "Microsoft Word", None, 0, 0)),
                               backend="office.word")
    assert err.code == "office_password"


def test_word_bad_password_scode_is_recognised_without_the_word():
    scode = 0x800A1520                                       # Word run-time error 5408
    err = errors.map_exception(BareCOMError(-2147352567, "Exception occurred.",
                                            ("???", "Microsoft Word", None, 0, scode)), backend="office.word")
    assert err.code == "office_password" and err.extra["option"] == "password"
