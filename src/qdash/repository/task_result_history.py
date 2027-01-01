"""MongoDB implementation of TaskResultHistoryRepository.

This module provides the concrete MongoDB implementation for task result
history persistence operations.
"""

import logging
import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal, TypeAlias, TypeVar

from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

from qdash.common.config.path_resolver import to_portable_calib_data_paths
from qdash.common.units.metrics import (
    can_convert_metric_unit,
    convert_metric_value,
    is_compatible_metric_unit,
    merge_unit_average_buckets,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionModel
from qdash.datamodel.field_types import ElapsedSeconds, TimezoneAwareDatetime
from qdash.datamodel.graph_node_id import GraphNodeKey
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import (
    RECOVERABLE_NATIVE_EXPORT_STATUSES,
    BaseTaskResultModel,
    NativeExportRecord,
    NativeExportStatus,
    TaskResultInputParameter,
    TaskResultOutputParameter,
    validate_task_result_input_parameters,
    validate_task_result_output_parameters,
)
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.odm import SortDirection, encode_bson
from qdash.plugin_sdk import TaskWarning
from qdash.repository.lookups import current_cooldown_id, user_id_for_username
from qdash.repository.metric_pipeline import FINITE_METRIC_VALUE_STAGE
from qdash.repository.types import MetricAggregateResult, MetricAggregates

if TYPE_CHECKING:
    from qdash.plugin_sdk import Unit

logger = logging.getLogger(__name__)

ProjectionT = TypeVar("ProjectionT")

# The stored task result this repository returns. Services name it through this alias so they
# depend on the repository's contract, not on the persistence model.
TaskResultHistoryRecord: TypeAlias = TaskResultHistoryDocument


# Counts the figures the API serves by index: the paths that are not blank.
_COUNT_FIGURES = {
    "$size": {
        "$filter": {
            "input": {"$ifNull": ["$figure_path", []]},
            "as": "p",
            "cond": {
                "$and": [
                    {"$eq": [{"$type": "$$p"}, "string"]},
                    {"$gt": [{"$strLenCP": {"$trim": {"input": "$$p"}}}, 0]},
                ]
            },
        }
    }
}


class TaskResultListRow(BaseModel):
    """Projection of a task result to the fields an investigation list row shows.

    Parameters, notes, raw data and system info are left in MongoDB: a list page reads only
    these, and the full document is read when one result is opened. MongoDB also reduces the
    stack trace and the figure paths to what the row shows of them; ``stack_trace`` and
    ``figure_path`` are set only on a row built from a full document.
    """

    task_id: str
    name: str
    qid: str = ""
    chip_id: str
    status: str
    execution_id: str
    user_id: str | None = None
    username: str = ""
    message: str | None = ""
    has_stack_trace: bool | None = None
    figure_count: int | None = None
    stack_trace: str | None = ""
    source_task_id: str | None = None
    invocation: TaskInvocation | None = None
    warnings: Annotated[list[TaskWarning] | None, Field(default_factory=list)]
    figure_path: Annotated[list[str] | None, Field(default_factory=list)]
    start_at: TimezoneAwareDatetime = None
    end_at: TimezoneAwareDatetime = None
    elapsed_time: ElapsedSeconds = None

    class Settings:
        """Read only the list fields."""

        projection: ClassVar[dict[str, Any]] = {
            "_id": 0,
            "task_id": 1,
            "name": 1,
            "qid": 1,
            "chip_id": 1,
            "status": 1,
            "execution_id": 1,
            "user_id": 1,
            "username": 1,
            "message": 1,
            "has_stack_trace": {"$gt": [{"$strLenCP": {"$ifNull": ["$stack_trace", ""]}}, 0]},
            "figure_count": _COUNT_FIGURES,
            "source_task_id": 1,
            "invocation": 1,
            "warnings": 1,
            "start_at": 1,
            "end_at": 1,
            "elapsed_time": 1,
        }


class MuxTaskRow(BaseModel):
    """Projection of a task result to the fields a MUX detail cell shows.

    Run parameters, system info, the stack trace and user notes stay in MongoDB.
    """

    task_id: str
    qid: str = ""
    name: str
    status: str
    message: str = ""
    input_parameters: dict[str, TaskResultInputParameter] = Field(default_factory=dict)
    output_parameters: dict[str, TaskResultOutputParameter] = Field(default_factory=dict)
    output_parameter_names: list[str] = Field(default_factory=list)
    note: dict[str, Any] = Field(default_factory=dict)
    figure_path: list[str] = Field(default_factory=list)
    json_figure_path: list[str] = Field(default_factory=list)
    raw_data_path: list[str] = Field(default_factory=list)
    start_at: TimezoneAwareDatetime = None
    end_at: TimezoneAwareDatetime = None
    elapsed_time: ElapsedSeconds = None
    task_type: str | None = None
    warnings: list[TaskWarning] = Field(default_factory=list)
    backend: str | None = None

    class Settings:
        """Read only the MUX cell fields."""

        projection: ClassVar[dict[str, int]] = {
            "_id": 0,
            "task_id": 1,
            "qid": 1,
            "name": 1,
            "status": 1,
            "message": 1,
            "input_parameters": 1,
            "output_parameters": 1,
            "output_parameter_names": 1,
            "note": 1,
            "figure_path": 1,
            "json_figure_path": 1,
            "raw_data_path": 1,
            "start_at": 1,
            "end_at": 1,
            "elapsed_time": 1,
            "task_type": 1,
            "warnings": 1,
            "backend": 1,
        }


# Stored fields a latest-result summary is built from.
_SUMMARY_STORED_FIELDS: dict[str, int] = {
    "_id": 0,
    "task_id": 1,
    "execution_id": 1,
    "qid": 1,
    "name": 1,
    "status": 1,
    "message": 1,
    "output_parameter_names": 1,
    "start_at": 1,
    "end_at": 1,
    "elapsed_time": 1,
    "task_type": 1,
    # Not ``invocation.settings``, which can hold whole sweep arrays.
    "invocation.step_id": 1,
    "invocation.call_id": 1,
    "invocation.plan_digest": 1,
    "warnings": 1,
}


class TaskResultSummaryRow(BaseModel):
    """Projection of a task result to the fields a chip-wide latest-result summary shows.

    Parameters, call settings, notes, artifact paths, the stack trace and system info stay in
    MongoDB, which also reduces the figure paths to their count.
    """

    task_id: str
    execution_id: str
    qid: str = ""
    name: str
    status: str
    message: str = ""
    output_parameter_names: list[str] | None = None
    figure_count: int = 0
    start_at: TimezoneAwareDatetime = None
    end_at: TimezoneAwareDatetime = None
    elapsed_time: ElapsedSeconds = None
    task_type: str | None = None
    invocation: TaskInvocation | None = None
    warnings: list[TaskWarning] = Field(default_factory=list)

    class Settings:
        """Read only the summary fields."""

        projection: ClassVar[dict[str, Any]] = {
            **_SUMMARY_STORED_FIELDS,
            "figure_count": _COUNT_FIGURES,
        }


class _ProgressInvocation(BaseModel):
    """The planned call of a task result, as progress groups a segment's tasks."""

    step_id: str | None = None
    call_id: str | None = None


_PROGRESS_FIELDS: dict[str, Any] = {
    "_id": 0,
    "task_id": 1,
    "execution_id": 1,
    "name": 1,
    "qid": 1,
    "status": 1,
    "invocation.step_id": 1,
    "invocation.call_id": 1,
}


class TaskProgressRow(BaseModel):
    """Projection of a task result to what a run's step progress counts.

    ``step_id`` is the planned step it ran (its invocation's), which tells the steps of one
    Execution apart when Workflow Core V2 ran several in it; ``None`` without one. The figure
    paths are read only as a :class:`TaskProgressFigureRow`.
    """

    task_id: str
    execution_id: str
    name: str
    qid: str = ""
    status: str
    figure_path: list[str] = Field(default_factory=list)
    invocation: _ProgressInvocation | None = None

    @property
    def step_id(self) -> str | None:
        return self.invocation.step_id if self.invocation is not None else None

    @property
    def call_id(self) -> str | None:
        return self.invocation.call_id if self.invocation is not None else None

    @field_validator("figure_path", mode="before")
    @classmethod
    def _missing_paths_are_none(cls, value: Any) -> Any:
        """A result stored without figure paths has none."""
        return [] if value is None else value

    class Settings:
        """Read only the progress fields."""

        projection: ClassVar[dict[str, Any]] = _PROGRESS_FIELDS


class TaskProgressFigureRow(TaskProgressRow):
    """A progress row with the task's figure paths."""

    class Settings(TaskProgressRow.Settings):
        """Read the progress fields and the figure paths."""

        projection: ClassVar[dict[str, Any]] = {**_PROGRESS_FIELDS, "figure_path": 1}


class TaskGraphRow(BaseModel):
    """Projection of a task result to what an execution graph aggregates.

    Parameters, notes, artifact paths, raw data and the stack trace stay in MongoDB.
    """

    task_id: str
    name: str
    qid: str = ""
    status: str
    upstream_id: str | None = None
    invocation: TaskInvocation | None = None
    warnings: list[TaskWarning] = Field(default_factory=list)
    start_at: TimezoneAwareDatetime = None
    end_at: TimezoneAwareDatetime = None
    elapsed_time: ElapsedSeconds = None

    @field_validator("warnings", mode="before")
    @classmethod
    def _missing_warnings_are_none(cls, value: Any) -> Any:
        """A result stored before warnings were recorded has none."""
        return [] if value is None else value

    class Settings:
        """Read only the graph fields."""

        projection: ClassVar[dict[str, Any]] = {
            "_id": 0,
            "task_id": 1,
            "name": 1,
            "qid": 1,
            "status": 1,
            "upstream_id": 1,
            # Only the call identity: an invocation also holds the call's full settings.
            "invocation.step_id": 1,
            "invocation.call_id": 1,
            "warnings": 1,
            "start_at": 1,
            "end_at": 1,
            "elapsed_time": 1,
        }


def graph_node_query(key: GraphNodeKey) -> dict[str, Any]:
    """The conditions that match the results an execution graph groups under ``key``.

    None in a MongoDB condition matches both a null and a missing field, as rows read them.
    """
    if key.kind == "task":
        return {"invocation": None, "name": key.name}
    return {
        "invocation": {"$ne": None},
        "invocation.step_id": key.step_id,
        "invocation.call_id": key.name,
    }


class MetricSeriesRow(BaseModel):
    """Projection of a task result to one metric's record and where it came from.

    ``output_parameters`` holds only the requested metric.
    """

    task_id: str
    execution_id: str
    name: str
    output_parameters: dict[str, TaskResultOutputParameter] = Field(default_factory=dict)
    start_at: TimezoneAwareDatetime = None
    end_at: TimezoneAwareDatetime = None
    # Only its creation time is read: it dates a result that has no start or end time.
    system_info: SystemInfoModel
    excluded: bool = False
    excluded_reason: str = ""
    excluded_by_user_id: str | None = None
    excluded_by: str | None = None
    excluded_at: datetime | None = None

    @field_validator("output_parameters", mode="before")
    @classmethod
    def _drop_boolean_errors(cls, value: Any) -> Any:
        """Read a boolean ``error`` as missing before the parameter model reads it as 0 or 1."""
        if not isinstance(value, dict):
            return value
        return {
            name: {**output, "error": None}
            if isinstance(output, dict) and isinstance(output.get("error"), bool)
            else output
            for name, output in value.items()
        }


# Fields of ``MetricSeriesRow`` besides the metric itself.
_METRIC_SERIES_FIELDS: dict[str, int] = {
    "_id": 0,
    "task_id": 1,
    "execution_id": 1,
    "name": 1,
    "start_at": 1,
    "end_at": 1,
    "system_info.created_at": 1,
    "excluded": 1,
    "excluded_reason": 1,
    "excluded_by_user_id": 1,
    "excluded_by": 1,
    "excluded_at": 1,
}


def _latest_per_qid_and_name(
    *,
    project_id: str,
    chip_id: str,
    qids: list[str],
    task_names: list[str],
    fields: "Mapping[str, int] | None" = None,
) -> list[dict[str, Any]]:
    """Pipeline keeping the latest result (by ``end_at``) of each (qid, task name) pair.

    ``fields`` projects each result before grouping, so the group stage carries only them.
    """
    pipeline: list[dict[str, Any]] = [
        {
            "$match": {
                "project_id": project_id,
                "chip_id": chip_id,
                "qid": {"$in": qids},
                "name": {"$in": task_names},
            }
        },
        {"$sort": {"name": 1, "qid": 1, "end_at": -1}},
    ]
    if fields is not None:
        # The grouping keys must survive the projection.
        pipeline.append({"$project": {**fields, "qid": 1, "name": 1}})
    pipeline += [
        {"$group": {"_id": {"qid": "$qid", "name": "$name"}, "doc": {"$first": "$$ROOT"}}},
        {"$replaceRoot": {"newRoot": "$doc"}},
        # Coerce legacy null values so historical dirty rows still parse.
        {
            "$set": {
                "upstream_id": {"$ifNull": ["$upstream_id", ""]},
                "message": {"$ifNull": ["$message", ""]},
                "warnings": {"$ifNull": ["$warnings", []]},
            }
        },
    ]
    return pipeline


def _number(value: Any) -> float | None:
    """Return ``value`` as a float, or ``None`` for nulls, NaN, infinities, and non-numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _to_target(
    value: float | None,
    unit: str | None,
    metric: str,
    target_units: "Mapping[str, Unit | None] | None",
    expected_units: "Mapping[str, str] | None" = None,
) -> float | None:
    """Convert a value recorded in ``unit`` to the metric's target unit, if one is given.

    Returns ``None`` for a value labeled with a unit that cannot convert to the target, for an
    unlabeled value of a metric that has a target (its scale is unknown), or, without a target,
    for one incompatible with the metric's declared ``expected_units`` entry, so callers never
    select or pool it as if it were in the metric's unit.
    """
    if value is None:
        return None
    target = target_units.get(metric) if target_units is not None else None
    labeled = isinstance(unit, str) and unit.strip() != ""
    if target is None:
        expected = expected_units.get(metric) if expected_units is not None else None
        if labeled and not is_compatible_metric_unit(unit, expected):
            return None
        if target_units is None:
            return value
    elif not labeled or not can_convert_metric_unit(unit, target):
        return None
    return convert_metric_value(value, unit if labeled else None, target)


def _build_start_at_filter(
    cutoff_time: datetime | None, end_time: datetime | None
) -> dict[str, datetime] | None:
    """Build a MongoDB range filter on ``start_at`` from optional bounds."""
    bounds: dict[str, datetime] = {}
    if cutoff_time is not None:
        bounds["$gte"] = cutoff_time
    if end_time is not None:
        bounds["$lte"] = end_time
    return bounds or None


def _metric_match_stage(
    *,
    chip_id: str,
    project_id: str,
    entity_type: str,
    metric_keys: set[str],
    cutoff_time: datetime | None,
    end_time: datetime | None,
) -> dict[str, Any]:
    """Match completed, non-excluded results of the project that report any of the metrics."""
    match_stage: dict[str, Any] = {
        "chip_id": chip_id,
        "project_id": project_id,
        "task_type": entity_type,
        "status": "completed",
        "excluded": {"$ne": True},
        # Test the stored outputs, not ``output_parameter_names``: legacy rows may carry
        # outputs with an empty or missing name list.
        "$or": [{f"output_parameters.{m}": {"$exists": True}} for m in metric_keys],
    }
    start_at_filter = _build_start_at_filter(cutoff_time, end_time)
    if start_at_filter is not None:
        match_stage["start_at"] = start_at_filter
    return match_stage


def _unclaimed(at: datetime) -> dict[str, Any]:
    """Matches a task result whose export no worker holds an unexpired claim on at ``at``."""
    return {
        "$or": [
            {"native_export.claim_expires_at": None},
            {"native_export.claim_expires_at": {"$lte": at}},
        ]
    }


def _new_document(
    task: BaseTaskResultModel, execution_model: ExecutionModel
) -> TaskResultHistoryDocument:
    """The document of a task result that is not stored yet."""
    return TaskResultHistoryDocument.from_datamodel(
        task=task,
        execution_model=execution_model,
        user_id=user_id_for_username(execution_model.username),
        cooldown_id=current_cooldown_id(
            project_id=execution_model.project_id, chip_id=execution_model.chip_id
        ),
    )


def upsert_task_result(
    task: BaseTaskResultModel, execution_model: ExecutionModel
) -> TaskResultHistoryDocument:
    """Insert the task result, or write it over the stored one of the same task ID."""
    doc = TaskResultHistoryDocument.find_one(
        {"project_id": execution_model.project_id, "task_id": task.task_id}
    ).run()
    if doc is None:
        doc = _new_document(task, execution_model)
        doc.save()
        return doc
    doc.project_id = execution_model.project_id
    doc.user_id = user_id_for_username(execution_model.username)
    doc.username = execution_model.username
    doc.name = task.name
    doc.upstream_id = task.upstream_id
    doc.status = task.status
    doc.message = task.message
    doc.stack_trace = task.stack_trace
    doc.input_parameters = validate_task_result_input_parameters(task.input_parameters)
    doc.output_parameters = validate_task_result_output_parameters(task.output_parameters)
    doc.output_parameter_names = task.output_parameter_names
    doc.run_parameters = task.run_parameters
    doc.quality_metrics = task.quality_metrics
    doc.warnings = list(task.warnings)
    doc.note = task.note
    doc.figure_path = to_portable_calib_data_paths(task.figure_path)
    doc.json_figure_path = to_portable_calib_data_paths(task.json_figure_path)
    doc.raw_data_path = to_portable_calib_data_paths(task.raw_data_path)
    doc.start_at = task.start_at
    doc.end_at = task.end_at
    doc.elapsed_time = (
        task.elapsed_time.total_seconds()
        if task.elapsed_time is not None and task.elapsed_time != timedelta(0)
        else None
    )
    doc.task_type = task.task_type
    doc.system_info = task.system_info
    doc.qid = getattr(task, "qid", "")
    doc.invocation = task.invocation
    doc.execution_id = execution_model.execution_id
    doc.tags = execution_model.tags
    doc.chip_id = execution_model.chip_id
    if execution_model.backend is not None:
        doc.backend = execution_model.backend
    # Refresh the cool-down tag in case it changed between writes.
    doc.cooldown_id = current_cooldown_id(
        project_id=execution_model.project_id,
        chip_id=execution_model.chip_id,
    )
    if task.native_export is not None:
        # Another worker may have advanced the record since this task last stored it, or may
        # be exporting right now, so only a later revision replaces it, and never a claim.
        revision = task.native_export.revision
        earlier: list[dict[str, Any]] = [{"native_export.revision": {"$lt": revision}}]
        if revision > 0:
            # A record stored before revisions existed has none, which counts as 0.
            earlier.append({"native_export.revision": None})
        TaskResultHistoryDocument.get_collection().update_one(
            {
                "_id": doc.id,
                "$or": [
                    {"native_export": None},
                    {"$and": [{"$or": earlier}, _unclaimed(now())]},
                ],
            },
            {"$set": {"native_export": encode_bson(task.native_export)}},
        )
    # Everything but the export record, which only the update above may replace.
    fields = doc.to_bson(include_id=False)
    fields.pop("native_export", None)
    return doc.set(fields)


class MongoTaskResultHistoryRepository:
    """MongoDB implementation of TaskResultHistoryRepository.

    This class encapsulates all MongoDB-specific logic for task result
    history persistence.

    Example
    -------
        >>> repo = MongoTaskResultHistoryRepository()
        >>> results = repo.find_latest_by_chip_and_qids(
        ...     project_id="proj-1",
        ...     chip_id="64Qv3",
        ...     qids=["0", "1", "2", "3"],
        ...     task_names=["CheckRabi", "CheckT1"],
        ... )

    """

    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        """Save a task result to the history.

        Parameters
        ----------
        task : BaseTaskResultModel
            The task result to save
        execution_model : ExecutionModel
            The parent execution context

        """
        upsert_task_result(task, execution_model)

    def set_source_task_id(
        self,
        *,
        project_id: str | None,
        task_id: str,
        source_task_id: str,
    ) -> None:
        """Set source_task_id on a task result document."""
        TaskResultHistoryDocument.get_collection().update_one(
            {"project_id": project_id, "task_id": task_id},
            {"$set": {"source_task_id": source_task_id}},
        )

    def record_github_sync(
        self, result: TaskResultHistoryDocument, sync: "Mapping[str, Any]"
    ) -> None:
        """Record on a stored task result how publishing its values to GitHub went."""
        TaskResultHistoryDocument.get_collection().update_one(
            {"_id": result.id}, {"$set": {"note.github_sync": dict(sync)}}
        )

    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: dict[str, object]
    ) -> None:
        """Store one live progress snapshot in each given task's calibration metadata."""
        if not task_ids:
            return
        TaskResultHistoryDocument.get_collection().update_many(
            {"project_id": project_id, "task_id": {"$in": list(task_ids)}},
            {"$set": {"note.progress": progress}},
        )

    def update_raw_data_path(
        self, *, project_id: str | None, task_id: str, raw_data_path: list[str]
    ) -> None:
        """Store the task's saved raw data paths without touching the rest of its record."""
        TaskResultHistoryDocument.get_collection().update_one(
            {"project_id": project_id, "task_id": task_id},
            {"$set": {"raw_data_path": to_portable_calib_data_paths(raw_data_path)}},
        )

    def update_native_export(
        self,
        *,
        project_id: str | None,
        task_id: str,
        native_export: NativeExportRecord,
        expected: NativeExportRecord | None = None,
        unclaimed_at: datetime | None = None,
    ) -> bool:
        """Store the task's native export record without touching the rest of its result.

        The write is a compare-and-set: it applies only while the stored record still has the
        revision, claim, status, and attempts of ``expected``, or, without ``expected``, while
        the result has no record. With ``unclaimed_at``, it also applies only when no worker
        holds an unexpired claim on the record at that time. Returns whether the record was
        stored; False when the task result does not exist or a condition did not hold.
        """
        query: dict[str, Any] = {"project_id": project_id, "task_id": task_id}
        if expected is None:
            # No record is no claim either.
            query["native_export"] = None
        else:
            query["native_export.status"] = expected.status.value
            query["native_export.attempts"] = expected.attempts
            query["native_export.claim_id"] = expected.claim_id
            # A record stored before revisions existed has none.
            query["native_export.revision"] = (
                expected.revision if expected.revision > 0 else {"$in": [0, None]}
            )
            if unclaimed_at is not None:
                query |= _unclaimed(unclaimed_at)
        result = TaskResultHistoryDocument.get_collection().update_one(
            query, {"$set": {"native_export": encode_bson(native_export)}}
        )
        return result.matched_count > 0

    def find_native_export(
        self, *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        """Whether the task result exists, and its native export record if it has one."""
        row = TaskResultHistoryDocument.get_collection().find_one(
            {"project_id": project_id, "task_id": task_id}, {"native_export": 1}
        )
        if row is None:
            return False, None
        stored = row.get("native_export")
        return True, None if stored is None else NativeExportRecord.model_validate(stored)

    def insert_task_result_if_absent(
        self, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> bool:
        """Atomically insert the task result; False when one with its task ID is stored."""
        document = _new_document(task, execution_model).to_bson(include_id=False)
        # The equality conditions of an upsert already set the fields they name.
        key = {name: document.pop(name) for name in ("project_id", "task_id")}
        try:
            result = TaskResultHistoryDocument.get_collection().update_one(
                key, {"$setOnInsert": document}, upsert=True
            )
        except DuplicateKeyError:
            # Another upsert inserted it between this one's lookup and insert.
            return False
        return result.upserted_id is not None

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
        result = TaskResultHistoryDocument.get_collection().update_one(
            {
                "project_id": project_id,
                "task_id": task_id,
                "native_export.claim_id": {"$type": "string"},
                "native_export.claim_expires_at": {"$gt": claimed_at or now()},
            },
            {
                "$set": {"native_export.resync_requested": True},
                "$addToSet": {
                    "native_export.published_parameters": {"$each": list(published_parameters)},
                    "native_export.resync_parameters": {"$each": list(published_parameters)},
                },
                "$inc": {"native_export.revision": 1},
            },
        )
        return result.matched_count > 0

    def list_pending_native_exports(
        self,
        *,
        project_id: str | None,
        chip_id: str | None = None,
        execution_id: str | None = None,
        statuses: Sequence[NativeExportStatus] = RECOVERABLE_NATIVE_EXPORT_STATUSES,
    ) -> list[TaskResultHistoryDocument]:
        """Task results whose native export is in one of ``statuses``, oldest first.

        The task's own status does not matter: an interrupted task is recorded as failed
        although the database holds the values it published.
        """
        query: dict[str, Any] = {
            "project_id": project_id,
            "native_export.status": {"$in": [status.value for status in statuses]},
        }
        if chip_id is not None:
            query["chip_id"] = chip_id
        if execution_id is not None:
            query["execution_id"] = execution_id
        return self.find(query, sort=[("start_at", SortDirection.ASCENDING)])

    def find_latest_by_chip_and_qids(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[TaskResultHistoryDocument]:
        """Find the latest task result for each (qid, task name) pair.

        Collapses to the latest per group inside MongoDB instead of returning
        every matching document and deduping in Python, so cost does not grow
        with history depth. The ``$sort`` key is aligned with the
        ``(project_id, chip_id, name, qid, end_at desc)`` index.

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
        list[TaskResultHistoryDocument]
            One task result document per (qid, name) — the latest by end_at.

        """
        pipeline = _latest_per_qid_and_name(
            project_id=project_id, chip_id=chip_id, qids=qids, task_names=task_names
        )
        results: list[TaskResultHistoryDocument] = list(
            TaskResultHistoryDocument.aggregate(
                pipeline,
                projection_model=TaskResultHistoryDocument,
            ).run()
        )
        return results

    def find_latest_mux_tasks(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[MuxTaskRow]:
        """The latest result of each (qid, task name) pair, read as MUX detail cells.

        Same selection as ``find_latest_by_chip_and_qids``, but only the fields a MUX cell
        returns leave MongoDB, and they are not parsed into full documents.
        """
        pipeline = _latest_per_qid_and_name(
            project_id=project_id,
            chip_id=chip_id,
            qids=qids,
            task_names=task_names,
            fields=MuxTaskRow.Settings.projection,
        )
        return TaskResultHistoryDocument.aggregate(pipeline, projection_model=MuxTaskRow).run()

    def find_latest_summary_by_chip_and_qids(
        self,
        *,
        project_id: str,
        chip_id: str,
        qids: list[str],
        task_names: list[str],
    ) -> list[TaskResultSummaryRow]:
        """The latest result of each (qid, task name) pair, read as summaries.

        Same selection as ``find_latest_by_chip_and_qids``, but only the summary fields leave
        MongoDB, and the figures are counted there.
        """
        pipeline = _latest_per_qid_and_name(
            project_id=project_id,
            chip_id=chip_id,
            qids=qids,
            task_names=task_names,
            # The figure paths must reach the final projection, which counts them.
            fields={**_SUMMARY_STORED_FIELDS, "figure_path": 1},
        )
        return TaskResultHistoryDocument.aggregate(
            pipeline, projection_model=TaskResultSummaryRow
        ).run()

    def find_metric_series(
        self,
        query: dict[str, Any],
        *,
        metric: str,
        sort: list[tuple[str, SortDirection]],
        limit: int | None = None,
    ) -> list[MetricSeriesRow]:
        """Find task results as ``find`` does, reading only ``metric`` of their outputs.

        The other parameters, notes, artifact paths and stack traces stay in MongoDB.
        """
        if not metric or "." in metric or metric.startswith("$"):
            # Not the name of one stored output; MongoDB rejects some of these as a field path.
            return []
        pipeline: list[dict[str, Any]] = [{"$match": query}, {"$sort": dict(sort)}]
        if limit is not None and limit != 0:
            pipeline.append({"$limit": limit})
        pipeline.append({"$project": {**_METRIC_SERIES_FIELDS, f"output_parameters.{metric}": 1}})
        return TaskResultHistoryDocument.aggregate(pipeline, projection_model=MetricSeriesRow).run()

    def find(
        self,
        query: dict[str, Any],
        sort: list[tuple[str, SortDirection]] | None = None,
        limit: int | None = None,
        max_time_ms: int | None = None,
    ) -> list[TaskResultHistoryDocument]:
        """Find task results by query.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB query dict
        sort : list[tuple[str, SortDirection]] | None
            Optional sort specification
        limit : int | None
            Optional limit
        max_time_ms : int | None
            Optional server-side time limit of the query (``maxTimeMS``)

        Returns
        -------
        list[TaskResultHistoryDocument]
            List of matching documents

        """
        if max_time_ms is not None:
            finder = TaskResultHistoryDocument.find(query, max_time_ms=max_time_ms)
        else:
            finder = TaskResultHistoryDocument.find(query)
        if sort is not None and len(sort) > 0:
            finder = finder.sort(sort)
        if limit is not None and limit != 0:
            finder = finder.limit(limit)
        return list(finder.run())

    def find_by_task_id(self, *, project_id: str, task_id: str) -> TaskResultHistoryDocument | None:
        """The task result with ``task_id`` in a project, or None."""
        return TaskResultHistoryDocument.find_one(
            {"project_id": project_id, "task_id": task_id}
        ).run()

    def list_by_task_ids(
        self, *, project_id: str, task_ids: "Sequence[str]"
    ) -> list[TaskResultHistoryDocument]:
        """A project's task results with the given IDs, in one query."""
        return TaskResultHistoryDocument.find(
            {"project_id": project_id, "task_id": {"$in": list(task_ids)}}
        ).run()

    def list_by_execution(
        self,
        *,
        project_id: str,
        execution_id: str,
        order_by: Literal["start_at", "end_at"] = "start_at",
        completed_only: bool = False,
        limit: int | None = None,
    ) -> list[TaskResultHistoryDocument]:
        """An execution's task results in ascending ``order_by`` order.

        ``completed_only`` keeps only results with status ``completed``; ``limit`` caps
        the number of results read.
        """
        query: dict[str, Any] = {"project_id": project_id, "execution_id": execution_id}
        if completed_only:
            query["status"] = "completed"
        finder = TaskResultHistoryDocument.find(query).sort([(order_by, SortDirection.ASCENDING)])
        if limit is not None:
            finder = finder.limit(limit)
        return list(finder.run())

    def list_progress_by_executions(
        self, *, project_id: str, execution_ids: Sequence[str], include_figures: bool = True
    ) -> dict[str, list[TaskProgressRow]]:
        """The task results of several executions, read in one query as progress rows.

        Each execution id maps to its results in ascending ``start_at`` then ``task_id`` order, an execution
        without results to an empty list. No query is made for no execution. Without
        ``include_figures`` no row has its figure paths.
        """
        grouped: dict[str, list[TaskProgressRow]] = {
            execution_id: [] for execution_id in execution_ids
        }
        if not grouped:
            return grouped
        rows = (
            TaskResultHistoryDocument.find(
                {"project_id": project_id, "execution_id": {"$in": list(grouped)}}
            )
            .sort([("start_at", SortDirection.ASCENDING), ("task_id", SortDirection.ASCENDING)])
            .project(TaskProgressFigureRow if include_figures else TaskProgressRow)
            .run()
        )
        for row in rows:
            grouped.setdefault(row.execution_id, []).append(row)
        return grouped

    def list_graph_rows_by_execution(
        self, *, project_id: str, execution_id: str
    ) -> list[TaskGraphRow]:
        """An execution's task results in ascending ``start_at`` then ``task_id`` order, as graph rows."""
        return list(
            TaskResultHistoryDocument.find({"project_id": project_id, "execution_id": execution_id})
            .sort([("start_at", SortDirection.ASCENDING), ("task_id", SortDirection.ASCENDING)])
            .project(TaskGraphRow)
            .run()
        )

    def find_with_projection(
        self,
        query: dict[str, Any],
        projection_model: type[ProjectionT],
        sort: list[tuple[str, SortDirection]] | None = None,
    ) -> list[ProjectionT]:
        """Find task results with a projection.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB query dict
        projection_model : type[ProjectionT]
            The projection model class to use
        sort : list[tuple[str, SortDirection]] | None
            Optional sort specification

        Returns
        -------
        list[ProjectionT]
            List of documents projected into ``projection_model``

        """
        finder = TaskResultHistoryDocument.find(query)
        if sort is not None and len(sort) > 0:
            finder = finder.sort(sort)
        return list(finder.project(projection_model).run())

    def finalize_running_tasks(
        self,
        *,
        project_id: str,
        execution_id: str,
        message: str = "Task was still running when execution completed",
    ) -> int:
        """Finalize any tasks still in RUNNING status for the given execution.

        When an execution completes or fails, there may be tasks that remain
        in RUNNING status due to recording failures, timeouts, or process
        crashes during Dask parallel execution. This method marks those
        stale tasks as FAILED to maintain data consistency.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str
            The execution identifier
        message : str
            The failure message to set on stale tasks

        Returns
        -------
        int
            Number of tasks that were finalized

        """
        end_time = now()

        # Use bulk update for better performance instead of individual saves
        # This updates all matching documents in a single database operation
        result = (
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                    "status": "running",
                }
            )
            .update_many(
                {
                    "$set": {
                        "status": "failed",
                        "message": message,
                        "end_at": end_time,
                    }
                }
            )
            .run()
        )

        # Return the number of documents modified
        return result.modified_count

    def finalize_tasks_on_cancel(
        self,
        *,
        project_id: str,
        execution_id: str,
        message: str = "Execution was cancelled",
    ) -> int:
        """Mark non-terminal tasks as cancelled for the given execution.

        When an execution is cancelled, tasks in running/scheduled/pending
        status should be marked as cancelled to distinguish from real failures.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str
            The execution identifier
        message : str
            The cancellation message to set on affected tasks

        Returns
        -------
        int
            Number of tasks that were updated

        """
        end_time = now()

        result = (
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                    "status": {"$in": ["running", "scheduled", "pending"]},
                }
            )
            .update_many(
                {
                    "$set": {
                        "status": "cancelled",
                        "message": message,
                        "end_at": end_time,
                    }
                }
            )
            .run()
        )

        return result.modified_count

    def aggregate_latest_metrics(
        self,
        *,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        metric_keys: set[str],
        cutoff_time: datetime | None = None,
        end_time: datetime | None = None,
        target_units: "Mapping[str, Unit | None] | None" = None,
        expected_units: "Mapping[str, str] | None" = None,
    ) -> MetricAggregates:
        """Aggregate latest metric values for each entity using MongoDB aggregation.

        Uses a single aggregation pipeline to efficiently get the most recent
        value for each (qid, metric) combination. This is much more efficient
        than fetching all documents and filtering in Python.

        Parameters
        ----------
        chip_id : str
            The chip identifier
        project_id : str
            The project identifier for filtering (allows all project members to see metrics)
        entity_type : Literal["qubit", "coupling"]
            Type of entity to query
        metric_keys : set[str]
            Set of metric keys to extract
        cutoff_time : datetime | None
            Optional datetime for filtering tasks (only include tasks after this time)
        end_time : datetime | None
            Optional inclusive upper bound on ``start_at``
        target_units : Mapping[str, Unit | None] | None
            Optional unit per metric; values and errors are converted from the unit each
            record stored to this unit
        expected_units : Mapping[str, str] | None
            Declared unit per metric; without a target unit, values recorded in an
            incompatible unit are skipped

        Returns
        -------
        MetricAggregates
            Nested dict: metric_name -> entity_id -> {value, task_id, execution_id}

        """
        if not metric_keys:
            return {}

        match_stage = _metric_match_stage(
            chip_id=chip_id,
            project_id=project_id,
            entity_type=entity_type,
            metric_keys=metric_keys,
            cutoff_time=cutoff_time,
            end_time=end_time,
        )

        # Aggregation pipeline:
        # 1. Match relevant documents
        # 2. Sort by start_at DESC (most recent first)
        # 3. Convert output_parameters to array
        # 4. Unwind to get one doc per metric
        # 5. Filter to only requested metrics
        # 6. Group by (qid, metric) and take first (latest) value
        pipeline: list[dict[str, Any]] = [
            {"$match": match_stage},
            {"$sort": {"start_at": -1}},
            {
                "$project": {
                    "qid": 1,
                    "execution_id": 1,
                    "task_id": 1,
                    "metrics": {"$objectToArray": "$output_parameters"},
                }
            },
            {"$unwind": "$metrics"},
            {"$match": {"metrics.k": {"$in": list(metric_keys)}}},
            {
                "$group": {
                    "_id": {"qid": "$qid", "metric": "$metrics.k"},
                    "value": {"$first": "$metrics.v.value"},
                    "error": {"$first": "$metrics.v.error"},
                    "unit": {"$first": "$metrics.v.unit"},
                    "task_id": {"$first": {"$ifNull": ["$metrics.v.task_id", "$task_id"]}},
                    "execution_id": {"$first": "$execution_id"},
                }
            },
        ]

        results = list(TaskResultHistoryDocument.aggregate(pipeline).run())

        # Transform results to nested dict structure
        metrics_data: MetricAggregates = {key: {} for key in metric_keys}

        for doc in results:
            metric_name = doc["_id"]["metric"]
            qid = doc["_id"]["qid"]
            unit = doc.get("unit")
            value = _to_target(
                _number(doc.get("value")), unit, metric_name, target_units, expected_units
            )

            if value is not None:
                metrics_data[metric_name][qid] = MetricAggregateResult(
                    value=value,
                    task_id=doc.get("task_id"),
                    execution_id=doc.get("execution_id", ""),
                    stddev=_to_target(
                        _number(doc.get("error")), unit, metric_name, target_units, expected_units
                    ),
                )

        return metrics_data

    def aggregate_best_metrics(
        self,
        *,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        metric_modes: dict[str, Literal["maximize", "minimize"]],
        cutoff_time: datetime | None = None,
        end_time: datetime | None = None,
        target_units: "Mapping[str, Unit | None] | None" = None,
        expected_units: "Mapping[str, str] | None" = None,
    ) -> MetricAggregates:
        """Aggregate best metric values for each entity using MongoDB aggregation.

        Uses aggregation to get the optimal (max or min based on mode) value
        for each (qid, metric) combination. Records stored in different units are
        ranked separately in MongoDB, then the per-unit winners are converted to the
        target unit and compared in Python.

        Parameters
        ----------
        chip_id : str
            The chip identifier
        project_id : str
            The project identifier for filtering (allows all project members to see metrics)
        entity_type : Literal["qubit", "coupling"]
            Type of entity to query
        metric_modes : dict[str, Literal["maximize", "minimize"]]
            Dict mapping metric_key -> evaluation mode
        cutoff_time : datetime | None
            Optional datetime for filtering tasks
        end_time : datetime | None
            Optional inclusive upper bound on ``start_at``
        target_units : Mapping[str, Unit | None] | None
            Optional unit per metric to convert and compare values in
        expected_units : Mapping[str, str] | None
            Declared unit per metric; without a target unit, values recorded in an
            incompatible unit are skipped

        Returns
        -------
        MetricAggregates
            Nested dict: metric_name -> entity_id -> {value, task_id, execution_id}

        """
        if not metric_modes:
            return {}

        metric_keys = set(metric_modes.keys())

        match_stage = _metric_match_stage(
            chip_id=chip_id,
            project_id=project_id,
            entity_type=entity_type,
            metric_keys=metric_keys,
            cutoff_time=cutoff_time,
            end_time=end_time,
        )

        # For best metrics, we need to run separate aggregations for
        # maximize and minimize modes, as MongoDB doesn't support
        # conditional $max/$min in $group easily
        maximize_metrics = {k for k, v in metric_modes.items() if v == "maximize"}
        minimize_metrics = {k for k, v in metric_modes.items() if v == "minimize"}

        metrics_data: MetricAggregates = {key: {} for key in metric_keys}

        # Run aggregation for maximize metrics
        if maximize_metrics:
            self._aggregate_best_by_mode(
                match_stage, maximize_metrics, "max", metrics_data, target_units, expected_units
            )

        # Run aggregation for minimize metrics
        if minimize_metrics:
            self._aggregate_best_by_mode(
                match_stage, minimize_metrics, "min", metrics_data, target_units, expected_units
            )

        return metrics_data

    def aggregate_average_metrics(
        self,
        *,
        chip_id: str,
        project_id: str,
        entity_type: Literal["qubit", "coupling"],
        metric_keys: set[str],
        cutoff_time: datetime | None = None,
        end_time: datetime | None = None,
        target_units: "Mapping[str, Unit | None] | None" = None,
        expected_units: "Mapping[str, str] | None" = None,
    ) -> MetricAggregates:
        """Aggregate average metric values for each entity using MongoDB aggregation.

        Uses a single aggregation pipeline to efficiently compute the mean
        value for each (qid, metric, stored unit) combination. Null values are
        excluded before averaging. The per-unit statistics are converted to the
        target unit and pooled exactly in Python.

        Parameters
        ----------
        chip_id : str
            The chip identifier
        project_id : str
            The project identifier for filtering
        entity_type : Literal["qubit", "coupling"]
            Type of entity to query
        metric_keys : set[str]
            Set of metric keys to extract
        cutoff_time : datetime | None
            Optional datetime for filtering tasks (only include tasks after this time)
        end_time : datetime | None
            Optional inclusive upper bound on ``start_at``
        target_units : Mapping[str, Unit | None] | None
            Optional unit per metric to convert values to before pooling
        expected_units : Mapping[str, str] | None
            Declared unit per metric; without a target unit, values recorded in an
            incompatible unit are skipped

        Returns
        -------
        MetricAggregates
            Nested dict: metric_name -> entity_id -> {value, task_id, execution_id}
            task_id and execution_id are None since the average is not tied to a single task.

        """
        if not metric_keys:
            return {}

        match_stage = _metric_match_stage(
            chip_id=chip_id,
            project_id=project_id,
            entity_type=entity_type,
            metric_keys=metric_keys,
            cutoff_time=cutoff_time,
            end_time=end_time,
        )

        pipeline: list[dict[str, Any]] = [
            {"$match": match_stage},
            {
                "$project": {
                    "qid": 1,
                    "metrics": {"$objectToArray": "$output_parameters"},
                }
            },
            {"$unwind": "$metrics"},
            {"$match": {"metrics.k": {"$in": list(metric_keys)}}},
            FINITE_METRIC_VALUE_STAGE,
            {
                "$group": {
                    "_id": {"qid": "$qid", "metric": "$metrics.k", "unit": "$metrics.v.unit"},
                    "count": {"$sum": 1},
                    "value": {"$avg": "$metrics.v.value"},
                    "stddev": {"$stdDevSamp": "$metrics.v.value"},
                }
            },
        ]

        results = list(TaskResultHistoryDocument.aggregate(pipeline).run())

        buckets: dict[tuple[str, str], list[tuple[int, float, float | None]]] = {}
        for doc in results:
            metric_name = doc["_id"]["metric"]
            qid = doc["_id"]["qid"]
            unit = doc["_id"].get("unit")
            mean = _to_target(
                _number(doc.get("value")), unit, metric_name, target_units, expected_units
            )
            count = doc.get("count")
            if mean is None or not isinstance(count, int) or count <= 0:
                continue
            stddev = _to_target(
                _number(doc.get("stddev")), unit, metric_name, target_units, expected_units
            )
            buckets.setdefault((metric_name, qid), []).append((count, mean, stddev))

        metrics_data: MetricAggregates = {key: {} for key in metric_keys}
        for (metric_name, qid), unit_buckets in buckets.items():
            value, stddev = merge_unit_average_buckets(unit_buckets)
            metrics_data[metric_name][qid] = MetricAggregateResult(
                value=value, task_id=None, execution_id="", stddev=stddev
            )

        return metrics_data

    def _aggregate_best_by_mode(
        self,
        match_stage: dict[str, Any],
        metric_keys: set[str],
        mode: Literal["max", "min"],
        metrics_data: MetricAggregates,
        target_units: "Mapping[str, Unit | None] | None" = None,
        expected_units: "Mapping[str, str] | None" = None,
    ) -> None:
        """Run aggregation for metrics with same optimization mode.

        Parameters
        ----------
        match_stage : dict[str, Any]
            Base match stage for the aggregation
        metric_keys : set[str]
            Set of metric keys to process
        mode : Literal["max", "min"]
            Optimization mode
        metrics_data : dict
            Output dict to populate (mutated in place)
        target_units : Mapping[str, Unit | None] | None
            Optional unit per metric to convert and compare values in
        expected_units : Mapping[str, str] | None
            Declared unit per metric; without a target unit, values recorded in an
            incompatible unit are skipped

        """
        # Pipeline to get best value per (qid, metric):
        # 1. Match and project
        # 2. Unwind metrics
        # 3. Filter to target metrics
        # 4. Sort by value (DESC for max, ASC for min)
        # 5. Group per stored unit and take first (the best within that unit)
        sort_direction = -1 if mode == "max" else 1

        pipeline: list[dict[str, Any]] = [
            {"$match": match_stage},
            {
                "$project": {
                    "qid": 1,
                    "execution_id": 1,
                    "task_id": 1,
                    "metrics": {"$objectToArray": "$output_parameters"},
                }
            },
            {"$unwind": "$metrics"},
            {"$match": {"metrics.k": {"$in": list(metric_keys)}}},
            FINITE_METRIC_VALUE_STAGE,
            {"$sort": {"metrics.v.value": sort_direction}},
            {
                "$group": {
                    "_id": {"qid": "$qid", "metric": "$metrics.k", "unit": "$metrics.v.unit"},
                    "value": {"$first": "$metrics.v.value"},
                    "task_id": {"$first": {"$ifNull": ["$metrics.v.task_id", "$task_id"]}},
                    "execution_id": {"$first": "$execution_id"},
                }
            },
        ]

        results = list(TaskResultHistoryDocument.aggregate(pipeline).run())

        for doc in results:
            metric_name = doc["_id"]["metric"]
            qid = doc["_id"]["qid"]
            unit = doc["_id"].get("unit")
            value = _to_target(
                _number(doc.get("value")), unit, metric_name, target_units, expected_units
            )
            if value is None:
                continue
            current = metrics_data[metric_name].get(qid)
            if current is not None and not (
                value > current["value"] if mode == "max" else value < current["value"]
            ):
                continue
            metrics_data[metric_name][qid] = MetricAggregateResult(
                value=value,
                task_id=doc.get("task_id"),
                execution_id=doc.get("execution_id", ""),
            )
