"""Metrics service for QDash API.

This module provides business logic for chip calibration metrics,
abstracting away the repository layer and aggregation logic from the routers.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeVar, cast

from qdash.api.lib.errors import NotFoundError, OperationFailedError, ValidationError
from qdash.api.schemas.metrics import (
    ChipMetricsResponse,
    CompactMetricPoint,
    MetricHistoryItem,
    MetricSeriesResponse,
    MetricValue,
    QubitMetricHistoryResponse,
)
from qdash.common.config.metrics import (
    load_metrics_config,
    metric_expected_units,
    metric_storage_units,
)
from qdash.common.units.metrics import metric_value_in_unit, resolve_metric_storage_unit
from qdash.common.utils.datetime import local_now, now, to_datetime
from qdash.repository.types import SortDirection

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from io import BytesIO

    from qdash.plugin_sdk import Unit
    from qdash.repository.protocols import ChipRepository, TaskResultHistoryRepository
    from qdash.repository.task_result_history import MetricSeriesRow, TaskResultHistoryRecord

logger = logging.getLogger(__name__)

_MetricRecordT = TypeVar("_MetricRecordT", "TaskResultHistoryRecord", "MetricSeriesRow")

# Codes of unexpected metrics failures; the handler logs the cause under an error ID.
METRICS_PDF_FAILED = "metrics_pdf_failed"
METRICS_QUERY_FAILED = "metrics_query_failed"


def normalize_qid(qid: str) -> str:
    """Normalize qubit ID to canonical format.

    Removes "Q" prefix and leading zeros, handling edge cases.

    Args:
    ----
        qid: Qubit ID in any format (e.g., "0", "Q00", "Q01", "1")

    Returns:
    -------
        Normalized qubit ID without prefix or leading zeros (e.g., "0", "1")

    Examples:
    --------
        >>> normalize_qid("Q00")
        "0"
        >>> normalize_qid("Q01")
        "1"
        >>> normalize_qid("10")
        "10"

    """
    return qid.replace("Q", "").lstrip("0") or "0"


def _extract_metric_output_info(
    metric_data: Any,
) -> tuple[float | int | None, datetime | None, str | None, str | None]:
    """Extract value, calibrated_at, task_id, and unit from metric output data."""

    if metric_data is None:
        return None, None, None, None

    def _parse_calibrated_at(value: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            return to_datetime(value)
        return None

    if isinstance(metric_data, dict):
        return (
            cast("float | None", metric_data.get("value")),
            _parse_calibrated_at(metric_data.get("calibrated_at")),
            cast("str | None", metric_data.get("task_id")),
            cast("str | None", metric_data.get("unit")),
        )

    if hasattr(metric_data, "model_dump"):
        data = metric_data.model_dump()
        return (
            cast("float | None", data.get("value")),
            _parse_calibrated_at(data.get("calibrated_at")),
            cast("str | None", data.get("task_id")),
            cast("str | None", data.get("unit")),
        )

    if hasattr(metric_data, "value"):
        return (
            cast("float | None", metric_data.value),
            _parse_calibrated_at(getattr(metric_data, "calibrated_at", None)),
            cast("str | None", getattr(metric_data, "task_id", None)),
            cast("str | None", getattr(metric_data, "unit", None)),
        )

    return cast("float | None", metric_data), None, None, None


class _MetricReading(NamedTuple):
    """One metric of a task result, normalized to the raw API unit."""

    value: float
    error: float | None
    unit: str | None
    calibrated_at: datetime | None
    task_id: str


def _parse_date_range(
    start_at: str | datetime | None,
    end_at: str | datetime | None,
) -> tuple[datetime | None, datetime | None]:
    """Parse and validate absolute date-range parameters.

    Args:
    ----
        start_at: Lower bound (ISO8601 string, datetime, or None).
            Empty/whitespace strings are treated as None.
        end_at: Upper bound (ISO8601 string, datetime, or None).
            Empty/whitespace strings are treated as None.

    Returns:
    -------
        Tuple of (start_dt, end_dt); either may be None when omitted.

    Raises:
    ------
        ValidationError: If values cannot be parsed or the range is inverted.

    """
    if isinstance(start_at, str) and not start_at.strip():
        start_at = None
    if isinstance(end_at, str) and not end_at.strip():
        end_at = None

    try:
        start_dt = to_datetime(start_at)
        end_dt = to_datetime(end_at)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"Invalid date value: {exc}") from exc

    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise ValidationError("start_at must be on or before end_at")
    return start_dt, end_dt


def _get_task_timestamp(task_doc: TaskResultHistoryRecord | MetricSeriesRow) -> datetime:
    """Get the best available timestamp for a task history document."""
    return task_doc.start_at or task_doc.end_at or task_doc.system_info.created_at


class MetricsService:
    """Service for chip calibration metrics operations."""

    def __init__(
        self,
        task_result_repository: TaskResultHistoryRepository,
        chip_repository: ChipRepository,
    ) -> None:
        self._task_result_repo = task_result_repository
        self._chip_repo = chip_repository

    def extract_entity_metrics(
        self,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        within_hours: int | None = None,
        selection_mode: Literal["latest", "best", "average"] = "latest",
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> dict[str, dict[str, MetricValue]]:
        """Extract metrics for qubits or couplings from task result history.

        Args:
        ----
            chip_id: The chip identifier
            project_id: The project identifier for filtering
            entity_type: "qubit" or "coupling"
            within_hours: Optional time filter in hours
            selection_mode: "latest", "best", or "average"
            start_at: Optional absolute lower bound on ``start_at``
            end_at: Optional absolute upper bound on ``start_at``

        Returns:
        -------
            Dictionary mapping metric_name -> entity_id -> MetricValue

        """
        config = load_metrics_config()
        entity_metrics = config.qubit_metrics if entity_type == "qubit" else config.coupling_metrics
        valid_metric_keys = set(entity_metrics.keys())

        cutoff_time = start_at
        if cutoff_time is None and within_hours is not None and within_hours != 0:
            cutoff_time = now() - timedelta(hours=within_hours)

        return self._extract_metrics(
            chip_id=chip_id,
            project_id=project_id,
            entity_type=entity_type,
            valid_metric_keys=valid_metric_keys,
            selection_mode=selection_mode,
            cutoff_time=cutoff_time,
            end_time=end_at,
            metrics_config=entity_metrics if selection_mode == "best" else None,
            target_units=metric_storage_units(entity_metrics),
            expected_units=metric_expected_units(entity_metrics),
        )

    def get_chip_metrics(
        self,
        chip_id: str,
        project_id: str,
        username: str,
        within_hours: int | None = None,
        selection_mode: Literal["latest", "best", "average"] = "latest",
        start_at: str | datetime | None = None,
        end_at: str | datetime | None = None,
    ) -> ChipMetricsResponse:
        """Get chip calibration metrics for visualization.

        Args:
        ----
            chip_id: The chip identifier
            project_id: The project identifier
            username: The requesting user's name
            within_hours: Optional time filter
            selection_mode: Selection strategy
            start_at: Optional absolute lower bound (ISO8601 string or datetime)
            end_at: Optional absolute upper bound (ISO8601 string or datetime)

        Returns:
        -------
            ChipMetricsResponse with all metrics data

        Raises:
        ------
            NotFoundError: If the chip is not found.

        """
        qubit_count = self._chip_repo.get_qubit_count(project_id, chip_id)
        if qubit_count == 0:
            chip = self._chip_repo.find_by_id(project_id, chip_id)
            if chip is None:
                raise NotFoundError(f"Chip {chip_id} not found in project {project_id}")

        start_at_dt, end_at_dt = _parse_date_range(start_at, end_at)

        qubit_metrics = self.extract_entity_metrics(
            chip_id, project_id, "qubit", within_hours, selection_mode, start_at_dt, end_at_dt
        )
        coupling_metrics = self.extract_entity_metrics(
            chip_id, project_id, "coupling", within_hours, selection_mode, start_at_dt, end_at_dt
        )

        return ChipMetricsResponse(
            chip_id=chip_id,
            username=username,
            qubit_count=qubit_count,
            within_hours=within_hours,
            start_at=start_at_dt,
            end_at=end_at_dt,
            qubit_metrics=qubit_metrics,
            coupling_metrics=coupling_metrics,
        )

    @staticmethod
    def _metric_records_query(
        *,
        chip_id: str,
        qid: str,
        project_id: str,
        metric: str,
        entity_type: Literal["qubit", "coupling"],
        within_days: int | None,
    ) -> dict[str, Any]:
        """Match one entity's results that report ``metric``, excluded ones included."""
        cutoff_time = None
        if within_days is not None and within_days != 0:
            cutoff_time = now() - timedelta(days=within_days)

        query: dict[str, Any] = {
            "project_id": project_id,
            "chip_id": chip_id,
            "task_type": entity_type,
            f"output_parameters.{metric}": {"$exists": True},
        }

        if entity_type == "qubit":
            normalized_qid = normalize_qid(qid)
            qid_variants = list(
                {normalized_qid, qid, f"Q{normalized_qid.zfill(2)}", f"Q{normalized_qid.zfill(3)}"}
            )
            query["qid"] = {"$in": qid_variants}
        else:
            query["qid"] = qid

        if cutoff_time:
            query["start_at"] = {"$gte": cutoff_time}
        return query

    @staticmethod
    def _iter_metric_readings(
        records: Iterable[_MetricRecordT],
        *,
        metric: str,
        entity_type: Literal["qubit", "coupling"],
    ) -> Iterator[tuple[_MetricRecordT, _MetricReading]]:
        """Pair each record with its metric in the raw API unit, skipping unreadable values.

        The history and the series both read their points here, so they always agree.
        """
        config = load_metrics_config()
        entity_metrics = config.qubit_metrics if entity_type == "qubit" else config.coupling_metrics
        metadata = entity_metrics.get(metric)
        target_unit = (
            resolve_metric_storage_unit(metadata.unit, metadata.scale) if metadata else None
        )
        expected_unit = (str(metadata.unit) or None) if metadata else None

        for record in records:
            metric_data = record.output_parameters.get(metric)
            stored, calibrated_at, metric_task_id, unit = _extract_metric_output_info(metric_data)
            # Clients scale a value as target_unit, so it must not carry another dimension
            # (e.g. volts on a frequency), nor be NaN, infinite, or recorded in a unit
            # incompatible with the metric's own.
            value = metric_value_in_unit(stored, unit, target_unit, expected_unit=expected_unit)
            if value is None:
                continue
            stored_error = metric_data.get("error") if isinstance(metric_data, dict) else None
            error = metric_value_in_unit(
                stored_error, unit, target_unit, expected_unit=expected_unit
            )
            reading = _MetricReading(
                value=value,
                error=error,
                unit=target_unit.value if target_unit is not None else (unit or "").strip() or None,
                calibrated_at=calibrated_at,
                task_id=metric_task_id or record.task_id,
            )
            yield record, reading

    def get_metric_history(
        self,
        chip_id: str,
        qid: str,
        project_id: str,
        username: str,
        metric: str,
        entity_type: Literal["qubit", "coupling"],
        limit: int | None = None,
        within_days: int | None = 30,
    ) -> QubitMetricHistoryResponse:
        """Get historical metric data for a specific qubit or coupling.

        Args:
        ----
            chip_id: The chip identifier
            qid: The qubit or coupling identifier
            project_id: The project identifier
            username: The requesting user's name
            metric: Metric name to retrieve history for
            entity_type: "qubit" or "coupling"
            limit: Maximum number of history items
            within_days: Optional filter to last N days

        Returns:
        -------
            QubitMetricHistoryResponse with historical metric data

        """
        query = self._metric_records_query(
            chip_id=chip_id,
            qid=qid,
            project_id=project_id,
            metric=metric,
            entity_type=entity_type,
            within_days=within_days,
        )
        task_results = self._task_result_repo.find(
            query, sort=[("start_at", SortDirection.DESCENDING)], limit=limit
        )
        history_items = [
            MetricHistoryItem(
                value=reading.value,
                execution_id=task_doc.execution_id,
                task_id=reading.task_id,
                timestamp=_get_task_timestamp(task_doc),
                calibrated_at=reading.calibrated_at,
                name=task_doc.name,
                input_parameters=task_doc.input_parameters or None,
                output_parameters=task_doc.output_parameters or None,
                excluded=task_doc.excluded,
                excluded_reason=task_doc.excluded_reason,
                excluded_by_user_id=task_doc.excluded_by_user_id,
                excluded_by=task_doc.excluded_by,
                excluded_at=task_doc.excluded_at,
            )
            for task_doc, reading in self._iter_metric_readings(
                task_results, metric=metric, entity_type=entity_type
            )
        ]

        if not history_items:
            logger.warning(
                "No task history found for project=%s, chip=%s, qid=%s, metric=%s",
                project_id,
                chip_id,
                qid,
                metric,
            )

        return QubitMetricHistoryResponse(
            chip_id=chip_id,
            qid=qid,
            metric_name=metric,
            username=username,
            history=history_items,
        )

    def get_metric_series(
        self,
        chip_id: str,
        qid: str,
        project_id: str,
        username: str,
        metric: str,
        entity_type: Literal["qubit", "coupling"],
        limit: int | None = None,
        within_days: int | None = 30,
    ) -> MetricSeriesResponse:
        """Get the chart points of one metric for a qubit or coupling, newest first.

        Returns the points of ``get_metric_history`` for the same arguments, but reads only
        ``metric`` and the fields that identify its source from the repository.
        """
        query = self._metric_records_query(
            chip_id=chip_id,
            qid=qid,
            project_id=project_id,
            metric=metric,
            entity_type=entity_type,
            within_days=within_days,
        )
        rows = self._task_result_repo.find_metric_series(
            query, metric=metric, sort=[("start_at", SortDirection.DESCENDING)], limit=limit
        )
        points = [
            CompactMetricPoint(
                value=reading.value,
                error=reading.error,
                unit=reading.unit,
                execution_id=row.execution_id,
                task_id=reading.task_id,
                timestamp=_get_task_timestamp(row),
                calibrated_at=reading.calibrated_at,
                name=row.name,
                excluded=row.excluded,
                excluded_reason=row.excluded_reason,
                excluded_by_user_id=row.excluded_by_user_id,
                excluded_by=row.excluded_by,
                excluded_at=row.excluded_at,
            )
            for row, reading in self._iter_metric_readings(
                rows, metric=metric, entity_type=entity_type
            )
        ]
        return MetricSeriesResponse(
            chip_id=chip_id, qid=qid, metric_name=metric, username=username, points=points
        )

    def generate_metrics_pdf(
        self,
        chip_id: str,
        project_id: str,
        username: str,
        within_hours: int | None = None,
        selection_mode: Literal["latest", "best", "average"] = "latest",
        start_at: str | datetime | None = None,
        end_at: str | datetime | None = None,
    ) -> tuple[BytesIO, str, str | None]:
        """Generate a PDF report for chip metrics.

        Args:
        ----
            chip_id: The chip identifier
            project_id: The project identifier
            username: The requesting user's name
            within_hours: Optional time filter
            selection_mode: Selection strategy
            start_at: Optional absolute lower bound (ISO8601 string or datetime)
            end_at: Optional absolute upper bound (ISO8601 string or datetime)

        Returns:
        -------
            Tuple of (pdf_buffer, filename, topology_id)

        Raises:
        ------
            NotFoundError: If the chip is not found.
            OperationFailedError: If PDF generation fails.

        """
        from qdash.api.lib.metrics_pdf import MetricsPDFGenerator

        chip = self._chip_repo.find_by_id(project_id, chip_id)
        if chip is None:
            raise NotFoundError(f"Chip {chip_id} not found")

        qubit_count = self._chip_repo.get_qubit_count(project_id, chip_id)

        start_at_dt, end_at_dt = _parse_date_range(start_at, end_at)

        qubit_metrics_data = self.extract_entity_metrics(
            chip_id, project_id, "qubit", within_hours, selection_mode, start_at_dt, end_at_dt
        )
        coupling_metrics_data = self.extract_entity_metrics(
            chip_id, project_id, "coupling", within_hours, selection_mode, start_at_dt, end_at_dt
        )

        metrics_response = ChipMetricsResponse(
            chip_id=chip_id,
            username=username,
            qubit_count=qubit_count,
            within_hours=within_hours,
            start_at=start_at_dt,
            end_at=end_at_dt,
            qubit_metrics=qubit_metrics_data,
            coupling_metrics=coupling_metrics_data,
        )

        try:
            generator = MetricsPDFGenerator(
                metrics_response=metrics_response,
                within_hours=within_hours,
                selection_mode=selection_mode,
                topology_id=chip.topology_id,
            )
            pdf_buffer = generator.generate_pdf()
        except Exception as e:
            raise OperationFailedError(
                code=METRICS_PDF_FAILED, message="Failed to generate the metrics PDF report"
            ) from e

        timestamp = local_now().strftime("%Y%m%d_%H%M%S")
        filename = f"metrics_report_{chip_id}_{timestamp}.pdf"

        return pdf_buffer, filename, chip.topology_id

    def _extract_metrics(
        self,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        valid_metric_keys: set[str],
        selection_mode: Literal["latest", "best", "average"],
        cutoff_time: Any | None,
        end_time: Any | None = None,
        metrics_config: dict[str, Any] | None = None,
        target_units: dict[str, Unit | None] | None = None,
        expected_units: dict[str, str] | None = None,
    ) -> dict[str, dict[str, MetricValue]]:
        """Extract metrics using the appropriate aggregation strategy."""
        if not valid_metric_keys:
            return {key: {} for key in valid_metric_keys}

        try:
            if selection_mode == "best":
                metric_modes: dict[str, Literal["maximize", "minimize"]] = {}
                if metrics_config is not None and len(metrics_config) > 0:
                    for key in valid_metric_keys:
                        mode = metrics_config[key].evaluation.mode
                        if mode in ("maximize", "minimize"):
                            metric_modes[key] = mode
                if not metric_modes:
                    return {key: {} for key in valid_metric_keys}
                agg_results = self._task_result_repo.aggregate_best_metrics(
                    chip_id=chip_id,
                    project_id=project_id,
                    entity_type=entity_type,
                    metric_modes=metric_modes,
                    cutoff_time=cutoff_time,
                    end_time=end_time,
                    target_units=target_units,
                    expected_units=expected_units,
                )
            elif selection_mode == "average":
                agg_results = self._task_result_repo.aggregate_average_metrics(
                    chip_id=chip_id,
                    project_id=project_id,
                    entity_type=entity_type,
                    metric_keys=valid_metric_keys,
                    cutoff_time=cutoff_time,
                    end_time=end_time,
                    target_units=target_units,
                    expected_units=expected_units,
                )
            else:  # latest
                agg_results = self._task_result_repo.aggregate_latest_metrics(
                    chip_id=chip_id,
                    project_id=project_id,
                    entity_type=entity_type,
                    metric_keys=valid_metric_keys,
                    cutoff_time=cutoff_time,
                    end_time=end_time,
                    target_units=target_units,
                    expected_units=expected_units,
                )
        except Exception as e:
            raise OperationFailedError(
                code=METRICS_QUERY_FAILED, message="Failed to query the calibration metrics"
            ) from e

        metrics_data: dict[str, dict[str, MetricValue]] = {key: {} for key in valid_metric_keys}
        for metric_name, entity_values in agg_results.items():
            for entity_id, result in entity_values.items():
                metrics_data[metric_name][entity_id] = MetricValue(
                    value=result["value"],
                    task_id=result["task_id"],
                    execution_id=result["execution_id"],
                    stddev=result.get("stddev"),
                )

        return metrics_data
