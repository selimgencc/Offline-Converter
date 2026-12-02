"""Converter contract: capabilities, fidelity, the convert context and result (Section 4.4)."""
from __future__ import annotations

import logging
import subprocess
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from offconv.core.errors import ConversionError
from offconv.core.options import OptionsSchema
from offconv.i18n import t

if TYPE_CHECKING:
    from offconv.core.backends import BackendRegistry
    from offconv.core.jobs import CancelToken
    from offconv.core.naming import OutputPlan, PlanContext
    from offconv.core.settings import AppSettings

LANES: tuple[str, ...] = ("cpu", "media", "io", "office.word", "office.powerpoint", "office.excel")
OFFICE_LANES: tuple[str, ...] = ("office.word", "office.powerpoint", "office.excel")


class Arity(str, Enum):
    ONE_TO_ONE = "1:1"
    MANY_TO_ONE = "n:1"
    ONE_TO_MANY = "1:n"


class Fidelity(IntEnum):
    BASIC = 1
    GOOD = 2
    NATIVE = 3

    @property
    def label_key(self) -> str:
        return f"fidelity.{self.name.lower()}"


@dataclass(frozen=True)
class Capability:
    """One edge of the format graph offered by a converter."""

    sources: frozenset[str]
    target: str
    op: str | None = None
    requires: tuple[str, ...] = ()
    arity: Arity = Arity.ONE_TO_ONE
    fidelity: Fidelity = Fidelity.NATIVE
    priority: int = 0
    lane: str = "cpu"
    hub: bool = False
    timeout_s: int | None = 600
    label: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.sources, frozenset):
            object.__setattr__(self, "sources", frozenset(self.sources))
        if self.lane not in LANES:
            raise ValueError(f"capability {self.target!r}: unknown lane {self.lane!r}")

    @property
    def is_office(self) -> bool:
        return self.lane in OFFICE_LANES


class ProgressParser(Protocol):
    """Turns one stdout line of a subprocess into a progress fraction (or ``None``)."""

    def __call__(self, line: str) -> float | None: ...


@dataclass
class ConvertResult:
    """What a converter hands back; the engine commits ``outputs`` to their final names.

    ``companions`` are folders that belong to the single output (the ``<page>_files`` folder of an
    HTML export): the engine commits them next to it under the output's final name and rewrites the
    page's references to them (:mod:`offconv.core.companions`).
    """

    outputs: list[Path]
    warnings: list[str] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    companions: list[Path] = field(default_factory=list)


class ConvertContext:
    """Per-step services for converters (progress, cancel, temp paths, subprocesses, Office apps)."""

    def __init__(self, *, job_id: str, step_index: int, step_count: int, cancel: CancelToken,
                 log: logging.LoggerAdapter, tmpdir: Path, settings: AppSettings, backends: BackendRegistry,
                 planned_outputs: list[Path], output_plan: OutputPlan | None = None,
                 progress_cb: Callable[[float | None, str], None] | None = None,
                 office_provider: Callable[[str], Any] | None = None, lane: str = "cpu",
                 timeout_s: float | None = None) -> None:
        self.job_id = job_id
        self.step_index = step_index
        self.step_count = step_count
        self.cancel = cancel
        self.log = log
        self.tmpdir = tmpdir
        self.settings = settings
        self.backends = backends
        self.planned_outputs = list(planned_outputs)
        self.output_plan = output_plan
        self.lane = lane
        self.timeout_s = timeout_s
        self._progress_cb = progress_cb
        self._office_provider = office_provider
        self._scratch_seq = 0
        self._lock = threading.Lock()
        self.last_progress: float | None = 0.0
        self.last_message: str = ""

    # ----------------------------------------------------------- progress
    def progress(self, fraction: float | None, message: str = "") -> None:
        """Report step progress (``None`` = indeterminate)."""
        if fraction is not None:
            fraction = max(0.0, min(1.0, float(fraction)))
        self.last_progress = fraction
        if message:
            self.last_message = message
        if self._progress_cb is not None:
            self._progress_cb(fraction, message)

    def check_cancel(self) -> None:
        """Raise :class:`~offconv.core.errors.Cancelled` when the job was cancelled."""
        self.cancel.check()

    @property
    def is_last_step(self) -> bool:
        return self.step_index >= self.step_count - 1

    # --------------------------------------------------------- subprocess
    def run(self, args: list[str], *, progress: ProgressParser | None = None, timeout: float | None = None,
            cwd: Path | None = None, env: dict[str, str] | None = None,
            check: bool = True) -> subprocess.CompletedProcess:
        """Run a subprocess cancel-aware (the process tree is killed when the job is cancelled)."""
        from offconv.core import procs

        hook: Callable[[str], None] | None = None
        if progress is not None:
            def hook(line: str) -> None:
                fraction = progress(line)
                if fraction is not None:
                    self.progress(fraction)

        return procs.run(args, cancel=self.cancel, progress=hook, timeout=timeout if timeout is not None else
                         self.timeout_s, cwd=cwd, env=env, check=check, log=self.log)

    # ------------------------------------------------------------- paths
    def scratch(self, suffix: str) -> Path:
        """ASCII-safe unique temp file path in ``tmpdir`` (``<jobid>-<n><suffix>``)."""
        if suffix and not suffix.startswith("."):
            suffix = "." + suffix
        with self._lock:
            self._scratch_seq += 1
            seq = self._scratch_seq
        self.tmpdir.mkdir(parents=True, exist_ok=True)
        return self.tmpdir / f"{self.job_id}-{seq:03d}{suffix}"

    def scratch_dir(self, name: str = "") -> Path:
        """A fresh sub-folder of ``tmpdir``."""
        with self._lock:
            self._scratch_seq += 1
            seq = self._scratch_seq
        path = self.tmpdir / f"{name or 'dir'}-{seq:03d}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def temp_output(self, final: Path) -> Path:
        """Sibling temp path next to *final* (a temp folder for ONE_TO_MANY directories; parents created)."""
        from offconv import paths
        from offconv.core import naming

        final = Path(final)
        plan = self.output_plan
        if plan is not None and plan.directory is not None and Path(final) == plan.directory:
            temp = Path(paths.fs_path(naming.temp_dir_sibling(final, self.job_id)))
            temp.mkdir(parents=True, exist_ok=True)
            return temp
        temp = Path(paths.fs_path(naming.temp_sibling(final, self.job_id)))
        temp.parent.mkdir(parents=True, exist_ok=True)
        return temp

    def multi_output(self, index: int, **fields: Any) -> Path:
        """ONE_TO_MANY: temp path of the *index*-th output file inside the job's temp folder."""
        plan = self.output_plan
        if plan is None or plan.directory is None:
            raise ConversionError(t("err.generic"), detail="multi_output() used on a single-output job",
                                  kind="generic")
        folder = self.temp_output(plan.directory)
        return folder / plan.multi_name(index, **fields)

    # ------------------------------------------------------------ office
    def office(self, app_id: str) -> Any:
        """The :class:`OfficeApp` of this STA lane (``"word"`` / ``"powerpoint"`` / ``"excel"``).

        The engine fills ``office_provider`` from ``StaLane.hooks.provider``; ``offconv.backends.office``
        attaches that hook.  Until then (or off the matching lane) a clear error is raised.
        """
        if self._office_provider is None:
            raise ConversionError(t("err.office_not_available", app=app_id), hint=t("err.office_not_available_hint"),
                                  kind="backend_missing", code="office_not_wired")
        return self._office_provider(app_id)


class Converter(ABC):
    """Base class of every converter module entry (``CONVERTERS`` list)."""

    id: ClassVar[str]
    name: ClassVar[str]                                     # i18n key
    capabilities: ClassVar[tuple[Capability, ...]] = ()
    options: ClassVar[OptionsSchema] = OptionsSchema(())
    chain_options: ClassVar[OptionsSchema] = OptionsSchema(())   # exposed when used as a chain's first step

    @abstractmethod
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult: ...

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        """i18n warning keys shown before Start."""
        return []

    def estimate(self, inputs: list[Path]) -> float:
        """Progress weight of a job (default: total input size)."""
        from offconv import paths

        total = 0.0
        for p in inputs:
            try:
                total += Path(paths.fs_path(p)).stat().st_size
            except OSError:
                pass
        return float(total)

    def output_plan(self, ctx_plan: PlanContext) -> OutputPlan:
        """Override for custom ONE_TO_MANY naming (Section 4.7)."""
        return ctx_plan.default_plan()

    def capability_for(self, source: str, target: str, op: str | None = None) -> Capability | None:
        for cap in self.capabilities:
            if source in cap.sources and cap.target == target and cap.op == op:
                return cap
        return None

    def __repr__(self) -> str:
        return f"<Converter {self.id}>"
