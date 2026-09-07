"""Fixtures shared by the backend tests: a real :class:`ConvertContext` on a temp folder."""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(planned_outputs=[...]) -> ConvertContext`` writing into ``tmp_path/work``."""
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken

    created: list[ConvertContext] = []

    def _make(planned_outputs: list[Path] | None = None, *, job_id: str = "TESTJOB1",
              timeout_s: float | None = None, cancel: CancelToken | None = None) -> ConvertContext:
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        ctx = ConvertContext(
            job_id=job_id, step_index=0, step_count=1, cancel=cancel or CancelToken(),
            log=applog.job_logger(job_id), tmpdir=tmpdir, settings=app_settings, backends=fake_backends,
            planned_outputs=list(planned_outputs or []), timeout_s=timeout_s,
            progress_cb=lambda fraction, message: progress_log.append((fraction, message)),
        )
        created.append(ctx)
        return ctx

    progress_log: list[tuple[float | None, str]] = []
    _make.progress = progress_log        # type: ignore[attr-defined]
    _make.contexts = created             # type: ignore[attr-defined]
    return _make
