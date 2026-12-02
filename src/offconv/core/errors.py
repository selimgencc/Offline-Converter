"""User-facing errors and the exception -> message map (Section 4.9).

:class:`ConversionError` carries an already translated ``message``, an optional
``hint``, the technical ``detail`` (HRESULT, stderr tail, traceback), whether
the engine may retry automatically, a coarse ``kind`` (the bucket of Section 4.9,
one of :data:`KINDS`) and a stable machine-readable ``code`` (one of :data:`CODES`)
naming the exact mapped case.  ``kind`` is what the engine branches on; ``code`` is
what converters, the GUI and history rows match on.
"""
from __future__ import annotations

import errno
import re
import traceback
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from offconv.i18n import t

KINDS = ("generic", "backend_missing", "timeout", "cancelled", "input", "output", "verify")

# ``kind`` (Section 4.9) is the coarse bucket the engine branches on; ``code`` is the stable
# machine-readable name of the exact mapped case, used by converters, the GUI chips, history rows
# and the ``--json`` event stream.  Every factory below and every entry of ``HRESULT_MAP`` /
# ``STDERR_PATTERNS`` sets one of these; ``ConversionError`` built by hand may leave it empty.
CODES = (
    "backend_missing", "timeout", "cancelled", "verify_failed",
    "input_missing", "unknown_format", "no_route",
    "output_exists", "output_locked", "disk_full",
    "pdf_encrypted", "office_password", "archive_password", "out_of_memory", "generic",
    "bad_page_range", "sheet_not_found", "remux_incompatible", "no_such_stream",
    "com_rpc_failed", "com_closed", "com_busy", "ppt_invalid_request", "excel_save_failed", "com_generic",
    "ffmpeg_invalid_media", "ffmpeg_missing_encoder", "ffmpeg_hw_unavailable", "process_failed",
)


@dataclass
class ConversionError(Exception):
    """A failure that can be shown to the user as-is."""

    message: str
    hint: str = ""
    detail: str = ""
    retryable: bool = False
    kind: str = "generic"
    code: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)

    def __str__(self) -> str:
        return self.message

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly form for history rows and the ``--json`` event stream."""
        return {
            "message": self.message,
            "hint": self.hint,
            "detail": self.detail,
            "retryable": self.retryable,
            "kind": self.kind,
            "code": self.code,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConversionError:
        return cls(
            message=str(data.get("message", "")),
            hint=str(data.get("hint", "")),
            detail=str(data.get("detail", "")),
            retryable=bool(data.get("retryable", False)),
            kind=str(data.get("kind", "generic")),
            code=str(data.get("code", "")),
        )


class Cancelled(Exception):
    """Raised inside converters when the job's :class:`CancelToken` is tripped."""

    def __init__(self, reason: str = "cancel") -> None:
        super().__init__(reason)
        self.reason = reason


class ProcessError(Exception):
    """A subprocess exited with a non-zero status (mapped by :func:`map_exception`)."""

    def __init__(self, args: Sequence[str], returncode: int, stderr: str) -> None:
        self.args_list = [str(a) for a in args]
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{self.args_list[0] if self.args_list else '?'} exited with {returncode}")


class ProcessTimeout(Exception):
    """A subprocess exceeded its time budget and was killed."""

    def __init__(self, args: Sequence[str], timeout: float) -> None:
        self.args_list = [str(a) for a in args]
        self.timeout = timeout
        super().__init__(f"{self.args_list[0] if self.args_list else '?'} timed out after {timeout:.0f}s")


# --------------------------------------------------------------------------- #
# Factories
# --------------------------------------------------------------------------- #

OFFICE_APP_LABELS = {
    "office.word": "Word",
    "office.powerpoint": "PowerPoint",
    "office.excel": "Excel",
}


def _app_label(backend: str | None) -> str:
    if backend and backend in OFFICE_APP_LABELS:
        return OFFICE_APP_LABELS[backend]
    if backend:
        return t(f"backend.label.{backend}")
    return t("err.office_generic_app")


def backend_missing(backend_id: str, hint_key: str = "") -> ConversionError:
    """"Needs <backend>." with the install hint."""
    label = t(f"backend.label.{backend_id}")
    hint = t(hint_key) if hint_key else t(f"backend.hint.{backend_id}")
    return ConversionError(t("err.backend_missing", backend=label), hint=hint, kind="backend_missing",
                           code="backend_missing", extra={"backend": backend_id})


def timeout(app: str, seconds: float, backend: str | None = None) -> ConversionError:
    """"<App> did not respond within N s (a hidden dialog is likely)."""
    label = _app_label(backend) if backend else app
    return ConversionError(t("err.timeout", app=label, seconds=int(seconds)), hint=t("err.timeout_hint", app=label),
                           kind="timeout", code="timeout")


def cancelled(reason: str = "cancel") -> ConversionError:
    return ConversionError(t("err.cancelled"), kind="cancelled", code="cancelled", detail=reason)


def verify_failed(reason: str, detail: str = "") -> ConversionError:
    return ConversionError(t("err.verify_failed", reason=reason), hint=t("err.verify_failed_hint"), kind="verify",
                           code="verify_failed", detail=detail)


def input_missing(path: Any = "") -> ConversionError:
    return ConversionError(t("err.input_missing"), kind="input", code="input_missing", detail=str(path))


def unknown_format(path: Any = "") -> ConversionError:
    return ConversionError(t("err.unknown_format"), kind="input", code="unknown_format", detail=str(path))


def no_route(src: str, dst: str, op: str | None = None) -> ConversionError:
    target = f"{dst} ({op})" if op else dst
    return ConversionError(t("err.no_route", source=src.upper(), target=target.upper()), kind="input",
                           code="no_route")


def output_exists(path: Any = "") -> ConversionError:
    return ConversionError(t("err.output_exists"), kind="output", code="output_exists", detail=str(path))


def output_locked(detail: str = "") -> ConversionError:
    return ConversionError(t("err.output_locked"), kind="output", code="output_locked", detail=detail)


def disk_full(detail: str = "") -> ConversionError:
    return ConversionError(t("err.disk_full"), kind="output", code="disk_full", detail=detail)


def encrypted_pdf(detail: str = "") -> ConversionError:
    return ConversionError(t("err.pdf_encrypted"), hint=t("err.pdf_encrypted_hint"), kind="input",
                           code="pdf_encrypted", detail=detail)


def office_password(detail: str = "", hint: str = "", option: str = "password") -> ConversionError:
    """The Office document is encrypted and the password is missing or wrong.

    *option* names the option the GUI highlights; pass ``""`` when the converter has no password
    option (PowerPoint), together with a *hint* that says what to do instead.
    """
    return ConversionError(t("err.office_password"), hint=hint or t("err.office_password_hint"), kind="input",
                           code="office_password", detail=detail, extra={"option": option} if option else {})


def archive_password(detail: str = "", message: str = "", hint: str = "") -> ConversionError:
    """The archive is encrypted and the supplied password is missing or wrong."""
    return ConversionError(message or t("err.archive_password"), hint=hint or t("err.archive_password_hint"),
                           kind="input", code="archive_password", detail=detail,
                           extra={"option": "password"})


def bad_page_range(spec: Any = "", detail: str = "", message: str = "", hint: str = "",
                   option: str = "pages") -> ConversionError:
    """An invalid user-supplied page / slide / frame range (the GUI highlights *option*)."""
    return ConversionError(message or t("err.bad_page_range", pages=str(spec)),
                           hint=hint or t("err.bad_page_range_hint"), kind="input",
                           code="bad_page_range", detail=detail,
                           extra={"option": option, "value": str(spec)})


def sheet_not_found(sheet: Any = "", detail: str = "", message: str = "", hint: str = "",
                    option: str = "sheet") -> ConversionError:
    """The workbook has no sheet (or table) with the requested name (the GUI highlights *option*)."""
    return ConversionError(message or t("err.sheet_not_found", sheet=str(sheet)),
                           hint=hint or t("err.sheet_not_found_hint"), kind="input",
                           code="sheet_not_found", detail=detail,
                           extra={"option": option, "value": str(sheet)})


def remux_incompatible(detail: str = "", message: str = "", hint: str = "") -> ConversionError:
    """A stream copy was refused: the target container cannot carry these codecs."""
    return ConversionError(message or t("err.remux_incompatible"),
                           hint=hint or t("err.remux_incompatible_hint"), kind="input",
                           code="remux_incompatible", detail=detail, extra={"option": "codec"})


def no_such_stream(detail: str = "", message: str = "", hint: str = "") -> ConversionError:
    """The requested subtitle / audio / video stream does not exist in the input."""
    return ConversionError(message or t("err.no_such_stream"), hint=hint or t("err.no_such_stream_hint"),
                           kind="input", code="no_such_stream", detail=detail,
                           extra={"option": "stream"})


def out_of_memory(detail: str = "") -> ConversionError:
    return ConversionError(t("err.out_of_memory"), hint=t("err.out_of_memory_hint"), kind="generic",
                           code="out_of_memory", detail=detail)


def generic(detail: str = "", message: str | None = None) -> ConversionError:
    return ConversionError(message or t("err.generic"), hint=t("err.generic_hint"), kind="generic",
                           code="generic", detail=detail)


# --------------------------------------------------------------------------- #
# COM HRESULT map
# --------------------------------------------------------------------------- #

HRESULT_RPC_CALL_FAILED = -2147023170
HRESULT_RPC_SERVER_UNAVAILABLE = -2147023174
HRESULT_DISCONNECTED = -2147417848
HRESULT_CALL_REJECTED = -2147418111
HRESULT_PPT_INVALID_REQUEST = -2147188160
HRESULT_EXCEL_SAVE_FAILED = -2146827284
#: Word run-time error 5408 ("The password is incorrect"), reported as the excepinfo ``scode``.
SCODE_WORD_BAD_PASSWORD = -2146822880

#: Words that mark a password failure in a COM description (English and Turkish Office builds).
PASSWORD_WORDS = ("password", "parola", "şifre", "sifre")

# hresult -> (message key, hint key, retryable, code)
HRESULT_MAP: dict[int, tuple[str, str, bool, str]] = {
    HRESULT_RPC_CALL_FAILED: ("err.com_rpc_failed", "err.com_retry_hint", True, "com_rpc_failed"),
    HRESULT_RPC_SERVER_UNAVAILABLE: ("err.com_closed", "err.com_retry_hint", True, "com_closed"),
    HRESULT_DISCONNECTED: ("err.com_closed", "err.com_retry_hint", True, "com_closed"),
    HRESULT_CALL_REJECTED: ("err.com_busy", "err.com_busy_hint", True, "com_busy"),
    HRESULT_PPT_INVALID_REQUEST: ("err.ppt_invalid_request", "", False, "ppt_invalid_request"),
    HRESULT_EXCEL_SAVE_FAILED: ("err.excel_save_failed", "err.excel_save_failed_hint", False, "excel_save_failed"),
}


def _signed(value: int) -> int:
    value = int(value)
    if value > 0x7FFFFFFF:
        value -= 0x100000000
    return value


def map_hresult(hresult: int, description: str = "", backend: str | None = None) -> ConversionError:
    """Map a COM ``HRESULT`` (and its description) to a :class:`ConversionError`."""
    hresult = _signed(hresult)
    app = _app_label(backend)
    detail = f"HRESULT {hresult} (0x{hresult & 0xFFFFFFFF:08X})"
    if description:
        detail += f": {description}"
    lowered = description.lower()
    if any(word in lowered for word in PASSWORD_WORDS) or hresult == SCODE_WORD_BAD_PASSWORD:
        return office_password(detail)
    entry = HRESULT_MAP.get(hresult)
    if entry is None:
        return ConversionError(t("err.com_generic", app=app), detail=detail, kind="generic", code="com_generic")
    msg_key, hint_key, retryable, code = entry
    message = t(msg_key, app=app)
    if hresult == HRESULT_PPT_INVALID_REQUEST and description:
        message = f"{message} {description}".strip()
    return ConversionError(message, hint=t(hint_key, app=app) if hint_key else "", detail=detail,
                           retryable=retryable, kind="generic", code=code)


# --------------------------------------------------------------------------- #
# ffmpeg / subprocess stderr map
# --------------------------------------------------------------------------- #

# (regex, message key, hint key, retryable, code)
#
# Order matters: the first match wins.  The "where" failures (locked output, full disk) come before the
# hardware-encoder pattern, whose words could otherwise match inside a file name.
STDERR_PATTERNS: tuple[tuple[re.Pattern[str], str, str, bool, str], ...] = (
    (re.compile(r"Invalid data found when processing input|moov atom not found", re.IGNORECASE),
     "err.ffmpeg_invalid_media", "", False, "ffmpeg_invalid_media"),
    (re.compile(r"Unknown encoder '?(?P<enc>[\w-]+)'?|Encoder (?P<enc2>[\w-]+) not found", re.IGNORECASE),
     "err.ffmpeg_missing_encoder", "err.ffmpeg_missing_encoder_hint", False, "ffmpeg_missing_encoder"),
    # stream copy into a container that has no tag for the codec (``-c copy`` / remux)
    (re.compile(r"codec not currently supported in container|Could not find tag for codec", re.IGNORECASE),
     "err.remux_incompatible", "err.remux_incompatible_hint", False, "remux_incompatible"),
    # ``-map 0:s:3`` on a file without that stream, or every optional map came up empty
    (re.compile(r"Stream map '[^']*' matches no streams|Output file (?:#\d+ )?does not contain any stream",
                re.IGNORECASE),
     "err.no_such_stream", "err.no_such_stream_hint", False, "no_such_stream"),
    # bsdtar / libarchive on an encrypted zip / rar / 7z entry
    (re.compile(r"Passphrase required|Incorrect passphrase|Encrypted file is unsupported|"
                r"Encryption is not supported", re.IGNORECASE),
     "err.archive_password", "err.archive_password_hint", False, "archive_password"),
    (re.compile(r"Permission denied", re.IGNORECASE), "err.output_locked", "", False, "output_locked"),
    (re.compile(r"No space left on device", re.IGNORECASE), "err.disk_full", "", False, "disk_full"),
    (re.compile(r"Cannot load nvcuda|No capable devices|No NVENC capable|"
                r"Failed to initiali[sz]e (?:the )?(?:CUDA|NVENC|QSV|MFX|AMF|VAAPI|D3D11VA|DXVA2|hardware)|"
                r"\b\w+_(?:nvenc|qsv|amf)\b", re.IGNORECASE),
     "err.ffmpeg_hw_unavailable", "err.ffmpeg_hw_unavailable_hint", True, "ffmpeg_hw_unavailable"),
    (re.compile(r"No such file or directory", re.IGNORECASE), "err.input_missing", "", False, "input_missing"),
)

#: ``kind`` of the stderr codes that are not ``generic``.
STDERR_KINDS = {
    "output_locked": "output", "disk_full": "output",
    "ffmpeg_invalid_media": "input", "input_missing": "input", "remux_incompatible": "input",
    "no_such_stream": "input", "archive_password": "input",
}

#: The option the GUI highlights for a stderr code.
STDERR_OPTIONS = {"remux_incompatible": "codec", "no_such_stream": "stream", "archive_password": "password"}


def map_stderr(text: str, backend: str | None = None, returncode: int | None = None) -> ConversionError:
    """Map a stderr tail (typically ffmpeg's) to a :class:`ConversionError`."""
    tail = text.strip()
    detail = tail[-4000:]
    for pattern, msg_key, hint_key, retryable, code in STDERR_PATTERNS:
        m = pattern.search(tail)
        if not m:
            continue
        kw: dict[str, Any] = {}
        groups = m.groupdict()
        enc = groups.get("enc") or groups.get("enc2")
        if enc:
            kw["encoder"] = enc
        message = t(msg_key, **kw)
        hint = t(hint_key, **kw) if hint_key else ""
        extra: dict[str, Any] = {"encoder": enc} if enc else {}
        if code in STDERR_OPTIONS:
            extra["option"] = STDERR_OPTIONS[code]
        return ConversionError(message, hint=hint, detail=detail, retryable=retryable,
                               kind=STDERR_KINDS.get(code, "generic"), code=code, extra=extra)
    label = t(f"backend.label.{backend}") if backend else t("err.process_generic_tool")
    message = t("err.process_failed", tool=label, code=returncode if returncode is not None else "?")
    return ConversionError(message, hint=t("err.generic_hint"), detail=detail, kind="generic", code="process_failed")


# --------------------------------------------------------------------------- #
# Generic exception mapping
# --------------------------------------------------------------------------- #

def com_hresult(exc: BaseException) -> int | None:
    """The ``HRESULT`` of a COM exception, or ``None`` when *exc* is not one.

    Duck-typed on purpose: ``comtypes`` is imported lazily by the Office backend (and never on a
    machine without Office), so the class object is not available here.  ``comtypes`` raises
    ``COMError(hresult, text, (description, source, helpfile, helpctx, scode))`` and ``pywin32``
    raises ``com_error(hresult, strerror, excepinfo, argerror)``; both expose the code as the first
    argument, ``comtypes`` also as ``.hresult``.
    """
    value = getattr(exc, "hresult", None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    name = exc.__class__.__name__.lower()
    if "comerror" in name or "com_error" in name:
        args = getattr(exc, "args", ())
        if args and isinstance(args[0], int) and not isinstance(args[0], bool):
            return args[0]
    return None


def _com_scode(exc: BaseException) -> int | None:
    """The ``scode`` of a COM excepinfo tuple (the application's own error number), if any."""
    args = tuple(getattr(exc, "args", ()) or ())
    details = getattr(exc, "details", None)
    if details is None and len(args) >= 3:
        details = args[2]
    if isinstance(details, (list, tuple)) and len(details) >= 5:
        value = details[-1]
        if isinstance(value, int) and not isinstance(value, bool) and value:
            return _signed(value)
    return None


def _com_description(exc: BaseException) -> str:
    """Everything human-readable a COM exception carries (text + the details/excepinfo tuple)."""
    args = tuple(getattr(exc, "args", ()) or ())
    text = getattr(exc, "text", None)
    if text is None and len(args) >= 2 and isinstance(args[1], str):
        text = args[1]
    details = getattr(exc, "details", None)
    if details is None and len(args) >= 3:
        details = args[2]
    parts: list[str] = []
    if text:
        parts.append(str(text))
    if isinstance(details, (list, tuple)):
        parts.extend(str(d) for d in details if d)
    elif details:
        parts.append(str(details))
    return " | ".join(parts)


def map_exception(exc: BaseException, backend: str | None = None) -> ConversionError:
    """Turn any exception raised during a conversion into a :class:`ConversionError`."""
    if isinstance(exc, ConversionError):
        return exc
    if isinstance(exc, Cancelled):
        return cancelled(exc.reason)
    if isinstance(exc, ProcessTimeout):
        label = t(f"backend.label.{backend}") if backend else (exc.args_list[0] if exc.args_list else "?")
        return ConversionError(t("err.timeout", app=label, seconds=int(exc.timeout)),
                               hint=t("err.timeout_hint", app=label),
                               kind="timeout", code="timeout", detail=" ".join(exc.args_list)[:2000])
    if isinstance(exc, ProcessError):
        err = map_stderr(exc.stderr, backend, exc.returncode)
        err.detail = (" ".join(exc.args_list)[:500] + "\n" + err.detail).strip()
        return err
    hresult = com_hresult(exc)
    if hresult is not None:
        if _com_scode(exc) == SCODE_WORD_BAD_PASSWORD:
            hresult = SCODE_WORD_BAD_PASSWORD
        return map_hresult(hresult, _com_description(exc), backend)
    if isinstance(exc, MemoryError):
        return out_of_memory(_describe(exc))
    if isinstance(exc, PermissionError):
        return output_locked(_describe(exc))
    if isinstance(exc, FileNotFoundError):
        return input_missing(_describe(exc))
    if isinstance(exc, OSError):
        winerror = getattr(exc, "winerror", None)
        if exc.errno == errno.ENOSPC or winerror in (39, 112):     # ERROR_HANDLE_DISK_FULL / DISK_FULL
            return disk_full(_describe(exc))
        if winerror in (32, 33) or exc.errno == errno.EACCES:
            return output_locked(_describe(exc))
    if isinstance(exc, TimeoutError):
        app = _app_label(backend)
        return ConversionError(t("err.timeout", app=app, seconds=0), hint=t("err.timeout_hint", app=app),
                               kind="timeout", code="timeout", detail=_describe(exc))
    text = f"{exc.__class__.__name__}: {exc}"
    lowered = text.lower()
    if ("password" in lowered or "encrypted" in lowered or "needs pass" in lowered) and (
            "pdf" in lowered or "mupdf" in lowered or "fitz" in lowered or backend == "pymupdf"):
        return encrypted_pdf(text)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-4000:]
    return generic(detail=tb or text)


def _describe(exc: BaseException) -> str:
    return f"{exc.__class__.__name__}: {exc}"
