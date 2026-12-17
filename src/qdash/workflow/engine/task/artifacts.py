"""Raw data and figure artifacts that TaskExecutor saves for each qid."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow.calibtasks.raw_data import to_raw_data_artifacts

if TYPE_CHECKING:
    from qdash.plugin_sdk import PostProcessResult, RunResult
    from qdash.repository import FilesystemCalibDataSaver
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import BackendProtocol, TaskProtocol


def extract_raw_data(task: TaskProtocol, run_result: RunResult) -> list[Any]:
    """Extract raw artifacts before task-specific postprocessing."""
    extractor = getattr(task, "extract_raw_data", None)
    if extractor is None:
        return []
    return list(extractor(run_result))


def extract_batch_raw_data(
    task: TaskProtocol,
    backend: BackendProtocol,
    run_result: RunResult,
    qids: list[str],
) -> dict[str, list[Any]]:
    """Extract raw artifacts grouped by qid before batch postprocessing."""
    extractor = getattr(task, "extract_batch_raw_data", None)
    if extractor is None:
        return {qid: [] for qid in qids}
    extracted = extractor(backend, run_result, qids)
    return {qid: list(extracted.get(qid, [])) for qid in qids}


class TaskArtifactSaver:
    """Save a qid's raw data and figures and record their paths on its task."""

    def __init__(
        self, state_manager: TaskStateManager, data_saver: FilesystemCalibDataSaver
    ) -> None:
        self._state_manager = state_manager
        self._data_saver = data_saver

    def save_raw_data(self, raw_data: list[Any], task_name: str, task_type: str, qid: str) -> None:
        """Save raw artifacts and retain any paths already recorded."""
        if not raw_data:
            return
        new_paths = self._data_saver.save_raw_data(
            to_raw_data_artifacts(raw_data), task_name, task_type, qid
        )
        task_model = self._state_manager.get_task(task_name, task_type, qid)
        self._state_manager.set_raw_data_paths(
            task_name, task_type, qid, [*task_model.raw_data_path, *new_paths]
        )

    def save_postprocess_artifacts(
        self,
        postprocess_result: PostProcessResult,
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Save figures, and raw data unless raw data was already saved before postprocess."""
        if postprocess_result.figures:
            png_paths, json_paths = self._data_saver.save_figures(
                postprocess_result.figures, task_name, task_type, qid
            )
            self._state_manager.set_figure_paths(task_name, task_type, qid, png_paths, json_paths)

        if postprocess_result.raw_data:
            task_model = self._state_manager.get_task(task_name, task_type, qid)
            if not task_model.raw_data_path:
                self.save_raw_data(postprocess_result.raw_data, task_name, task_type, qid)
