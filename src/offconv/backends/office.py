"""Microsoft Office COM backend: app lifecycle, watchdogs, ownership (Section 4.10).

Hard rules implemented here (all MUST of Section 4.10):

1. Only the lane's STA thread touches COM objects (``core.lanes.StaLane`` does the
   ``CoInitializeEx(COINIT_APARTMENTTHREADED)``); this module never hops threads on its own
   except for :meth:`OfficeApp.kill`, which is deliberately callable from a watchdog thread.
2. Applications are created with ``comtypes.client.CreateObject(progid, dynamic=True)``;
   ``GetActiveObject`` is NEVER used.  The PID we own is the single new ``exe_name`` process
   around that call; when the set does not grow we attached to the user's instance and own nothing.
3. ``configure()`` hides the app and silences dialogs - but PowerPoint NEVER gets ``Visible``
   assigned (it rejects it with "Hiding the application window is not allowed").
4. One instance per lane, created on first use, reused for the batch, quit when idle or at shutdown.
5. Inputs that are non-ASCII, long, on a network drive or carry a Mark-of-the-Web are copied to an
   ASCII scratch path and the copy's ``Zone.Identifier`` stream is deleted (Protected View).
6. Documents open read-only and window-less; they are closed in a ``finally``.
7. Every COM call runs under :meth:`OfficeApp.call` with a per-call watchdog.
8. ``RPC_E_CALL_REJECTED`` is retried 5 times with a 1 s backoff before it surfaces.
9. After ``Quit()``: drop references, ``gc.collect()``, wait <= 5 s, then kill the PID.
10. Owned PIDs are recorded in ``cache/office_pids.json`` so orphans of a crashed session are
    killed at the next start (only when the process create time still matches).

This module deliberately does not import :mod:`comtypes` at module level: it must be importable
(and probeable) on a machine without Office.

Two verified rules every Office converter must follow (both cost an hour to find):

* **Positional arguments only.**  ``CreateObject(..., dynamic=True)`` yields a late-bound
  ``comtypes.client.lazybind.Dispatch`` whose generated ``caller(*args)`` accepts no keywords
  ("got an unexpected keyword argument 'FileName'").  Every COM call in this package therefore
  passes its arguments positionally, in the order of the Office object model.
* **Absolute paths only** - see :func:`com_path`.
"""
from __future__ import annotations

import gc
import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from offconv import paths
from offconv.core import errors
from offconv.core.backends import ProbeResult
from offconv.core.errors import ConversionError
from offconv.i18n import t

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken
    from offconv.core.lanes import Lane
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends.office")

T = TypeVar("T")

APP_IDS: tuple[str, ...] = ("word", "powerpoint", "excel")
PROGIDS: dict[str, str] = {
    "word": "Word.Application",
    "powerpoint": "PowerPoint.Application",
    "excel": "Excel.Application",
}
EXE_NAMES: dict[str, str] = {"word": "WINWORD.EXE", "powerpoint": "POWERPNT.EXE", "excel": "EXCEL.EXE"}
BACKEND_IDS: dict[str, str] = {app: f"office.{app}" for app in APP_IDS}
APP_LABELS: dict[str, str] = {"word": "Word", "powerpoint": "PowerPoint", "excel": "Excel"}

#: Section 4.10 numeric constants.
CALL_REJECTED_RETRIES = 5
CALL_REJECTED_BACKOFF_S = 1.0
QUIT_WAIT_S = 5.0
DEFAULT_TIMEOUT_S = 300.0
SCRATCH_PATH_LIMIT = 200
PID_FILE_NAME = "office_pids.json"
ZONE_IDENTIFIER = ":Zone.Identifier"
DRIVE_REMOTE = 4


# --------------------------------------------------------------------------- #
# Constant namespaces (Section 4.10)
# --------------------------------------------------------------------------- #

class WD:
    """Word enumerations (``wd*``)."""

    wdFormatDocument97 = 0
    wdFormatRTF = 6
    wdFormatUnicodeText = 7
    wdFormatFilteredHTML = 10
    wdFormatDocumentDefault = 16
    wdFormatPDF = 17
    wdFormatXPS = 18
    wdFormatOpenDocumentText = 23
    wdExportFormatPDF = 17
    wdExportFormatXPS = 18
    wdExportOptimizeForPrint = 0
    wdExportOptimizeForOnScreen = 1
    wdExportAllDocument = 0
    wdExportFromTo = 3
    wdExportDocumentContent = 0
    wdExportDocumentWithMarkup = 7
    wdExportCreateNoBookmarks = 0
    wdExportCreateHeadingBookmarks = 1
    wdAlertsNone = 0
    wdDoNotSaveChanges = 0


class PP:
    """PowerPoint enumerations (``pp*``)."""

    ppSaveAsPresentation = 1
    ppSaveAsJPG = 17
    ppSaveAsPNG = 18
    ppSaveAsOpenXMLPresentation = 24
    ppSaveAsOpenXMLShow = 28
    ppSaveAsPDF = 32
    ppSaveAsXPS = 33
    ppSaveAsOpenDocumentPresentation = 35
    ppSaveAsWMV = 37
    ppSaveAsMP4 = 39
    ppFixedFormatTypeXPS = 1
    ppFixedFormatTypePDF = 2
    ppFixedFormatIntentScreen = 1
    ppFixedFormatIntentPrint = 2
    ppPrintHandoutVerticalFirst = 1
    ppPrintHandoutHorizontalFirst = 2
    ppPrintOutputSlides = 1
    ppPrintOutputTwoSlideHandouts = 2
    ppPrintOutputThreeSlideHandouts = 3
    ppPrintOutputSixSlideHandouts = 4
    ppPrintOutputNotesPages = 5
    ppPrintOutputOutline = 6
    ppPrintOutputFourSlideHandouts = 8
    ppPrintOutputNineSlideHandouts = 9
    ppPrintOutputOneSlideHandouts = 10
    ppPrintAll = 1
    ppPrintSlideRange = 4
    ppPrintColor = 1
    ppPrintBlackAndWhite = 2
    ppPrintPureBlackAndWhite = 3
    ppAlertsNone = 1
    ppMediaTaskStatusDone = 3
    ppMediaTaskStatusFailed = 4


class XL:
    """Excel enumerations (``xl*``)."""

    xlTypePDF = 0
    xlTypeXPS = 1
    xlQualityStandard = 0
    xlQualityMinimum = 1
    xlOpenXMLWorkbook = 51
    xlOpenXMLWorkbookMacroEnabled = 52
    xlExcel8 = 56
    xlOpenDocumentSpreadsheet = 60
    xlCSVUTF8 = 62
    xlHtml = 44
    xlUnicodeText = 42
    xlPortrait = 1
    xlLandscape = 2


class MSO:
    """Shared Office enumerations (``mso*``)."""

    msoTrue = -1
    msoFalse = 0
    msoAutomationSecurityLow = 1
    msoAutomationSecurityByUI = 2
    msoAutomationSecurityForceDisable = 3
    msoEncodingUTF8 = 65001


# --------------------------------------------------------------------------- #
# Registry probe (no COM object is created)
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class OfficeRegistration:
    """What ``HKCR`` says about one Office automation server."""

    app_id: str
    progid: str
    curver: str
    clsid: str
    exe: str
    version: str


_registration_lock = threading.RLock()
_registrations: dict[str, OfficeRegistration | None] = {}


def normalize_app_id(app_id: str) -> str:
    """``"office.word"`` / ``"Word.Application"`` / ``"WORD"`` -> ``"word"``."""
    text = str(app_id or "").strip().lower()
    text = text.removeprefix("office.").removesuffix(".application")
    if text not in APP_IDS:
        raise ValueError(f"unknown Office application {app_id!r}")
    return text


def _parse_local_server(value: str) -> str:
    """``'"C:\\...\\WINWORD.EXE" /Automation'`` -> the executable path."""
    text = str(value or "").strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        return text[1:end] if end > 0 else text[1:]
    lowered = text.lower()
    idx = lowered.find(".exe")
    if idx != -1:
        return text[: idx + 4]
    return text.split(" ", 1)[0]


def _read_registration(app_id: str) -> OfficeRegistration | None:
    if os.name != "nt":
        return None
    import winreg

    progid = PROGIDS[app_id]
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{progid}\CurVer") as key:
            curver = str(winreg.QueryValueEx(key, "")[0])
    except OSError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{curver}\CLSID") as key:
            clsid = str(winreg.QueryValueEx(key, "")[0])
    except OSError:
        return None
    exe = ""
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32") as key:
            exe = _parse_local_server(str(winreg.QueryValueEx(key, "")[0]))
    except OSError:
        exe = ""
    if not exe or not Path(exe).is_file():
        return None
    version = curver.rsplit(".", 1)[-1] if "." in curver else ""
    return OfficeRegistration(app_id, progid, curver, clsid, exe, version)


def registration(app_id: str, *, refresh: bool = False) -> OfficeRegistration | None:
    """Cached ``HKCR`` lookup for one application (no COM object is created)."""
    key = normalize_app_id(app_id)
    with _registration_lock:
        if not refresh and key in _registrations:
            return _registrations[key]
    result = _read_registration(key)
    with _registration_lock:
        _registrations[key] = result
    return result


def is_registered(app_id: str) -> bool:
    return registration(app_id) is not None


def clear_cache() -> None:
    """Forget the cached registry lookups (``Settings > Tools > Re-detect``)."""
    with _registration_lock:
        _registrations.clear()


def probe(settings: AppSettings | None = None, app: str = "word") -> ProbeResult:
    """Backend probe for ``office.word`` / ``office.powerpoint`` / ``office.excel``."""
    try:
        app_id = normalize_app_id(app)
    except ValueError:
        return ProbeResult(False, reason="backend.missing.unknown", extra={"backend": app})
    backend_id = BACKEND_IDS[app_id]
    reg = registration(app_id)
    if reg is None:
        return ProbeResult(False, reason=f"backend.missing.{backend_id}")
    return ProbeResult(True, version=reg.version, path=reg.exe,
                       extra={"progid": reg.progid, "curver": reg.curver, "clsid": reg.clsid,
                              "exe_name": EXE_NAMES[app_id]})


# --------------------------------------------------------------------------- #
# Process helpers
# --------------------------------------------------------------------------- #

def _psutil() -> Any:
    try:
        import psutil
    except ImportError:  # pragma: no cover - psutil is a hard dependency
        return None
    return psutil


def pids_of(exe_name: str) -> set[int]:
    """PIDs of every running process named *exe_name* (case-insensitive)."""
    psutil = _psutil()
    if psutil is None:
        return set()
    wanted = exe_name.lower()
    found: set[int] = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
        except Exception:
            continue
        if name == wanted:
            found.add(int(proc.info["pid"]))
    return found


def _process(pid: int) -> Any:
    psutil = _psutil()
    if psutil is None or pid <= 0:
        return None
    try:
        return psutil.Process(pid)
    except Exception:
        return None


def process_create_time(pid: int) -> float:
    proc = _process(pid)
    if proc is None:
        return 0.0
    try:
        return float(proc.create_time())
    except Exception:
        return 0.0


def process_name(pid: int) -> str:
    """Executable name of *pid* (``""`` when it is gone); used to double-check ownership."""
    proc = _process(pid)
    if proc is None:
        return ""
    try:
        return str(proc.name())
    except Exception:
        return ""


def pid_alive(pid: int) -> bool:
    psutil = _psutil()
    if psutil is None or pid <= 0:
        return False
    try:
        return bool(psutil.pid_exists(pid))
    except Exception:
        return False


def kill_pid(pid: int, *, timeout: float = 3.0) -> bool:
    """Kill *pid* (and its children); returns whether it is gone afterwards."""
    proc = _process(pid)
    if proc is None:
        return True
    try:
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except Exception:
                pass
        proc.kill()
        proc.wait(timeout)
    except Exception as exc:
        log.debug("kill of pid %s failed: %s", pid, exc)
    return not pid_alive(pid)


def detach_com_pointer(obj: Any) -> int:
    """Zero every COM interface pointer held by *obj* so comtypes never calls ``Release()`` on it.

    Only for a server whose process has already exited: releasing such a proxy goes through the
    RPC layer of a dead process, and the RPC runtime raises a Windows structured exception
    (``RPC_S_CALL_FAILED`` / ``RPC_S_SERVER_UNAVAILABLE`` / ``RPC_E_DISCONNECTED``) that Python
    cannot catch - it surfaces as a faulthandler stack dump.  ``comtypes``'
    ``_compointer_base.__del__`` begins with ``if self:``, so a NULL pointer turns the destructor
    into a no-op.  Nothing leaks: the server is gone and the marshalling resources are reclaimed
    when the apartment is uninitialised.

    A dynamic-dispatch wrapper keeps more than one pointer into the same server (``_comobj`` plus
    the ``ITypeInfo`` / ``ITypeComp`` it bound against), so every ``c_void_p`` in its ``__dict__``
    is detached, not just the object itself.  Returns how many pointers were detached.
    """
    import ctypes

    candidates: list[Any] = [obj]
    holder = getattr(obj, "__dict__", None)
    if isinstance(holder, dict):
        candidates.extend(holder.values())
    detached = 0
    for item in candidates:
        if not isinstance(item, ctypes.c_void_p) or not item:
            continue
        try:
            ctypes.memset(ctypes.byref(item), 0, ctypes.sizeof(ctypes.c_void_p))
        except (TypeError, ValueError) as exc:      # pragma: no cover - defensive
            log.debug("detach_com_pointer failed: %s", exc)
        else:
            detached += 1
    return detached


def wait_for_exit(pid: int, timeout: float = QUIT_WAIT_S) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


# --------------------------------------------------------------------------- #
# Owned-PID bookkeeping (cache/office_pids.json)
# --------------------------------------------------------------------------- #

_pid_file_lock = threading.RLock()
_orphans_cleaned = False


def pid_file() -> Path:
    """``<cache>/office_pids.json``."""
    return paths.cache_dir() / PID_FILE_NAME


def _read_pid_file() -> list[dict[str, Any]]:
    path = pid_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    records = data.get("pids") if isinstance(data, dict) else data
    return [r for r in records or [] if isinstance(r, dict)]


def _write_pid_file(records: list[dict[str, Any]]) -> None:
    path = pid_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema": 1, "pids": records}, indent=2), encoding="utf-8")
    except OSError as exc:
        log.debug("cannot write %s: %s", path, exc)


def record_pid(app_id: str, pid: int) -> None:
    """Remember that this session owns *pid* (killed at next start if we crash)."""
    if pid <= 0:
        return
    with _pid_file_lock:
        records = [r for r in _read_pid_file() if int(r.get("pid", 0)) != pid]
        records.append({"app": app_id, "exe": EXE_NAMES.get(app_id, ""), "pid": int(pid),
                        "create_time": process_create_time(pid), "session": os.getpid(),
                        "recorded_at": time.time()})
        _write_pid_file(records)


def forget_pid(pid: int) -> None:
    """Drop *pid* from the record file (after a clean ``Quit`` or a kill)."""
    if pid <= 0:
        return
    with _pid_file_lock:
        records = _read_pid_file()
        remaining = [r for r in records if int(r.get("pid", 0)) != pid]
        if len(remaining) != len(records):
            _write_pid_file(remaining)


def recorded_pids() -> list[dict[str, Any]]:
    with _pid_file_lock:
        return _read_pid_file()


def cleanup_orphans(*, force: bool = False) -> list[int]:
    """Kill Office processes a crashed session owned; returns the PIDs actually killed.

    A record is only acted on when the recording session is gone *and* the live process still
    matches the recorded create time *and* its executable name is the recorded Office binary, so a
    PID that has been reused by something else is never touched.  Records of a still-running
    session (including this one) are kept untouched.
    """
    global _orphans_cleaned
    with _pid_file_lock:
        if _orphans_cleaned and not force:
            return []
        _orphans_cleaned = True
        records = _read_pid_file()
        if not records:
            return []
        killed: list[int] = []
        keep: list[dict[str, Any]] = []
        for record in records:
            pid = int(record.get("pid", 0) or 0)
            session = int(record.get("session", 0) or 0)
            if session and (session == os.getpid() or pid_alive(session)):
                keep.append(record)          # this or another live session owns the instance
                continue
            if pid <= 0 or pid == os.getpid():
                continue                     # never touch ourselves; the record is dropped
            recorded_create = float(record.get("create_time", 0.0) or 0.0)
            actual_create = process_create_time(pid)
            name_matches = process_name(pid).lower() == str(record.get("exe", "")).lower()
            if pid_alive(pid) and name_matches and actual_create \
                    and abs(actual_create - recorded_create) < 1.0 and kill_pid(pid):
                killed.append(pid)
                log.info("killed orphaned %s (pid %s) from session %s", record.get("exe", "?"), pid, session)
        _write_pid_file(keep)
        return killed


# --------------------------------------------------------------------------- #
# Mark-of-the-Web safe scratch copies (Section 4.10 rule 5)
# --------------------------------------------------------------------------- #

def zone_identifier_path(path: Path | str) -> Path:
    return Path(str(path) + ZONE_IDENTIFIER)


def has_zone_identifier(path: Path | str) -> bool:
    """True when the file carries a Mark-of-the-Web (``Zone.Identifier`` stream)."""
    if os.name != "nt":
        return False
    try:
        return zone_identifier_path(path).exists()
    except OSError:
        return False


def strip_zone_identifier(path: Path | str) -> bool:
    """Delete the ``Zone.Identifier`` stream of *path*; returns whether one was removed."""
    if os.name != "nt":
        return False
    stream = zone_identifier_path(path)
    try:
        if not stream.exists():
            return False
        stream.unlink()
    except OSError as exc:
        log.debug("cannot strip Zone.Identifier of %s: %s", path, exc)
        return False
    return True


def is_network_path(path: Path | str) -> bool:
    """True for UNC paths and mapped network drives."""
    text = str(path)
    if text.startswith(("\\\\", "//")):
        return True
    if os.name != "nt":
        return False
    drive = Path(text).drive or Path.cwd().drive
    if not drive:
        return False
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")) == DRIVE_REMOTE
    except Exception:  # pragma: no cover - defensive
        return False


def needs_scratch_copy(path: Path | str) -> bool:
    """Rule 5: non-ASCII, longer than 200 characters, on a network drive, or MOTW-tagged."""
    text = str(path)
    return (not text.isascii()) or len(text) > SCRATCH_PATH_LIMIT or is_network_path(text) \
        or has_zone_identifier(text)


def scratch_copy(ctx: ConvertContext, path: Path | str, *, always: bool = False) -> Path:
    """The path Office should open: *path* itself, or an ASCII scratch copy without the MOTW."""
    source = Path(path)
    if not always and not needs_scratch_copy(source):
        return source
    target = ctx.scratch(source.suffix or ".tmp")
    shutil.copyfile(paths.fs_path(source), paths.fs_path(target))
    strip_zone_identifier(target)          # CopyFile2 carries alternate data streams along
    ctx.log.debug("office: using scratch copy %s for %s", target.name, source.name)
    return target


def scratch_output(ctx: ConvertContext, suffix: str) -> Path:
    """Where an Office export writes (short ASCII path); the engine commits it afterwards."""
    return ctx.scratch(suffix)


#: Signature of an OLE compound file (CFB) - the container of legacy Office files and of encrypted OOXML.
CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
#: Directory entry names (UTF-16LE) of the streams an "Encrypt with Password" OOXML file is made of.
ENCRYPTED_OOXML_STREAMS = ("EncryptionInfo".encode("utf-16-le"), "EncryptedPackage".encode("utf-16-le"))
_SCAN_CHUNK = 1 << 20


def is_encrypted_ooxml(path: Path | str) -> bool:
    """True when *path* is a password-encrypted ``docx`` / ``xlsx`` / ``pptx`` (and their variants).

    Office does not encrypt *inside* the zip: an encrypted OOXML file is an OLE compound file that
    holds an ``EncryptionInfo`` and an ``EncryptedPackage`` stream.  Both names are looked for in the
    compound file's directory, so a legacy ``.doc`` / ``.xls`` (also CFB) is never a false positive.
    Opening such a file without a password either fails or - PowerPoint - shows a password prompt that
    blocks the hidden instance until the watchdog kills it, so the converters check first.
    """
    pending = set(ENCRYPTED_OOXML_STREAMS)
    overlap = max(len(name) for name in pending) - 1
    try:
        with Path(paths.fs_path(Path(path))).open("rb") as handle:
            if handle.read(len(CFB_MAGIC)) != CFB_MAGIC:
                return False
            tail = b""
            while pending:
                chunk = handle.read(_SCAN_CHUNK)
                if not chunk:
                    break
                window = tail + chunk
                pending = {name for name in pending if name not in window}
                tail = window[-overlap:]
    except OSError:
        return False
    return not pending


def _refuse_encrypted(path: Path | str, password: str | None, *, hint: str = "", option: str = "password") -> None:
    """Fail fast with ``office_password`` for an encrypted OOXML file opened without a password."""
    if not password and is_encrypted_ooxml(path):
        raise errors.office_password(f"{path}: encrypted Office Open XML package", hint=hint, option=option)


def com_path(path: Path | str) -> str:
    r"""The string form Office accepts: absolute, without the ``\\?\`` long-path prefix.

    Office resolves a relative path against *its own* working directory (verified: Excel answers
    "Sorry, we couldn't find ..."), and it rejects the extended-length prefix outright - which is
    exactly why :func:`needs_scratch_copy` moves long paths to the scratch folder first.
    """
    return paths.strip_long_prefix(str(Path(path).absolute()))


# --------------------------------------------------------------------------- #
# The applications
# --------------------------------------------------------------------------- #

class OfficeApp:
    """One Office automation server, owned by exactly one STA lane."""

    app_id: ClassVar[str] = ""
    progid: ClassVar[str] = ""
    exe_name: ClassVar[str] = ""
    backend_id: ClassVar[str] = ""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self.settings = settings
        self.app: Any = None
        self.owned_pid: int | None = None
        self._saved: dict[str, Any] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------- state
    @property
    def label(self) -> str:
        return APP_LABELS.get(self.app_id, self.app_id.title())

    @property
    def running(self) -> bool:
        return self.app is not None

    @property
    def owned(self) -> bool:
        return self.owned_pid is not None

    def _timeout(self, timeout: float | None = None) -> float:
        if timeout is not None:
            return float(timeout)
        value = getattr(self.settings, "office_timeout_s", DEFAULT_TIMEOUT_S)
        try:
            return float(value)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT_S

    # ----------------------------------------------------------- lifetime
    def start(self) -> None:
        """Create the COM server (rule 2) and configure it; a no-op when already running."""
        with self._lock:
            if self.app is not None:
                return
            if not is_registered(self.app_id):
                raise errors.backend_missing(self.backend_id)
            try:
                import comtypes.client
            except ImportError as exc:
                raise errors.backend_missing(self.backend_id) from exc
            before = pids_of(self.exe_name)
            started = time.monotonic()
            try:
                app = comtypes.client.CreateObject(self.progid, dynamic=True)
            except Exception as exc:
                raise errors.map_exception(exc, self.backend_id) from exc
            after = pids_of(self.exe_name)
            new = after - before
            self.app = app
            self.owned_pid = next(iter(new)) if len(new) == 1 else None
            if self.owned_pid is not None:
                record_pid(self.app_id, self.owned_pid)
            log.info("%s started in %.1fs (owned_pid=%s)", self.label, time.monotonic() - started,
                     self.owned_pid)
            try:
                self.configure()
            except Exception as exc:      # a failed tweak must not lose the instance
                log.warning("%s: configure failed: %s", self.label, exc)

    def ensure_started(self) -> OfficeApp:
        """Start on first use and return ``self`` (rule 4: one instance per batch)."""
        if self.app is None:
            self.start()
        return self

    def configure(self) -> None:
        """Hide the app and silence dialogs (subclasses implement the app-specific part)."""

    def restore(self) -> None:
        """Undo :meth:`configure` on an attached (not owned) instance."""
        if self.app is None or not self._saved:
            self._saved.clear()
            return
        for name, value in list(self._saved.items()):
            self._set(name, value, remember=False)
        self._saved.clear()

    def quit(self) -> None:
        """Quit an owned instance (rule 9); an attached one is only restored."""
        with self._lock:
            app = self.app
            pid = self.owned_pid
            if app is None:
                if pid is not None:
                    forget_pid(pid)
                    self.owned_pid = None
                return
            if not self.owned:
                self.restore()
                self.app = None
                del app
                gc.collect()
                return
            # Release every stale proxy (documents, collections, ranges) while the server is still
            # alive: releasing them afterwards goes through the RPC layer of a dead process.
            self.app = None
            self._saved.clear()
            gc.collect()
            try:
                app.Quit()
            except Exception as exc:
                log.debug("%s: Quit() raised: %s", self.label, exc)
            # An Office server does not terminate inside Quit(): it exits once the last automation
            # reference is released, so the normal path must release the proxy (below).  When the
            # process is ALREADY gone - the watchdog killed it, or a previous quit took effect -
            # releasing the proxy makes the RPC runtime raise a Windows structured exception
            # (0x800706BE / 0x800706BA / 0x80010108) that Python cannot catch, so the pointer is
            # detached instead.  The check is deliberately immediate: waiting here would stall
            # every quit by the grace period, because the server cannot exit while we hold it.
            gone = pid is not None and not pid_alive(pid)
            if gone:
                detach_com_pointer(app)
            del app
            gc.collect()              # the server exits here, once its last reference is gone
            if pid is not None:
                if not gone and not wait_for_exit(pid, QUIT_WAIT_S):
                    log.info("%s (pid %s) survived Quit(); killing it", self.label, pid)
                    kill_pid(pid)
                forget_pid(pid)
            self.owned_pid = None

    def kill(self) -> None:
        """Kill the owned process immediately (watchdog path; safe from any thread)."""
        pid = self.owned_pid
        app = self.app                # keep the proxy alive until after the kill, then detach it
        self.app = None
        self._saved.clear()
        self.owned_pid = None
        if pid is None:
            del app
            gc.collect()
            return
        log.warning("%s: killing owned pid %s", self.label, pid)
        kill_pid(pid)
        forget_pid(pid)
        if app is not None and not pid_alive(pid):
            detach_com_pointer(app)
        del app
        gc.collect()

    # --------------------------------------------------------------- calls
    def call(self, fn: Callable[[], T], *, timeout: float | None = None,
             retries: int = CALL_REJECTED_RETRIES, cancel: CancelToken | None = None) -> T:
        """Run *fn* on this STA thread under the per-call watchdog (rules 7 and 8).

        ``RPC_E_CALL_REJECTED`` (Office busy, a dialog is open) is retried *retries* times with a
        1 s backoff.  When the watchdog expires an owned instance is killed - the blocked call then
        raises "RPC server unavailable" and is reported as a timeout; an attached instance can only
        have its cancel token tripped.
        """
        budget = self._timeout(timeout)
        attempt = 0
        while True:
            expired = threading.Event()
            timer: threading.Timer | None = None
            if budget > 0:
                timer = threading.Timer(budget, self._on_call_timeout, args=(expired, cancel))
                timer.daemon = True
                timer.start()
            try:
                return fn()
            except Exception as exc:
                if expired.is_set():
                    raise errors.timeout(self.label, budget, backend=self.backend_id) from exc
                hresult = errors.com_hresult(exc)
                if hresult == errors.HRESULT_CALL_REJECTED and attempt < retries:
                    attempt += 1
                    log.info("%s is busy (call rejected); retry %s/%s in %.0fs", self.label, attempt,
                             retries, CALL_REJECTED_BACKOFF_S)
                    time.sleep(CALL_REJECTED_BACKOFF_S)
                    continue
                raise
            finally:
                if timer is not None:
                    timer.cancel()

    def _on_call_timeout(self, expired: threading.Event, cancel: CancelToken | None) -> None:
        expired.set()
        log.warning("%s did not respond within the call timeout", self.label)
        if self.owned:
            self.kill()
        elif cancel is not None:
            cancel.trip("timeout")

    # ---------------------------------------------------------- attributes
    def _set(self, name: str, value: Any, *, remember: bool = True) -> None:
        """Assign ``app.<dotted.name> = value``, remembering the old value of an attached instance."""
        target = self.app
        if target is None:
            return
        parts = name.split(".")
        try:
            for part in parts[:-1]:
                target = getattr(target, part)
            if remember and not self.owned and name not in self._saved:
                self._saved[name] = getattr(target, parts[-1])
            setattr(target, parts[-1], value)
        except Exception as exc:
            log.debug("%s: cannot set %s: %s", self.label, name, exc)

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} running={self.running} owned_pid={self.owned_pid}>"


class WordApp(OfficeApp):
    """``Word.Application`` (rule 3: hidden, no alerts, macros disabled)."""

    app_id = "word"
    progid = PROGIDS["word"]
    exe_name = EXE_NAMES["word"]
    backend_id = BACKEND_IDS["word"]

    def configure(self) -> None:
        self._set("Visible", False)
        self._set("DisplayAlerts", WD.wdAlertsNone)
        self._set("AutomationSecurity", MSO.msoAutomationSecurityForceDisable)
        self._set("Options.SaveNormalPrompt", False)

    def open_document(self, path: Path | str, *, read_only: bool = True, password: str | None = None,
                      timeout: float | None = None, cancel: CancelToken | None = None) -> Any:
        """``Documents.Open`` read-only and window-less (rule 6), positional as COM requires.

        Argument order: ``FileName, ConfirmConversions, ReadOnly, AddToRecentFiles, PasswordDocument,
        PasswordTemplate, Revert, WritePasswordDocument, WritePasswordTemplate, Format, Encoding, Visible``.
        """
        _refuse_encrypted(path, password)
        self.ensure_started()
        target = com_path(path)
        return self.call(
            lambda: self.app.Documents.Open(target, False, bool(read_only), False, password or "", "",
                                            False, "", "", 0, MSO.msoEncodingUTF8, False),
            timeout=timeout, cancel=cancel)

    def close_document(self, document: Any) -> None:
        if document is None:
            return
        try:
            document.Close(WD.wdDoNotSaveChanges)
        except Exception as exc:
            log.debug("Word: closing the document failed: %s", exc)


class PowerPointApp(OfficeApp):
    """``PowerPoint.Application`` - ``Visible`` is NEVER assigned (rule 3)."""

    app_id = "powerpoint"
    progid = PROGIDS["powerpoint"]
    exe_name = EXE_NAMES["powerpoint"]
    backend_id = BACKEND_IDS["powerpoint"]

    def configure(self) -> None:
        # NEVER assign Visible here: PowerPoint answers "Hiding the application window is not allowed".
        self._set("DisplayAlerts", PP.ppAlertsNone)
        self._set("AutomationSecurity", MSO.msoAutomationSecurityForceDisable)
        if self.owned and getattr(self.settings, "minimize_office_windows", False):
            self.minimize_windows()

    def minimize_windows(self) -> int:
        """Minimize the top-level windows of the owned PowerPoint process; returns how many."""
        pid = self.owned_pid
        if pid is None or os.name != "nt":
            return 0
        try:
            import win32con
            import win32gui
            import win32process
        except ImportError:
            return 0
        count = 0

        def visit(hwnd: int, _param: Any) -> bool:
            nonlocal count
            try:
                _tid, wpid = win32process.GetWindowThreadProcessId(hwnd)
                if wpid == pid and win32gui.IsWindowVisible(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
                    count += 1
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(visit, None)
        except Exception as exc:
            log.debug("PowerPoint: EnumWindows failed: %s", exc)
        return count

    def open_presentation(self, path: Path | str, *, read_only: bool = True,
                          timeout: float | None = None, cancel: CancelToken | None = None) -> Any:
        """``Presentations.Open`` read-only and window-less (rule 6), positional as COM requires.

        Argument order: ``FileName, ReadOnly, Untitled, WithWindow`` (all ``msoTrue`` / ``msoFalse``).
        There is no password option for presentations: an encrypted deck is refused before PowerPoint
        can show its password prompt.
        """
        _refuse_encrypted(path, None, hint=t("office.err.password_ppt_hint"), option="")
        self.ensure_started()
        target = com_path(path)
        read = MSO.msoTrue if read_only else MSO.msoFalse
        return self.call(
            lambda: self.app.Presentations.Open(target, read, MSO.msoFalse, MSO.msoFalse),
            timeout=timeout, cancel=cancel)

    def close_presentation(self, presentation: Any) -> None:
        if presentation is None:
            return
        try:
            presentation.Close()
        except Exception as exc:
            log.debug("PowerPoint: closing the presentation failed: %s", exc)


class ExcelApp(OfficeApp):
    """``Excel.Application`` (rule 3)."""

    app_id = "excel"
    progid = PROGIDS["excel"]
    exe_name = EXE_NAMES["excel"]
    backend_id = BACKEND_IDS["excel"]

    def configure(self) -> None:
        self._set("Visible", False)
        self._set("DisplayAlerts", False)
        self._set("AutomationSecurity", MSO.msoAutomationSecurityForceDisable)
        self._set("ScreenUpdating", False)
        self._set("AskToUpdateLinks", False)

    def open_workbook(self, path: Path | str, *, read_only: bool = True, password: str | None = None,
                      timeout: float | None = None, cancel: CancelToken | None = None) -> Any:
        """``Workbooks.Open`` read-only without link updates (rule 6), positional as COM requires.

        Argument order: ``Filename, UpdateLinks, ReadOnly, Format, Password`` (``None`` skips a slot).
        """
        _refuse_encrypted(path, password)
        self.ensure_started()
        target = com_path(path)
        if password:
            return self.call(lambda: self.app.Workbooks.Open(target, 0, bool(read_only), None, password),
                             timeout=timeout, cancel=cancel)
        return self.call(lambda: self.app.Workbooks.Open(target, 0, bool(read_only)),
                         timeout=timeout, cancel=cancel)

    def close_workbook(self, workbook: Any) -> None:
        if workbook is None:
            return
        try:
            workbook.Close(False)
        except Exception as exc:
            log.debug("Excel: closing the workbook failed: %s", exc)


APP_CLASSES: dict[str, type[OfficeApp]] = {
    "word": WordApp,
    "powerpoint": PowerPointApp,
    "excel": ExcelApp,
}


def create_app(app_id: str, settings: AppSettings | None = None) -> OfficeApp:
    """A (not yet started) :class:`OfficeApp` for ``"word"`` / ``"powerpoint"`` / ``"excel"``."""
    return APP_CLASSES[normalize_app_id(app_id)](settings)


# --------------------------------------------------------------------------- #
# STA lane wiring
# --------------------------------------------------------------------------- #

class OfficeLane:
    """Holds the live :class:`OfficeApp` of one STA lane and exposes the lane hooks.

    ``provider`` is what :meth:`offconv.core.converter.ConvertContext.office` calls: the instance is
    created on first use, reused for the whole batch, quit when the lane has been idle for
    ``settings.office_idle_quit_s`` and at engine shutdown.
    """

    def __init__(self, app_id: str, settings: AppSettings | None = None) -> None:
        self.app_id = normalize_app_id(app_id)
        self.settings = settings
        self.app: OfficeApp | None = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------- hooks
    def provider(self, requested: str) -> OfficeApp:
        """``ctx.office(app_id)`` - the live application of this lane."""
        try:
            wanted = normalize_app_id(requested)
        except ValueError as exc:
            raise ConversionError(t("err.office_not_available", app=str(requested)),
                                  hint=t("err.office_not_available_hint"), kind="backend_missing",
                                  code="backend_missing") from exc
        if wanted != self.app_id:
            raise ConversionError(t("err.office_wrong_lane", app=APP_LABELS[wanted],
                                    lane=APP_LABELS[self.app_id]), kind="backend_missing",
                                  code="backend_missing")
        with self._lock:
            if self.app is None:
                self.app = create_app(self.app_id, self.settings)
            app = self.app
        app.ensure_started()
        return app

    def reset(self) -> None:
        """Automatic-retry hook: quit the instance so the next use starts a fresh one."""
        with self._lock:
            app, self.app = self.app, None
        if app is not None:
            log.info("%s lane: resetting the instance before a retry", self.app_id)
            app.quit()

    def force_kill(self) -> None:
        """``cancel(force=True)`` / watchdog: kill the owned process from any thread."""
        with self._lock:
            app = self.app
            self.app = None
        if app is not None:
            app.kill()

    def shutdown(self) -> None:
        """Engine shutdown: quit the owned instance (attached ones are only restored)."""
        self.reset()

    def idle(self) -> None:
        """``office_idle_quit_s`` elapsed with nothing running on this lane."""
        with self._lock:
            running = self.app is not None and self.app.running
        if running:
            log.info("%s lane: idle, quitting the instance", self.app_id)
        self.reset()

    @property
    def owned_pid(self) -> int | None:
        app = self.app
        return app.owned_pid if app is not None else None


def attach_lane(lane: Lane, app_id: str, settings: AppSettings | None = None) -> OfficeLane:
    """Install the Office hooks (provider / reset / force_kill / shutdown / idle) on *lane*."""
    holder = OfficeLane(app_id, settings)
    lane.hooks.provider = holder.provider
    lane.hooks.reset = holder.reset
    lane.hooks.force_kill = holder.force_kill
    lane.hooks.shutdown = holder.shutdown
    lane.hooks.idle = holder.idle
    return holder


def attach_lanes(lanes: Mapping[str, Lane], settings: AppSettings | None = None) -> dict[str, OfficeLane]:
    """Wire every ``office.*`` STA lane and clean up orphans of a crashed session (once per process)."""
    try:
        cleanup_orphans()
    except Exception as exc:      # orphan cleanup must never block startup
        log.debug("orphan cleanup failed: %s", exc)
    attached: dict[str, OfficeLane] = {}
    for name, lane in lanes.items():
        if not name.startswith("office."):
            continue
        try:
            app_id = normalize_app_id(name)
        except ValueError:
            continue
        attached[name] = attach_lane(lane, app_id, settings)
    return attached
