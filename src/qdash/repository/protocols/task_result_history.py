"""Task result history repository protocol."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, runtime_checkable

from qdash.datamodel.execution import ExecutionModel
from qdash.datamodel.task import (
    RECOVERABLE_NATIVE_EXPORT_STATUSES,
    BaseTaskResultModel,
    NativeExportRecord,
    NativeExportStatus,
)
from qdash.plugin_sdk import Unit
from qdash.repository.types import MetricAggregates

if TYPE_CHECKING:
    from qdash.repository.task_result_history import MetricSeriesRow, TaskResultSummaryRow

ProjectionT = TypeVar("ProjectionT")


@runtime_checkable
class TaskResultHistoryRepository(Protocol):
    """Protocol for task result history persistence operations."""

    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        """Save a task result to the history.

        Parameters
        ----------
        task : BaseTaskResultModel
            The task result to save
        execution_model : ExecutionModel
            The parent execution context

        """
        ...

    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: dict[str, object]
    ) -> None:
        """Update one live progress snapshot on each given task."""
        ...

    def update_raw_data_path(
        self, *, project_id: str | None, task_id: str, raw_data_path: list[str]
    ) -> None:
        """Store the task's saved raw data paths before postprocessing runs."""
        ...

    def update_native_export(
        self,
        *,
        project_id: str | None,
        task_id: str,
        native_export: NativeExportRecord,
        expected: NativeExportRecord | None = None,
        unclaimed_at: datetime | None = None,
    ) -> bool:
        """Store the task's native export record and return whether it was stored.

        Only while the stored record is the revision ``expected``, or there is none when it
        is omitted; with ``unclaimed_at``, also only when no worker holds an unexpired claim
        on it at that time.
        """
        ...

    def find_native_export(
        self, *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        """Whether the task result exists, and its native export record if it has one."""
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

    def list_pending_native_exports(
        self,
        *,
        project_id: str | None,
        chip_id: str | None = None,
        execution_id: str | None = None,
        statuses: Sequence[NativeExportStatus] = RECOVERABLE_NATIVE_EXPORT_STATUSES,
    ) -> list[Any]:
        """Task results whose native export is in one of ``statuses``, oldest first."""
        ...

    def find_latest_by_chip_and_qids(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[Any]:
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
        list[Any]
            List of task result documents, sorted by end_at descending

        """
        ...

    def find_latest_mux_tasks(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[Any]:
        """The latest result of each (qid, task name) pair, with only the MUX cell fields.

        Selects as ``find_latest_by_chip_and_qids`` does.
        """
        ...

    def find_latest_summary_by_chip_and_qids(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> "list[TaskResultSummaryRow]":
        """The latest result of each (qid, task name) pair, with only the summary fields.

        Selects as ``find_latest_by_chip_and_qids`` does and counts the figures.
        """
        ...

    def find_metric_series(
        self,
        query: dict[str, Any],
        *,
        metric: str,
        sort: list[tuple[str, Any]],
        limit: int | None = None,
    ) -> "list[MetricSeriesRow]":
        """Find task results as ``find`` does, reading only ``metric`` of their outputs."""
        ...

    def find(
        self,
        query: dict[str, Any],
        sort: list[tuple[str, Any]] | None = None,
        limit: int | None = None,
    ) -> list[Any]:
        """Find task results matching a query.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB-style query filter
        sort : list[tuple[str, Any]] | None
            Sort specification
        limit : int | None
            Maximum number of results

        Returns
        -------
        list[Any]
            List of matching task result documents

        """
        ...

    def find_with_projection(
        self,
        query: dict[str, Any],
        projection_model: type[ProjectionT],
        sort: list[tuple[str, Any]] | None = None,
    ) -> list[ProjectionT]:
        """Find task results with a projection model.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB-style query filter
        projection_model : type[ProjectionT]
            Projection model class
        sort : list[tuple[str, Any]] | None
            Sort specification

        Returns
        -------
        list[ProjectionT]
            List of results projected into ``projection_model``

        """
        ...

    def aggregate_latest_metrics(
        self,
        *,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        metric_keys: set[str],
        cutoff_time: datetime | None = None,
        end_time: datetime | None = None,
        target_units: Mapping[str, Unit | None] | None = None,
        expected_units: Mapping[str, str] | None = None,
    ) -> MetricAggregates:
        """Aggregate latest metric values for each entity.

        Parameters
        ----------
        chip_id : str
            The chip identifier
        project_id : str
            The project identifier
        entity_type : Literal["qubit", "coupling"]
            Entity type to aggregate
        metric_keys : set[str]
            Set of metric keys to aggregate
        cutoff_time : datetime | None
            Optional cutoff time for filtering
        end_time : datetime | None
            Optional inclusive upper bound (start_at <= end_time)
        target_units : Mapping[str, Unit | None] | None
            Optional unit per metric that results are converted to
        expected_units : Mapping[str, str] | None
            Declared unit per metric; without a target unit, values recorded in an
            incompatible unit are skipped

        Returns
        -------
        MetricAggregates
            Nested dict: metric_name -> entity_id -> result

        """
        ...

    def aggregate_best_metrics(
        self,
        *,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        metric_modes: dict[str, Literal["maximize", "minimize"]],
        cutoff_time: datetime | None = None,
        end_time: datetime | None = None,
        target_units: Mapping[str, Unit | None] | None = None,
        expected_units: Mapping[str, str] | None = None,
    ) -> MetricAggregates:
        """Aggregate best metric values for each entity.

        Takes the arguments of ``aggregate_latest_metrics``, with ``metric_modes`` giving the
        optimization mode per metric in place of ``metric_keys``, and returns the same shape.
        """
        ...

    def aggregate_average_metrics(
        self,
        *,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        metric_keys: set[str],
        cutoff_time: datetime | None = None,
        end_time: datetime | None = None,
        target_units: Mapping[str, Unit | None] | None = None,
        expected_units: Mapping[str, str] | None = None,
    ) -> MetricAggregates:
        """Aggregate average metric values for each entity.

        Takes the arguments and returns the shape of ``aggregate_latest_metrics``.
        """
        ...
