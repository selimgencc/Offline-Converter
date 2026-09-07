"""Backends and probes: which engines are available on this machine (Section 4.3).

Pure-Python backends are probed here with ``importlib``.  External tools
(ffmpeg, Office, bsdtar, LibreOffice) delegate to ``offconv.backends.<module>.probe``
which is imported lazily; when that module is not present the backend is
simply reported as missing.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends")

ProbeFn = Callable[["AppSettings"], "ProbeResult"]


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of probing one backend."""

    available: bool
    version: str = ""
    path: str = ""
    reason: str = ""              # i18n key when unavailable: "backend.missing.ffmpeg"
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"available": self.available, "version": self.version, "path": self.path, "reason": self.reason,
                "extra": dict(self.extra)}


@dataclass(frozen=True)
class Backend:
    """A probeable engine."""

    id: str
    probe: ProbeFn
    install_hint: str             # i18n key: "backend.hint.ffmpeg"
    label: str                    # i18n key: "backend.label.ffmpeg"


# --------------------------------------------------------------------------- #
# Probe implementations
# --------------------------------------------------------------------------- #

def _dist_version(*names: str) -> str:
    for name in names:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return ""


def _find_spec(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _probe_module(backend_id: str, module: str, *dist_names: str) -> ProbeFn:
    def probe(settings: AppSettings) -> ProbeResult:
        if not _find_spec(module):
            return ProbeResult(False, reason=f"backend.missing.{backend_id}")
        spec = importlib.util.find_spec(module)
        origin = spec.origin if spec and spec.origin else ""
        return ProbeResult(True, version=_dist_version(*dist_names), path=origin)

    return probe


def _probe_pillow_heif(settings: AppSettings) -> ProbeResult:
    try:
        import pillow_heif
    except ImportError:
        return ProbeResult(False, reason="backend.missing.pillow_heif")
    try:
        pillow_heif.register_heif_opener()
    except Exception as exc:  # pragma: no cover - broken wheel
        return ProbeResult(False, reason="backend.missing.pillow_heif", extra={"error": str(exc)})
    version = _dist_version("pillow-heif", "pillow_heif") or getattr(pillow_heif, "__version__", "")
    extra: dict[str, Any] = {}
    try:
        extra["libheif"] = str(pillow_heif.libheif_version())
    except Exception:
        pass
    return ProbeResult(True, version=version, path=getattr(pillow_heif, "__file__", ""), extra=extra)


def _probe_pillow(settings: AppSettings) -> ProbeResult:
    if not _find_spec("PIL"):
        return ProbeResult(False, reason="backend.missing.pillow")
    extra: dict[str, Any] = {}
    try:
        from PIL import features

        extra["features"] = {name: bool(features.check(name)) for name in ("webp", "avif", "jpg_2000", "libtiff")}
    except Exception:
        pass
    spec = importlib.util.find_spec("PIL")
    return ProbeResult(True, version=_dist_version("pillow"), path=spec.origin if spec and spec.origin else "",
                       extra=extra)


def _lazy_external(backend_id: str, module: str, arg: str | None = None) -> ProbeFn:
    """Probe through ``offconv.backends.<module>.probe`` (imported lazily); missing module = unavailable."""

    def probe(settings: AppSettings) -> ProbeResult:
        try:
            mod = importlib.import_module(f"offconv.backends.{module}")
        except ImportError:
            return ProbeResult(False, reason=f"backend.missing.{backend_id}")
        fn = getattr(mod, "probe", None)
        if fn is None:
            return ProbeResult(False, reason=f"backend.missing.{backend_id}")
        try:
            return fn(settings, arg) if arg is not None else fn(settings)
        except Exception as exc:
            log.warning("probe of %s failed: %s", backend_id, exc)
            return ProbeResult(False, reason=f"backend.missing.{backend_id}", extra={"error": str(exc)})

    return probe


def _lazy_or(backend_id: str, module: str, fallback: ProbeFn) -> ProbeFn:
    """Prefer ``offconv.backends.<module>.probe`` (richer ``extra``), fall back to the plain probe."""

    def probe(settings: AppSettings) -> ProbeResult:
        try:
            mod = importlib.import_module(f"offconv.backends.{module}")
            fn = getattr(mod, "probe", None)
            if fn is not None:
                return fn(settings)
        except ImportError:
            pass
        except Exception as exc:
            log.warning("probe of %s failed: %s", backend_id, exc)
        return fallback(settings)

    return probe


def _backend(bid: str, probe: ProbeFn) -> Backend:
    return Backend(bid, probe, f"backend.hint.{bid}", f"backend.label.{bid}")


BUILTIN_BACKENDS: tuple[Backend, ...] = (
    _backend("pymupdf", _lazy_or("pymupdf", "mupdf",
                                 _probe_module("pymupdf", "pymupdf", "pymupdf", "PyMuPDF"))),
    _backend("pillow", _lazy_or("pillow", "pillow", _probe_pillow)),
    _backend("pillow_heif", _probe_pillow_heif),
    _backend("ffmpeg", _lazy_external("ffmpeg", "ffmpeg")),
    _backend("office.word", _lazy_external("office.word", "office", "word")),
    _backend("office.powerpoint", _lazy_external("office.powerpoint", "office", "powerpoint")),
    _backend("office.excel", _lazy_external("office.excel", "office", "excel")),
    _backend("libreoffice", _lazy_external("libreoffice", "libreoffice")),
    _backend("bsdtar", _lazy_external("bsdtar", "bsdtar")),
    _backend("py7zr", _probe_module("py7zr", "py7zr", "py7zr")),
    _backend("pdf2docx", _probe_module("pdf2docx", "pdf2docx", "pdf2docx")),
    _backend("pymupdf4llm", _probe_module("pymupdf4llm", "pymupdf4llm", "pymupdf4llm")),
    _backend("pillow_jxl", _probe_module("pillow_jxl", "pillow_jxl", "pillow-jxl-plugin")),
)

BACKEND_IDS: tuple[str, ...] = tuple(b.id for b in BUILTIN_BACKENDS)
OFFICE_BACKENDS: tuple[str, ...] = ("office.word", "office.powerpoint", "office.excel")


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #

class BackendRegistry:
    """Caches probe results for the session; ``force`` lets tests pin a backend state."""

    def __init__(self, settings: AppSettings, backends: Iterable[Backend] = BUILTIN_BACKENDS) -> None:
        self.settings = settings
        self._backends: dict[str, Backend] = {b.id: b for b in backends}
        self._cache: dict[str, ProbeResult] = {}
        self._forced: dict[str, ProbeResult] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------ registry
    def ids(self) -> tuple[str, ...]:
        return tuple(self._backends)

    def get(self, backend_id: str) -> Backend:
        return self._backends[backend_id]

    def register(self, backend: Backend) -> None:
        with self._lock:
            self._backends[backend.id] = backend
            self._cache.pop(backend.id, None)

    def label(self, backend_id: str) -> str:
        from offconv.i18n import t

        backend = self._backends.get(backend_id)
        return t(backend.label) if backend else backend_id

    def install_hint(self, backend_id: str) -> str:
        from offconv.i18n import t

        backend = self._backends.get(backend_id)
        return t(backend.install_hint) if backend else ""

    # --------------------------------------------------------------- probes
    def status(self, backend_id: str, *, refresh: bool = False) -> ProbeResult:
        """Probe result for *backend_id* (cached per session; unknown ids are reported missing)."""
        with self._lock:
            if backend_id in self._forced:
                return self._forced[backend_id]
            if not refresh and backend_id in self._cache:
                return self._cache[backend_id]
            backend = self._backends.get(backend_id)
        if backend is None:
            return ProbeResult(False, reason="backend.missing.unknown", extra={"backend": backend_id})
        try:
            result = backend.probe(self.settings)
        except Exception as exc:
            log.warning("probe of %s raised: %s", backend_id, exc)
            result = ProbeResult(False, reason=f"backend.missing.{backend_id}", extra={"error": str(exc)})
        with self._lock:
            self._cache[backend_id] = result
        return result

    def available(self, ids: Iterable[str]) -> bool:
        return all(self.status(i).available for i in ids)

    def missing(self, ids: Iterable[str]) -> list[str]:
        return [i for i in ids if not self.status(i).available]

    def refresh_all(self) -> dict[str, ProbeResult]:
        """Clear the cache and probe every backend ("Re-detect")."""
        with self._lock:
            self._cache.clear()
        return {bid: self.status(bid) for bid in self._backends}

    def all_status(self) -> dict[str, ProbeResult]:
        return {bid: self.status(bid) for bid in self._backends}

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # ---------------------------------------------------------------- tests
    def force(self, backend_id: str, result: ProbeResult | bool | None) -> None:
        """Pin the state of *backend_id* (``True``/``False``/``ProbeResult``); ``None`` removes the pin."""
        with self._lock:
            if result is None:
                self._forced.pop(backend_id, None)
            elif isinstance(result, bool):
                self._forced[backend_id] = ProbeResult(result, version="forced" if result else "",
                                                       reason="" if result else f"backend.missing.{backend_id}")
            else:
                self._forced[backend_id] = result

    def clear_forced(self) -> None:
        with self._lock:
            self._forced.clear()
