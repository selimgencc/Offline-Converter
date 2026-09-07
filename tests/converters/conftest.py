"""Shared fixtures for the converter tests.

The media modules each grew their own ``ConvertContext`` factory; this is the one factory they
describe, so the next converter test does not need a fourth copy.  A module that needs something
special may still define its own ``make_ctx``: a module-level fixture shadows this one.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from offconv.core.converter import Arity


@pytest.fixture
def make_ctx(app_settings, fake_backends, tmp_path):
    """``make_ctx(final, arity=...) -> ConvertContext``; ``make_ctx.progress`` records every report.

    * *final* is the planned output: the file for ``ONE_TO_ONE`` / ``MANY_TO_ONE``, the output
      **folder** for ``ONE_TO_MANY``;
    * ``arity=Arity.ONE_TO_MANY`` attaches the :class:`~offconv.core.naming.OutputPlan` that
      ``ctx.multi_output()`` needs; ``extension``, ``file_template`` and ``fields`` shape the names
      it produces (``{stem}`` defaults to the folder name, as the engine's plan does);
    * ``cancel`` passes in a token the test can trip mid-conversion;
    * ``job_id`` names the scratch folder under ``tmp_path/work``.

    Usage::

        def test_something(make_ctx, tmp_path):
            ctx = make_ctx(tmp_path / "out.mp3")
            result = CONVERTER.convert(ctx, [src], "mp3", None, {})
            assert make_ctx.progress[-1][0] == 1.0
    """
    from offconv import log as applog
    from offconv.core.converter import ConvertContext
    from offconv.core.jobs import CancelToken
    from offconv.core.naming import OutputPlan

    progress: list[tuple[float | None, str]] = []

    def _make(final: Path | str, *, arity: Arity = Arity.ONE_TO_ONE, extension: str = "",
              cancel: Any = None, file_template: str = "{stem}_{index:03d}",
              fields: dict[str, Any] | None = None, job_id: str = "CONVJOB1",
              step_index: int = 0, step_count: int = 1,
              timeout_s: float | None = None) -> ConvertContext:
        final = Path(final)
        tmpdir = tmp_path / "work" / job_id
        tmpdir.mkdir(parents=True, exist_ok=True)
        plan = None
        if arity is Arity.ONE_TO_MANY:
            plan = OutputPlan((final,), Arity.ONE_TO_MANY, directory=final,
                              file_template=file_template, extension=extension,
                              fields={"stem": final.name, **(fields or {})})
        return ConvertContext(job_id=job_id, step_index=step_index, step_count=step_count,
                              cancel=cancel or CancelToken(), log=applog.job_logger(job_id),
                              tmpdir=tmpdir, settings=app_settings, backends=fake_backends,
                              planned_outputs=[final], output_plan=plan, timeout_s=timeout_s,
                              progress_cb=lambda fraction, message: progress.append((fraction, message)))

    _make.progress = progress            # type: ignore[attr-defined]
    return _make
