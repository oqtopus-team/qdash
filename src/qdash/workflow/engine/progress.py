"""Task progress plans and capture helpers for the workflow engine.

The progress models themselves are defined in ``qdash.plugin_sdk``. A task that knows how many
progress phases its backend emits overrides ``BaseTask.get_progress_plan()``; the engine
never keeps per-task plans of its own.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any, cast

from qdash.plugin_sdk import BaseTask

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.plugin_sdk import ProgressPlan, ProgressReporter, TaskProgress
    from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import BackendProtocol, TaskProtocol

__all__ = [
    "capture_backend_progress",
    "capture_task_progress",
    "resolve_progress_plan",
]


def resolve_progress_plan(task: Any) -> ProgressPlan | None:
    """Return the phase-count bounds the task declares, or ``None`` when it declares none."""
    # Tasks calculate their plan after database/snapshot resolution and user overrides have
    # been applied, so input-dependent sweep sizes are honest.
    if isinstance(task, BaseTask):
        return task.get_progress_plan()
    # Engine test doubles that are not BaseTask subclasses may omit the method.
    get_progress_plan = getattr(task, "get_progress_plan", None)
    if callable(get_progress_plan):
        return cast("ProgressPlan | None", get_progress_plan())
    return None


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


def capture_task_progress(
    *,
    backend: BackendProtocol,
    task: TaskProtocol,
    qids: list[str],
    state_manager: TaskStateManager,
    history_recorder: TaskHistoryRecorder,
    project_id: str | None,
) -> AbstractContextManager[None]:
    """Copy each backend progress update into the qids' task notes and history."""

    def create_reporter() -> ProgressReporter:
        task_models = [
            state_manager.get_task(task.get_name(), task.get_task_type(), qid) for qid in qids
        ]

        def report(progress: TaskProgress) -> None:
            progress_data = progress.to_dict()
            for task_model in task_models:
                task_model.note = {**task_model.note, "progress": progress_data}
            # A batch shares one progress stream; one write covers all its qids.
            history_recorder.update_progress(
                project_id=project_id,
                task_ids=[task_model.task_id for task_model in task_models],
                progress=progress,
            )

        return report

    return capture_backend_progress(backend, task, create_reporter)
