"""bsdtar backend: the Windows built-in ``C:\\Windows\\System32\\tar.exe`` (libarchive).

Used for the formats no pure-Python reader covers (rar, cbr, iso, cab, tar.zst).  Only
listing and extraction are exposed - archive *creation* stays with ``zipfile`` / ``tarfile``
/ ``py7zr`` (Section 5.9).
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offconv.core import errors, procs
from offconv.core.backends import ProbeResult

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends.bsdtar")

BACKEND_ID = "bsdtar"
VERSION_TIMEOUT_S = 10.0
DEFAULT_TIMEOUT_S = 600.0
_VERSION_RE = re.compile(r"bsdtar\s+(?P<version>[\d.]+)")
_LIBARCHIVE_RE = re.compile(r"libarchive\s+(?P<version>[\d.]+)")

#: Formats that need bsdtar because no bundled Python reader handles them.
BSDTAR_ONLY: frozenset[str] = frozenset({"rar", "cbr", "iso", "cab", "tar.zst", "zst"})


def tar_exe() -> Path:
    """``%SystemRoot%\\System32\\tar.exe`` (the absolute path, never a ``PATH`` lookup)."""
    root = os.environ.get("SYSTEMROOT") or "C:/Windows"
    return Path(root) / "System32" / "tar.exe"


def available() -> bool:
    return probe().available


def probe(settings: AppSettings | None = None) -> ProbeResult:
    """``tar --version`` must mention ``bsdtar`` (Section 4.3)."""
    exe = tar_exe()
    if not exe.is_file():
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}")
    try:
        completed = procs.run([exe, "--version"], timeout=VERSION_TIMEOUT_S, check=False, stderr_tail=20)
    except (OSError, errors.ProcessError, errors.ProcessTimeout) as exc:
        log.debug("tar.exe cannot be executed: %s", exc)
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}", extra={"error": str(exc)})
    text = f"{completed.stdout}\n{completed.stderr}"
    if "bsdtar" not in text.lower():
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}",
                           extra={"output": text.strip()[:200]})
    version = _VERSION_RE.search(text)
    libarchive = _LIBARCHIVE_RE.search(text)
    return ProbeResult(True, version=version.group("version") if version else "",
                       path=str(exe),
                       extra={"libarchive": libarchive.group("version") if libarchive else ""})


def require(settings: AppSettings | None = None) -> Path:
    """The tar executable, or a user-facing "needs bsdtar" error."""
    result = probe(settings)
    if not result.available:
        raise errors.backend_missing(BACKEND_ID)
    return Path(result.path)


def _run(args: Sequence[Any], *, cancel: Any | None = None, timeout: float | None = None,
         cwd: Path | None = None) -> Any:
    try:
        return procs.run(args, cancel=cancel, timeout=timeout, check=True, cwd=cwd, stderr_tail=60)
    except (errors.ProcessError, errors.ProcessTimeout, OSError) as exc:
        raise errors.map_exception(exc, BACKEND_ID) from exc


def list_entries(archive: Path | str, *, cancel: Any | None = None,
                 timeout: float | None = VERSION_TIMEOUT_S * 6) -> list[str]:
    """Entry names inside *archive* (``tar -tf``)."""
    exe = require()
    completed = _run([exe, "-tf", str(archive)], cancel=cancel, timeout=timeout)
    return [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]


def extract(archive: Path | str, dest: Path | str, *, members: Sequence[str] = (),
            cancel: Any | None = None, timeout: float | None = DEFAULT_TIMEOUT_S,
            strip_components: int | None = None, verbose: bool = False) -> Path:
    """Extract *archive* into *dest* (``tar -xf ... -C dest``); cancel kills the process tree.

    ``tar.exe`` refuses ``\\\\?\\`` prefixed arguments, so the destination is created here and
    passed as a plain path; long output paths are handled by the caller (extract into
    ``ctx.tmpdir`` and let the engine commit).
    """
    exe = require()
    target = Path(dest)
    target.mkdir(parents=True, exist_ok=True)
    args: list[Any] = [exe, "-xf", str(archive), "-C", str(target)]
    if strip_components:
        args += ["--strip-components", str(int(strip_components))]
    if verbose:
        args.append("-v")
    args += [str(m) for m in members]
    _run(args, cancel=cancel, timeout=timeout)
    return target
