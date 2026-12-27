"""TaskHistoryRecorder for recording task results to persistent storage.

This module provides the TaskHistoryRecorder class that handles recording
task results, chip history, and optionally provenance to MongoDB.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from qdash.datamodel.task import TaskStatusModel
from qdash.repository import (
    MongoChipHistoryRepository,
    MongoTaskResultHistoryRepository,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import TaskProgress
    from qdash.workflow.engine.task.results.provenance_recorder import ProvenanceRecorder

logger = logging.getLogger(__name__)

_TERMINAL_TASK_STATUSES = frozenset(
    {
        TaskStatusModel.COMPLETED,
        TaskStatusModel.FAILED,
        TaskStatusModel.SKIPPED,
        TaskStatusModel.CANCELLED,
    }
)


@runtime_checkable
class TaskResultHistoryRepoProtocol(Protocol):
    """Protocol for task result history repository."""

    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        """Save task result."""
        ...

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Set source_task_id on a task result document."""
        ...

    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: dict[str, object]
    ) -> None:
        """Update live progress on the given task result documents."""
        ...

    def update_raw_data_path(
        self, *, project_id: str | None, task_id: str, raw_data_path: list[str]
    ) -> None:
        """Store saved raw data paths on a task result document."""
        ...


@runtime_checkable
class ChipHistoryRepoProtocol(Protocol):
    """Protocol for chip history repository."""

    def create_history(
        self,
        username: str,
        chip_id: str | None = None,
        project_id: str | None = None,
    ) -> None:
        """Create chip history."""
        ...


class TaskHistoryRecorder:
    """Recorder for persisting task results and chip history.

    This class handles:
    - Recording task results to TaskResultHistoryDocument
    - Creating chip history snapshots
    - Optionally recording provenance for data lineage tracking

    Attributes
    ----------
    task_result_history_repo : TaskResultHistoryRepoProtocol
        Repository for task result history
    chip_history_repo : ChipHistoryRepoProtocol
        Repository for chip history
    provenance_recorder : ProvenanceRecorder | None
        Optional recorder for provenance tracking

    """

    def __init__(
        self,
        task_result_history_repo: TaskResultHistoryRepoProtocol | None = None,
        chip_history_repo: ChipHistoryRepoProtocol | None = None,
        provenance_recorder: ProvenanceRecorder | None = None,
    ) -> None:
        """Initialize TaskHistoryRecorder.

        Parameters
        ----------
        task_result_history_repo : TaskResultHistoryRepoProtocol | None
            Repository for task result history (default: MongoTaskResultHistoryRepository)
        chip_history_repo : ChipHistoryRepoProtocol | None
            Repository for chip history (default: MongoChipHistoryRepository)
        provenance_recorder : ProvenanceRecorder | None
            Optional recorder for provenance tracking (default: None, disabled)

        """
        self.task_result_history_repo = (
            task_result_history_repo or MongoTaskResultHistoryRepository()
        )
        self.chip_history_repo = chip_history_repo or MongoChipHistoryRepository()
        self.provenance_recorder = provenance_recorder

    def record_task_result(
        self,
        task: BaseTaskResultModel,
        execution_model: ExecutionModel,
    ) -> None:
        """Record a task result to the history.

        This method saves the task result to history and, once the task reaches a
        terminal status, optionally records provenance for data lineage tracking.

        Parameters
        ----------
        task : BaseTaskResultModel
            The task result to record
        execution_model : ExecutionModel
            The parent execution context

        """
        try:
            self.task_result_history_repo.save(task, execution_model)
        except Exception:
            logger.exception("Failed to record task result")
            raise

        # Provenance is recorded once, from the final state: the activity is upserted by
        # task id and outputs are versioned only on completion, so the RUNNING writes
        # would be overwritten and only repeat the input-entity lookups.
        if self.provenance_recorder is not None and task.status in _TERMINAL_TASK_STATUSES:
            try:
                self.provenance_recorder.record_from_task(task, execution_model)
            except Exception as e:
                # Log but don't fail the task - provenance is optional
                logger.warning("Failed to record provenance for task %s: %s", task.name, e)

    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: TaskProgress
    ) -> None:
        """Persist one live progress snapshot on every given task, without result side effects."""
        self.task_result_history_repo.update_progress(
            project_id=project_id,
            task_ids=task_ids,
            progress=progress.to_dict(),
        )

    def update_raw_data_path(
        self, *, project_id: str | None, task_id: str, raw_data_path: list[str]
    ) -> None:
        """Persist the task's raw data paths as soon as the files are saved.

        Postprocessing can fail or the worker can crash before the task's final
        record is written; this keeps the saved files referenced in history. A
        storage error is logged and not raised: the final record writes the paths
        again.
        """
        try:
            self.task_result_history_repo.update_raw_data_path(
                project_id=project_id, task_id=task_id, raw_data_path=raw_data_path
            )
        except Exception:
            logger.warning(
                "Failed to persist raw data paths for task %s before postprocess",
                task_id,
                exc_info=True,
            )

    def set_source_task_id(
        self,
        project_id: str | None,
        task_id: str,
        source_task_id: str,
    ) -> None:
        """Set source_task_id on a task result history document.

        Called immediately after the initial recording so that the parent
        task's ``re_executions`` list includes this task while it is still
        running.
        """
        try:
            self.task_result_history_repo.set_source_task_id(
                project_id=project_id,
                task_id=task_id,
                source_task_id=source_task_id,
            )
        except Exception as e:
            logger.warning("Failed to set source_task_id on %s: %s", task_id, e)

    def create_chip_history_snapshot(
        self,
        username: str,
        *,
        chip_id: str | None = None,
        project_id: str | None = None,
    ) -> None:
        """Create a chip history snapshot.

        Parameters
        ----------
        username : str
            The username for chip lookup

        Note
        ----
        This method does not raise exceptions - errors are logged but
        do not interrupt the workflow (matching original TaskManager behavior).

        """
        try:
            self.chip_history_repo.create_history(
                username=username,
                chip_id=chip_id,
                project_id=project_id,
            )
        except Exception:
            logger.exception("Failed to create chip history snapshot")
            # Don't raise - this shouldn't block the workflow
