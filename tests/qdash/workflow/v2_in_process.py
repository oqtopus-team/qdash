"""Run Workflow Core V2 batches on threads of the test process.

A calibration runs its batches in Dask worker processes by default. Those processes connect
to their own MongoDB, never the in-memory one of ``tests/conftest.py``, so a test that runs
a calibration end to end and reads what its tasks recorded runs the batches in-process.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

    import pytest

    from qdash.plugin_sdk import BaseTask


def run_v2_in_process(monkeypatch: pytest.MonkeyPatch, *, max_workers: int = 1) -> None:
    """Make every calibration run its V2 batches on threads of this process, at most
    ``max_workers`` at once."""
    from qdash.workflow.service._internal import runs
    from qdash.workflow.service._internal.execution.v2_service_runner import V2RunOptions

    run_on_v2 = runs.run_spec_calibration_with_runtime

    def in_process(*args: Any, **kwargs: Any) -> Any:
        options = V2RunOptions(in_process=True, max_workers=max_workers)
        return run_on_v2(*args, **kwargs, options=options)

    monkeypatch.setattr(runs, "run_spec_calibration_with_runtime", in_process)


@dataclass
class TaskRuns:
    """What stand-in tasks ran: ``(task name, target)`` in the order each started, and
    when each run started and ended (``time.monotonic``)."""

    started: list[tuple[str, str]] = field(default_factory=list)
    spans: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)

    def together(self, first: tuple[str, str], second: tuple[str, str]) -> bool:
        """Whether the runs ``first`` and ``second`` overlapped in time."""
        (a_start, a_end), (b_start, b_end) = self.spans[first], self.spans[second]
        return a_start < b_end and b_start < a_end


def record_task_runs(
    monkeypatch: pytest.MonkeyPatch,
    tasks: Iterable[type[BaseTask]],
    *,
    seconds: float = 0.0,
    max_workers: int = 1,
) -> TaskRuns:
    """Run stand-ins of ``tasks`` instead of them, in this process, at most
    ``max_workers`` batches at once: each takes its task's name, type and run parameters,
    takes ``seconds``, and records its run instead of measuring."""
    from qdash.plugin_sdk import BaseTask, RunResult
    from qdash.workflow.service._internal.execution.v2_worker_factory import RuntimeWorkerFactory

    ran = TaskRuns()
    lock = threading.Lock()

    def run(self: BaseTask, backend: Any, qid: str) -> RunResult:
        start = time.monotonic()
        with lock:
            ran.started.append((self.name, qid))
        time.sleep(seconds)
        with lock:
            ran.spans[self.name, qid] = (start, time.monotonic())
        return RunResult(raw_result=None)

    def postprocess(self: BaseTask, backend: Any, qid: str, run_result: Any) -> Any:
        return self.accept(outputs={})

    stand_ins = {
        task.name: type(
            f"Recording{task.name}",
            (BaseTask,),
            {
                "name": task.name,
                "backend": task.backend,
                "task_type": task.task_type,
                "run_spec": dict(task.run_spec),
                "run": run,
                "postprocess": postprocess,
            },
        )
        for task in tasks
    }
    registry = RuntimeWorkerFactory.task_registry

    def with_stand_ins(self: RuntimeWorkerFactory, spec: Any) -> dict[str, type[BaseTask]]:
        return {**registry(self, spec), **stand_ins}

    monkeypatch.setattr(RuntimeWorkerFactory, "task_registry", with_stand_ins)
    # The stand-ins exist only in this process.
    run_v2_in_process(monkeypatch, max_workers=max_workers)
    return ran
