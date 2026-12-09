"""Task progress plans and capture helpers for the workflow engine.

The progress models are defined in ``qdash.plugin_sdk.progress`` and re-exported here.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any, cast

from qdash.plugin_sdk.progress import ProgressPlan, ProgressReporter, TaskProgress

__all__ = [
    "ProgressPlan",
    "ProgressReporter",
    "TaskProgress",
    "capture_backend_progress",
    "resolve_progress_plan",
]

_FIXED_PROGRESS_PLANS: dict[str, ProgressPlan] = {
    "CheckRamsey": ProgressPlan(2, 2),
    "CreateDRAGHPIPulse": ProgressPlan(4, 4),
    "CreateDRAGPIPulse": ProgressPlan(4, 4),
    "CheckAdaptiveChevron": ProgressPlan(2, 4),
    "CheckCrossResonance": ProgressPlan(4, 8),
    "CreateZX90": ProgressPlan(3, 4),
}
_N_RUNS_PROGRESS_TASKS = frozenset({"CheckT1Average", "CheckT2EchoAverage"})


def resolve_progress_plan(task: Any) -> ProgressPlan | None:
    """Return honest phase-count bounds for tasks with sequential sweeps."""
    # Tasks with input-dependent sweep sizes calculate their own plan after
    # database/snapshot resolution and user overrides have been applied.
    get_progress_plan = getattr(task, "get_progress_plan", None)
    if callable(get_progress_plan):
        return cast("ProgressPlan | None", get_progress_plan())
    name = task.get_name()
    if name in _N_RUNS_PROGRESS_TASKS:
        n_runs = int(task.run_parameters["n_runs"].get_value())
        return ProgressPlan(n_runs, n_runs)
    return _FIXED_PROGRESS_PLANS.get(name)


def capture_backend_progress(
    backend: Any,
    task: Any,
    create_reporter: Callable[[], ProgressReporter],
) -> AbstractContextManager[None]:
    """Capture backend progress for a task when the backend supports it.

    The reporter and the progress plan are created only for backends that
    capture progress, so unsupported backends incur no state lookups.
    """
    capture_progress = getattr(backend, "capture_progress", None)
    if not callable(capture_progress):
        return nullcontext()
    report = create_reporter()
    return cast(
        "AbstractContextManager[None]",
        capture_progress(report, task_name=task.get_name(), plan=resolve_progress_plan(task)),
    )
