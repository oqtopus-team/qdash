"""Forward backend progress to persisted task results and task history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.workflow.engine.progress import capture_backend_progress

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from qdash.workflow.engine.progress import ProgressReporter, TaskProgress
    from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import BackendProtocol, TaskProtocol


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
                history_recorder.update_progress(
                    project_id=project_id,
                    task_id=task_model.task_id,
                    progress=progress,
                )

        return report

    return capture_backend_progress(backend, task, create_reporter)
