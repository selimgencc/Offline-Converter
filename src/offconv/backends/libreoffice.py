"""LibreOffice backend - probe only in v2.0 (the headless converter is v2.1, Section 5.1).

Nothing here launches ``soffice``: the probe just answers "is a LibreOffice installation
present", so the Backends dialog and ``offconv doctor`` can report the tier-2 Office route
as available or missing.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from offconv.core import errors, procs
from offconv.core.backends import ProbeResult

if TYPE_CHECKING:  # pragma: no cover - typing only
    from offconv.core.settings import AppSettings

log = logging.getLogger("offconv.backends.libreoffice")

BACKEND_ID = "libreoffice"
EXE_NAME = "soffice.exe" if os.name == "nt" else "soffice"
VERSION_TIMEOUT_S = 15.0
_VERSION_RE = re.compile(r"LibreOffice\s+(?P<version>[\d.]+)", re.IGNORECASE)


def program_dirs() -> list[Path]:
    """Standard installation folders searched after ``settings.soffice_path`` and ``PATH``."""
    candidates: list[Path] = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        root = os.environ.get(env)
        if root:
            candidates.append(Path(root) / "LibreOffice" / "program")
    if os.name != "nt":
        candidates += [Path("/usr/bin"), Path("/usr/local/bin"), Path("/opt/libreoffice/program")]
    return candidates


def find_soffice(settings: AppSettings | None = None) -> Path | None:
    """Locate ``soffice`` (settings path -> ``PATH`` -> the standard program folders)."""
    configured = str(getattr(settings, "soffice_path", "") or "")
    if configured:
        candidate = Path(configured)
        if candidate.is_dir():
            candidate = candidate / EXE_NAME
        if candidate.is_file():
            return candidate
    which = shutil.which("soffice")
    if which:
        return Path(which)
    for folder in program_dirs():
        candidate = folder / EXE_NAME
        if candidate.is_file():
            return candidate
    return None


def probe(settings: AppSettings | None = None) -> ProbeResult:
    """Probe for the optional tier-2 Office route."""
    exe = find_soffice(settings)
    if exe is None:
        return ProbeResult(False, reason=f"backend.missing.{BACKEND_ID}")
    version = ""
    try:
        completed = procs.run([exe, "--version"], timeout=VERSION_TIMEOUT_S, check=False, stderr_tail=20)
        match = _VERSION_RE.search(f"{completed.stdout}\n{completed.stderr}")
        version = match.group("version") if match else ""
    except (OSError, errors.ProcessError, errors.ProcessTimeout) as exc:
        log.debug("soffice --version failed: %s", exc)
    return ProbeResult(True, version=version, path=str(exe))


def available(settings: AppSettings | None = None) -> bool:
    return find_soffice(settings) is not None
