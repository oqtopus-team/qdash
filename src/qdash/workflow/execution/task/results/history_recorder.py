"""TaskHistoryRecorder for recording task results to persistent storage.

This module provides the TaskHistoryRecorder class that handles recording
task results, chip history, and optionally provenance to MongoDB.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from qdash.common.utils.datetime import now
from qdash.datamodel.task import TaskStatusModel
from qdash.repository import (
    MongoChipHistoryRepository,
    MongoTaskResultHistoryRepository,
)
from qdash.workflow.execution.task.results.native_export import (
    NativeExportStore,
    following,
    store_owned,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel, NativeExportRecord
    from qdash.plugin_sdk import TaskProgress
    from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder

logger = logging.getLogger(__name__)

_MAX_START_ATTEMPTS: Final = 5

_TERMINAL_TASK_STATUSES = frozenset(
    {
        TaskStatusModel.COMPLETED,
        TaskStatusModel.FAILED,
        TaskStatusModel.SKIPPED,
        TaskStatusModel.CANCELLED,
    }
)


@runtime_checkable
class TaskResultHistoryRepoProtocol(NativeExportStore, Protocol):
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

    def insert_task_result_if_absent(
        self, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> bool:
        """Atomically insert the task result; False when one with its task ID is stored."""
        ...

    def mark_native_export_resync_requested(
        self,
        *,
        project_id: str | None,
        task_id: str,
        published_parameters: Sequence[str],
        claimed_at: datetime | None = None,
    ) -> bool:
        """Queue published parameters on a record a worker is exporting, leaving it the claim.

        Only the names are queued: the database holds the values, and requests may arrive in
        another order than the values were published. Applies only while a claim is unexpired
        at ``claimed_at`` (now by default); the worker then leaves the record pending. Returns
        whether it applied.
        """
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

    def checkpoint_native_export(
        self,
        task: BaseTaskResultModel,
        execution_model: ExecutionModel,
        expected: NativeExportRecord | None = None,
    ) -> bool:
        """Persist the task's native export record while the task is still running.

        Called between the calibration database write and the export, so an interruption
        there leaves a record that names what was published. A MUX member has no history row
        until its run ends; one is stored for it here, without the outputs a run that never
        ends must not report.

        ``expected`` is the record this worker stored before, whose claim it holds. A worker
        that lost its claim never overwrites the outcome of the one that took it over.
        Without it, the record starts a new publication: it follows whatever a run restarted
        under the same task ID stored before, unless a worker is still exporting that. The
        published parameters are then queued on that worker's record, which stays pending when the
        worker is done, and ``resync_requested`` is set on ``task.native_export``.

        ``task.native_export`` becomes the record as stored. Returns whether it is stored. A
        storage error is logged and not raised: the outputs are already published, but the
        caller must not export them unrecorded.
        """
        if task.native_export is None:
            return True
        try:
            if expected is None:
                return self._start_native_export(task, task.native_export, execution_model)
            stored = store_owned(
                self.task_result_history_repo,
                task.native_export,
                expected,
                project_id=execution_model.project_id,
                task_id=task.task_id,
            )
        except Exception:
            logger.warning(
                "Failed to persist the native export record of task %s",
                task.task_id,
                exc_info=True,
            )
            return False
        if stored is None:
            return False
        task.native_export = stored
        return True

    def _start_native_export(
        self, task: BaseTaskResultModel, record: NativeExportRecord, execution_model: ExecutionModel
    ) -> bool:
        """Store the first record of a publication, or hand it to the worker exporting now."""
        repo = self.task_result_history_repo
        project_id, task_id = execution_model.project_id, task.task_id
        # Each step is atomic and fails only when another worker changed the row before it.
        for _ in range(_MAX_START_ATTEMPTS):
            exists, earlier = repo.find_native_export(project_id=project_id, task_id=task_id)
            if not exists:
                without_outputs = {"output_parameters": {}, "output_parameter_names": []}
                if repo.insert_task_result_if_absent(
                    task.model_copy(update=without_outputs), execution_model
                ):
                    return True
                continue
            started = record if earlier is None else following(record, earlier)
            if repo.update_native_export(
                project_id=project_id,
                task_id=task_id,
                native_export=started,
                expected=earlier,
                unclaimed_at=now(),
            ):
                task.native_export = started
                return True
            if earlier is not None and repo.mark_native_export_resync_requested(
                project_id=project_id,
                task_id=task_id,
                published_parameters=record.published_parameters,
                claimed_at=now(),
            ):
                task.native_export = record.model_copy(
                    update={"resync_requested": True, "revision": earlier.revision}
                )
                return False
        return False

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
