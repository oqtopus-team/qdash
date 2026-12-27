from datetime import datetime, timedelta
from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.config.path_resolver import to_portable_calib_data_paths
from qdash.datamodel.execution import ExecutionModel
from qdash.datamodel.field_types import ElapsedSeconds, TimezoneAwareDatetime
from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import (
    BaseTaskResultModel,
    TaskResultInputParameter,
    TaskResultOutputParameter,
    validate_task_result_input_parameters,
    validate_task_result_output_parameters,
)
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.dbmodel.lookups import current_cooldown_id, user_id_for_username
from qdash.dbmodel.odm import Document
from qdash.plugin_sdk import TaskWarning


class TaskResultHistoryDocument(Document):
    """Document for storing execution history.

    Attributes
    ----------
        project_id (str): The owning project identifier.
        execution_id (str): The execution ID. e.g. "0".
        status (str): The status of the execution. e.g. "completed".
        tasks (dict): The tasks of the execution. e.g. {"task1": "completed"}.
        calib_data (dict): The calibration data. e.g. {"qubit": {"0":{"qubit_frequency": 5.0}}, "coupling": {"0-1": {"coupling_strength": 0.1}}}.

        note (str): The note. e.g. "This is a note".
        tags (list[str]): The tags. e.g. ["tag1", "tag2"].
        message (str): The message. e.g. "This is a message".
        start_at (datetime): The time when the execution started.
        end_at (datetime): The time when the execution ended.
        elapsed_time (timedelta): The elapsed time.
        system_info (SystemInfoModel): The system information.

    """

    project_id: str | None = Field(None, description="Owning project identifier")
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    task_id: Annotated[str, Field(description="The task ID")]
    name: Annotated[str, Field(description="The task name")]
    upstream_id: Annotated[str, Field(description="The upstream task ID")]
    status: Annotated[str, Field(description="The status of the execution")]
    message: Annotated[str, Field(description="The message")]
    stack_trace: str = Field("", description="The stack trace")
    input_parameters: Annotated[
        dict[str, TaskResultInputParameter],
        Field(description="Validated input parameter snapshots"),
    ]
    output_parameters: Annotated[
        dict[str, TaskResultOutputParameter],
        Field(description="Output parameters, including database update comparison metadata"),
    ]
    output_parameter_names: Annotated[list[str], Field(description="The output parameter names")]
    run_parameters: Annotated[
        dict[str, Any], Field(default_factory=dict, description="The run parameters")
    ]
    quality_metrics: Annotated[
        dict[str, float],
        Field(default_factory=dict, description="Normalized quantitative result-quality metrics"),
    ]
    warnings: Annotated[
        list[TaskWarning],
        Field(
            default_factory=list,
            description="Borderline quality warnings emitted by task postprocess",
        ),
    ]
    note: Annotated[dict[str, Any], Field(description="The note")]
    # NOTE: ``note`` above is the workflow's calibration metadata.
    # ``user_note`` is the dashboard-facing free-form note attached to this task result.
    user_note: Annotated[
        NoteModel,
        Field(
            default_factory=NoteModel,
            description="Free-form user note attached to this task result (dashboard)",
        ),
    ]
    figure_path: Annotated[list[str], Field(description="The path to the figure")]
    json_figure_path: list[str] = Field([], description="The path to the JSON figure")
    raw_data_path: list[str] = Field([], description="The path to the raw data")
    start_at: Annotated[
        TimezoneAwareDatetime, Field(description="The time when the execution started")
    ]
    end_at: Annotated[TimezoneAwareDatetime, Field(description="The time when the execution ended")]
    elapsed_time: Annotated[ElapsedSeconds, Field(description="The elapsed time in seconds")]
    task_type: Annotated[str, Field(description="The task type")]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]
    qid: str = Field("", description="The qubit ID")
    invocation: Annotated[
        TaskInvocation | None,
        Field(
            default=None,
            description="Planned step and call this result executed; absent on older results.",
        ),
    ]

    execution_id: Annotated[str, Field(description="The execution ID")]
    tags: Annotated[list[str], Field(description="The tags")]
    chip_id: Annotated[str, Field(description="The chip ID")]
    cooldown_id: Annotated[
        str,
        Field(
            default="",
            description=(
                "Cool-down cycle this task ran in (denormalized from chip.current_cooldown_id "
                "at write time). Empty if the chip wasn't assigned to a cool-down."
            ),
        ),
    ]

    source_task_id: str | None = Field(
        None,
        description="Task result ID that triggered this re-execution (cross-reference to parent)",
    )
    backend: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Backend the result was measured on; None for results recorded before it was stored"
            ),
        ),
    ]

    excluded: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "True if this measurement has been manually excluded from metrics aggregations "
                "(dashboard / metrics screens). Raw data is preserved."
            ),
        ),
    ]
    excluded_reason: Annotated[
        str,
        Field(
            default="", description="Free-form reason recorded when the measurement was excluded."
        ),
    ]
    excluded_by: Annotated[
        str | None,
        Field(
            default=None, description="Username of the user who toggled exclusion most recently."
        ),
    ]
    excluded_by_user_id: Annotated[
        str | None,
        Field(default=None, description="User ID of the user who toggled exclusion most recently."),
    ]
    excluded_at: Annotated[
        datetime | None,
        Field(default=None, description="Timestamp of the most recent exclusion toggle."),
    ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "task_result_history"
        indexes: ClassVar = [
            # Primary indexes
            IndexModel([("project_id", ASCENDING), ("task_id", ASCENDING)], unique=True),
            # Tasks of one execution in run order (fetch_execution_tasks).
            IndexModel(
                [("project_id", ASCENDING), ("execution_id", ASCENDING), ("start_at", ASCENDING)]
            ),
            # Project-wide task results, newest first.
            IndexModel([("project_id", ASCENDING), ("start_at", DESCENDING)]),
            # Stable task result pagination with and without a chip filter.
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("start_at", DESCENDING),
                    ("task_id", ASCENDING),
                ]
            ),
            IndexModel(
                [("project_id", ASCENDING), ("start_at", DESCENDING), ("task_id", ASCENDING)]
            ),
            # Index for latest task result queries (task_result.py: get_latest_*_task_results)
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("name", ASCENDING),
                    ("qid", ASCENDING),
                    ("end_at", DESCENDING),
                ]
            ),
            # Index for metrics history queries (metrics.py: get_*_metric_history)
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("task_type", ASCENDING),
                    ("qid", ASCENDING),
                    ("start_at", DESCENDING),
                ]
            ),
            # Index for timeseries queries (task_result.py: get_timeseries_task_results)
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("tags", ASCENDING),
                    ("start_at", ASCENDING),
                ]
            ),
            # Metrics aggregation (repository _metric_match_stage)
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("task_type", ASCENDING),
                    ("status", ASCENDING),
                    ("start_at", DESCENDING),
                ]
            ),
            # Index for re-execution cross-reference queries
            IndexModel(
                [("project_id", ASCENDING), ("source_task_id", ASCENDING)],
                sparse=True,
            ),
            # Partial sparse index for the dashboard notes summary so we don't
            # scan all task results to find the few that have user notes.
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("user_note.updated_at", DESCENDING),
                ],
                name="project_chip_user_note_idx",
                # Mongo partial filters don't allow $ne, so use $type to match
                # docs whose user_note.updated_at is an actual date (i.e. set).
                partialFilterExpression={"user_note.updated_at": {"$type": "date"}},
            ),
            # Cool-down filter: list task results that ran in a specific
            # cool-down. Sparse so empty (legacy) rows are not indexed.
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("cooldown_id", ASCENDING),
                    ("start_at", DESCENDING),
                ],
                name="project_cooldown_start_idx",
                partialFilterExpression={"cooldown_id": {"$gt": ""}},
            ),
        ]

    @classmethod
    def from_datamodel(
        cls, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> "TaskResultHistoryDocument":
        return cls(
            project_id=execution_model.project_id,
            user_id=user_id_for_username(execution_model.username),
            username=execution_model.username,
            task_id=task.task_id,
            name=task.name,
            upstream_id=task.upstream_id,
            status=task.status,
            message=task.message,
            stack_trace=task.stack_trace,
            input_parameters=validate_task_result_input_parameters(task.input_parameters),
            output_parameters=validate_task_result_output_parameters(task.output_parameters),
            output_parameter_names=task.output_parameter_names,
            run_parameters=task.run_parameters,
            quality_metrics=task.quality_metrics,
            warnings=list(task.warnings),
            note=task.note,
            figure_path=to_portable_calib_data_paths(task.figure_path),
            json_figure_path=to_portable_calib_data_paths(task.json_figure_path),
            raw_data_path=to_portable_calib_data_paths(task.raw_data_path),
            start_at=task.start_at,
            end_at=task.end_at,
            elapsed_time=task.elapsed_time,
            task_type=task.task_type,
            system_info=task.system_info.model_dump(),
            qid=getattr(task, "qid", ""),
            invocation=task.invocation,
            execution_id=execution_model.execution_id,
            tags=execution_model.tags,
            chip_id=execution_model.chip_id,
            cooldown_id=current_cooldown_id(
                project_id=execution_model.project_id,
                chip_id=execution_model.chip_id,
            ),
            backend=execution_model.backend,
        )

    @classmethod
    def upsert_document(
        cls, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> "TaskResultHistoryDocument":
        doc = cls.find_one(
            {"project_id": execution_model.project_id, "task_id": task.task_id}
        ).run()
        if doc is None:
            doc = cls.from_datamodel(task=task, execution_model=execution_model)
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
        doc.save()
        return doc
