"""In-memory implementation of TaskResultHistoryRepository for testing.

This module provides a mock implementation that stores data in memory,
useful for unit testing without requiring a MongoDB instance.
"""

import math
import threading
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionModel
from qdash.datamodel.task import (
    RECOVERABLE_NATIVE_EXPORT_STATUSES,
    BaseTaskResultModel,
    NativeExportRecord,
    NativeExportStatus,
)


@dataclass
class TaskResultHistoryEntry:
    """In-memory representation of a task result history entry."""

    task_id: str
    name: str
    status: str
    message: str | None
    input_parameters: dict[str, Any]
    output_parameters: dict[str, Any]
    output_parameter_names: list[str]
    note: dict[str, Any] | None
    figure_path: list[str]
    json_figure_path: list[str]
    raw_data_path: list[str]
    start_at: datetime | None
    end_at: datetime | None
    elapsed_time: timedelta | None
    task_type: str | None
    project_id: str | None
    chip_id: str
    qid: str
    execution_id: str = ""
    native_export: NativeExportRecord | None = None


class InMemoryTaskResultHistoryRepository:
    """In-memory implementation of TaskResultHistoryRepository for testing.

    This implementation stores task results in a list, making it suitable
    for unit tests that don't require a real database.

    Example
    -------
        >>> repo = InMemoryTaskResultHistoryRepository()
        >>> repo.save(task_result, execution_model)
        >>> results = repo.find_latest_by_chip_and_qids(
        ...     project_id="proj-1",
        ...     chip_id="chip_1",
        ...     qids=["0", "1"],
        ...     task_names=["CheckRabi"],
        ... )

    """

    def __init__(self) -> None:
        """Initialize with empty storage."""
        self._history: list[TaskResultHistoryEntry] = []
        # Reentrant, and held by each native export operation, as MongoDB applies one
        # update atomically.
        self._lock = threading.RLock()

    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        """Save a task result to the history.

        Parameters
        ----------
        task : BaseTaskResultModel
            The task result to save
        execution_model : ExecutionModel
            The parent execution context

        """
        entry = TaskResultHistoryEntry(
            task_id=task.task_id,
            name=task.name,
            status=task.status,
            message=task.message,
            input_parameters=task.input_parameters,
            output_parameters=task.output_parameters,
            output_parameter_names=task.output_parameter_names,
            note=task.note,
            figure_path=task.figure_path,
            json_figure_path=task.json_figure_path,
            raw_data_path=task.raw_data_path,
            start_at=task.start_at,
            end_at=task.end_at,
            elapsed_time=task.elapsed_time,
            task_type=task.task_type,
            project_id=execution_model.project_id,
            chip_id=execution_model.chip_id,
            qid=getattr(task, "qid", ""),
            execution_id=execution_model.execution_id,
            # The caller keeps its own record, as it does with a stored document.
            native_export=deepcopy(task.native_export),
        )
        with self._lock:
            latest = self._latest(execution_model.project_id, task.task_id)
            stored = latest.native_export if latest is not None else None
            # As in MongoDB, a stored record is replaced only by a later revision, and never
            # while a worker holds a claim on it.
            if stored is not None and (
                entry.native_export is None
                or entry.native_export.revision <= stored.revision
                or stored.is_claimed(now())
            ):
                entry.native_export = stored
            self._history.append(entry)

    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: dict[str, object]
    ) -> None:
        """Store live progress in each given in-memory task entry."""
        for task_id in task_ids:
            for entry in reversed(self._history):
                if entry.project_id == project_id and entry.task_id == task_id:
                    entry.note = {**(entry.note or {}), "progress": progress}
                    break

    def update_raw_data_path(
        self, *, project_id: str | None, task_id: str, raw_data_path: list[str]
    ) -> None:
        """Store saved raw data paths on an in-memory task entry."""
        for entry in reversed(self._history):
            if entry.project_id == project_id and entry.task_id == task_id:
                entry.raw_data_path = list(raw_data_path)
                return

    def update_native_export(
        self,
        *,
        project_id: str | None,
        task_id: str,
        native_export: NativeExportRecord,
        expected: NativeExportRecord | None = None,
        unclaimed_at: datetime | None = None,
    ) -> bool:
        """Store the export record on a task entry while it is ``expected`` and unclaimed."""
        with self._lock:
            entry = self._latest(project_id, task_id)
            if entry is None:
                return False
            stored = entry.native_export
            if stored is None or expected is None:
                if stored is not expected:
                    return False
            elif not stored.is_revision_of(expected) or (
                unclaimed_at is not None and stored.is_claimed(unclaimed_at)
            ):
                return False
            entry.native_export = native_export.model_copy(deep=True)
            return True

    def find_native_export(
        self, *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        """Whether the task result exists, and its native export record if it has one."""
        with self._lock:
            entry = self._latest(project_id, task_id)
            return entry is not None, deepcopy(entry.native_export) if entry is not None else None

    def insert_task_result_if_absent(
        self, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> bool:
        """Atomically insert the task result; False when one with its task ID is stored."""
        with self._lock:
            if self._latest(execution_model.project_id, task.task_id) is not None:
                return False
            self.save(task, execution_model)
            return True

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
        with self._lock:
            entry = self._latest(project_id, task_id)
            stored = entry.native_export if entry is not None else None
            if entry is None or stored is None or stored.claim_id is None:
                return False
            if not stored.is_claimed(claimed_at or now()):
                return False
            entry.native_export = stored.with_publication(published_parameters)
            return True

    def _latest(self, project_id: str | None, task_id: str) -> TaskResultHistoryEntry | None:
        """The entry last saved for a task."""
        for entry in reversed(self._history):
            if entry.project_id == project_id and entry.task_id == task_id:
                return entry
        return None

    def list_pending_native_exports(
        self,
        *,
        project_id: str | None,
        chip_id: str | None = None,
        execution_id: str | None = None,
        statuses: Sequence[NativeExportStatus] = RECOVERABLE_NATIVE_EXPORT_STATUSES,
    ) -> list[TaskResultHistoryEntry]:
        """The latest entry of each task whose export is in ``statuses``, oldest first."""
        with self._lock:
            latest = {
                entry.task_id: entry for entry in self._history if entry.project_id == project_id
            }
            # Copies, as documents loaded from MongoDB are.
            found = deepcopy(
                [
                    entry
                    for entry in latest.values()
                    if entry.native_export is not None
                    and entry.native_export.status in statuses
                    and chip_id in (None, entry.chip_id)
                    and execution_id in (None, entry.execution_id)
                ]
            )
        # A missing start time sorts first, as null does in MongoDB.
        return sorted(
            found, key=lambda entry: entry.start_at.timestamp() if entry.start_at else -math.inf
        )

    def find_latest_by_chip_and_qids(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[TaskResultHistoryEntry]:
        """Find the latest task results for specified qubits and tasks.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        qids : list[str]
            List of qubit identifiers
        task_names : list[str]
            List of task names to filter

        Returns
        -------
        list[TaskResultHistoryEntry]
            List of task result entries, sorted by end_at descending

        """
        filtered = [
            entry
            for entry in self._history
            if (
                entry.project_id == project_id
                and entry.chip_id == chip_id
                and entry.qid in qids
                and entry.name in task_names
            )
        ]
        # Sort by end_at descending
        return sorted(
            filtered,
            key=lambda x: x.end_at or "",
            reverse=True,
        )

    def find_latest_mux_tasks(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[TaskResultHistoryEntry]:
        """The entries ``find_latest_by_chip_and_qids`` returns; they hold every MUX field."""
        return self.find_latest_by_chip_and_qids(
            project_id=project_id, chip_id=chip_id, qids=qids, task_names=task_names
        )

    def get_all(self) -> list[TaskResultHistoryEntry]:
        """Get all stored task results (test helper).

        Returns
        -------
        list[TaskResultHistoryEntry]
            All stored task results

        """
        return list(self._history)

    def clear(self) -> None:
        """Clear all stored history (useful for test setup/teardown)."""
        self._history.clear()
