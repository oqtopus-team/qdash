"""Raw data and figure artifacts that TaskExecutor saves for each qid."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import TaskWarning
from qdash.repository.filesystem import FIGURE_SAVE_FAILED, RAW_DATA_SAVE_FAILED
from qdash.workflow.calibtasks.raw_data import to_raw_data_artifacts
from qdash.workflow.engine.task.types import batch_runner_of

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from qdash.plugin_sdk import PostProcessResult, RunResult
    from qdash.plugin_sdk.figures import FigureLike
    from qdash.repository import FilesystemCalibDataSaver
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import BackendProtocol, TaskProtocol


logger = logging.getLogger(__name__)


def _save_figures_isolated(
    state_manager: TaskStateManager,
    data_saver: FilesystemCalibDataSaver,
    figures: Sequence[FigureLike],
    task_name: str,
    task_type: str,
    qid: str,
) -> None:
    """Save a qid's figures and record their paths; never raise.

    Visualization is not part of the result: a figure that cannot be saved is
    recorded as a ``TaskWarning`` appended after the warnings the task reported,
    so validation and persistence of the outputs still run.
    """
    warnings: list[TaskWarning] = []
    png_paths: list[str] = []
    json_paths: list[str] = []
    try:
        png_paths, json_paths = data_saver.save_figures(
            figures, task_name, task_type, qid, warnings=warnings
        )
    except Exception as err:
        logger.warning(
            "Failed to save figures for task=%s qid=%s; continuing without them",
            task_name,
            qid,
            exc_info=True,
        )
        warnings.append(
            TaskWarning(
                code=FIGURE_SAVE_FAILED,
                message=f"Figures of {task_name} were not saved ({type(err).__name__}: {err})",
            )
        )
    state_manager.set_figure_paths(task_name, task_type, qid, png_paths, json_paths)
    if warnings:
        task_model = state_manager.get_task(task_name, task_type, qid)
        task_model.warnings = [*task_model.warnings, *warnings]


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
    """Extract raw artifacts grouped by qid before batch postprocessing.

    The task's ``batch_runner`` extracts them first; when it has none, or its
    extraction returns ``None``, the task's ``extract_batch_raw_data`` does.
    """
    runner = batch_runner_of(task)
    if runner is not None:
        extracted = runner.extract_raw_data(backend, run_result, qids)
        if extracted is not None:
            return {qid: list(extracted.get(qid, [])) for qid in qids}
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

    def save_raw_data(
        self, raw_data: list[Any], task_name: str, task_type: str, qid: str
    ) -> list[str]:
        """Save raw artifacts, append their paths to the task's, and return the new paths.

        Never raises: an artifact that cannot be saved becomes a ``raw_data_save_failed``
        ``TaskWarning``, and the paths of the artifacts written before or after it are
        still recorded, so neither the files nor the rest of the task are lost.
        """
        if not raw_data:
            return []
        saved: list[str] = []
        try:
            saved = list(
                self._data_saver.save_raw_data(
                    to_raw_data_artifacts(raw_data), task_name, task_type, qid, saved=saved
                )
            )
        except Exception as err:
            logger.warning(
                "Failed to save raw data for task=%s qid=%s; kept %d saved file(s)",
                task_name,
                qid,
                len(saved),
                exc_info=True,
            )
            self.record_raw_data_failure(task_name, task_type, qid, err, stage="saved")
        if saved:
            task_model = self._state_manager.get_task(task_name, task_type, qid)
            self._state_manager.set_raw_data_paths(
                task_name, task_type, qid, [*task_model.raw_data_path, *saved]
            )
        return saved

    def record_raw_data_failure(
        self, task_name: str, task_type: str, qid: str, error: Exception, *, stage: str
    ) -> None:
        """Append a ``raw_data_save_failed`` warning for raw data that was not ``stage``."""
        task_model = self._state_manager.get_task(task_name, task_type, qid)
        task_model.warnings = [
            *task_model.warnings,
            TaskWarning(
                code=RAW_DATA_SAVE_FAILED,
                message=f"Raw data of {task_name} was not fully {stage} "
                f"({type(error).__name__}: {error})",
            ),
        ]

    def extract_raw_data_isolated(
        self,
        extract: Callable[[list[str]], Mapping[str, list[Any]]],
        task_name: str,
        task_type: str,
        qids: list[str],
    ) -> dict[str, list[Any]]:
        """Return each qid's raw data, extracting qid by qid when the batch call fails.

        A batch extraction that raises is retried for each qid on its own, so one qid's
        bad result costs only that qid its raw data. A qid that still fails is left out
        and gets a ``raw_data_save_failed`` warning.
        """
        try:
            extracted = extract(qids)
            return {qid: list(extracted.get(qid, [])) for qid in qids}
        except Exception as err:
            if len(qids) == 1:
                self._warn_extraction_failed(task_name, task_type, qids[0], err)
                return {}
            logger.warning(
                "Failed to extract raw data for task=%s qids=%s; retrying qid by qid",
                task_name,
                qids,
                exc_info=True,
            )
        raw_data_by_qid: dict[str, list[Any]] = {}
        for qid in qids:
            try:
                raw_data_by_qid[qid] = list(extract([qid]).get(qid, []))
            except Exception as err:
                self._warn_extraction_failed(task_name, task_type, qid, err)
        return raw_data_by_qid

    def _warn_extraction_failed(
        self, task_name: str, task_type: str, qid: str, error: Exception
    ) -> None:
        logger.warning(
            "Failed to extract raw data for task=%s qid=%s; continuing to postprocess",
            task_name,
            qid,
            exc_info=error,
        )
        self.record_raw_data_failure(task_name, task_type, qid, error, stage="extracted")

    def save_postprocess_artifacts(
        self,
        postprocess_result: PostProcessResult,
        task_name: str,
        task_type: str,
        qid: str,
    ) -> None:
        """Save figures, and raw data unless raw data was already saved before postprocess.

        A figure-saving failure becomes a ``TaskWarning`` and never skips the raw data.
        """
        if postprocess_result.figures:
            _save_figures_isolated(
                self._state_manager,
                self._data_saver,
                postprocess_result.figures,
                task_name,
                task_type,
                qid,
            )

        if postprocess_result.raw_data:
            task_model = self._state_manager.get_task(task_name, task_type, qid)
            if not task_model.raw_data_path:
                self.save_raw_data(postprocess_result.raw_data, task_name, task_type, qid)
