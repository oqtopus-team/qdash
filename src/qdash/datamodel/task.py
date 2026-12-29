"""Task result and persistence models.

Task parameter declarations and runtime models are defined in ``qdash.plugin_sdk``.
"""

import uuid
from collections.abc import Sequence
from copy import deepcopy
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Final, Literal

import numpy as np
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    WithJsonSchema,
    field_serializer,
)

from qdash.common.utils.datetime import format_iso
from qdash.datamodel.field_types import ElapsedTime, TimezoneAwareDatetime
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.plugin_sdk import ParameterModel, TaskWarning

__all__ = [
    "CANCELLED",
    "COMPLETED",
    "FAILED",
    "PENDING",
    "RECOVERABLE_NATIVE_EXPORT_STATUSES",
    "RUNNING",
    "SCHDULED",
    "SKIPPED",
    "BaseTaskResultModel",
    "CalibDataModel",
    "CouplingTaskModel",
    "DatabaseUpdate",
    "DatabaseUpdateModel",
    "GlobalTaskModel",
    "MuxTaskModel",
    "NativeExportParameterOutcome",
    "NativeExportRecord",
    "NativeExportStatus",
    "QubitTaskModel",
    "SystemTaskModel",
    "TaskModel",
    "TaskResultInputParameter",
    "TaskResultInputParameterModel",
    "TaskResultModel",
    "TaskResultOutputParameter",
    "TaskResultOutputParameterModel",
    "TaskResultParameterModel",
    "TaskStatusModel",
    "validate_task_result_input_parameters",
    "validate_task_result_output_parameters",
]

SCHDULED = "scheduled"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
PENDING = "pending"
SKIPPED = "skipped"
CANCELLED = "cancelled"


class TaskResultParameterModel(BaseModel):
    """Flexible parameter persisted in task-result history."""

    parameter_name: str = ""
    qid_role: str = ""
    source: Literal["database"] | None = None
    required: bool = False
    value: Any = None
    value_type: str = ""
    error: float | None = None
    unit: str = ""
    description: str = ""
    calibrated_at: datetime | None = None
    execution_id: str = ""
    task_id: str = ""

    model_config = ConfigDict(extra="allow")


class TaskResultInputParameterModel(TaskResultParameterModel):
    """Input parameter persisted in task-result history."""

    ui_group: str = ""
    ui_group_collapsed: bool = False


class DatabaseUpdateModel(BaseModel):
    """One calibration database update produced from a task output."""

    parameter_name: str
    previous_value: Any = None
    updated_value: Any = None
    updated: bool = False


def _validate_database_update(value: Any) -> dict[str, Any]:
    """Validate one database update while storing it as a plain dictionary."""
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return DatabaseUpdateModel.model_validate(value).model_dump(exclude_unset=True)


DatabaseUpdate = Annotated[
    Any,
    BeforeValidator(_validate_database_update),
    WithJsonSchema(DatabaseUpdateModel.model_json_schema()),
]


class TaskResultOutputParameterModel(TaskResultParameterModel):
    """Output parameter persisted in task-result history with DB comparison metadata."""

    previous_database_value: Any = None
    database_updated: bool = False
    database_updates: list[DatabaseUpdate] = Field(default_factory=list)


def _validate_task_result_input_parameter(value: Any) -> Any:
    """Validate a history input parameter while retaining dictionary compatibility."""
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if not isinstance(value, dict):
        return value
    return TaskResultInputParameterModel.model_validate(value).model_dump(exclude_unset=True)


def _validate_task_result_output_parameter(value: Any) -> Any:
    """Validate a history parameter while retaining dictionary compatibility."""
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if not isinstance(value, dict):
        return value
    return TaskResultOutputParameterModel.model_validate(value).model_dump(exclude_unset=True)


TaskResultOutputParameter = Annotated[
    Any,
    BeforeValidator(_validate_task_result_output_parameter),
    WithJsonSchema(
        {
            "anyOf": [
                TaskResultOutputParameterModel.model_json_schema(),
                {"type": "string"},
                {"type": "number"},
                {"type": "boolean"},
                {"type": "array", "items": {}},
                {"type": "null"},
            ]
        }
    ),
]

TaskResultInputParameter = Annotated[
    Any,
    BeforeValidator(_validate_task_result_input_parameter),
    WithJsonSchema(
        {
            "anyOf": [
                TaskResultInputParameterModel.model_json_schema(),
                {"type": "string"},
                {"type": "number"},
                {"type": "boolean"},
                {"type": "array", "items": {}},
                {"type": "null"},
            ]
        }
    ),
]

_TASK_RESULT_INPUT_PARAMETERS_ADAPTER = TypeAdapter(dict[str, TaskResultInputParameter])
_TASK_RESULT_OUTPUT_PARAMETERS_ADAPTER = TypeAdapter(dict[str, TaskResultOutputParameter])


def validate_task_result_input_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a complete task-result input parameter mapping."""
    return _TASK_RESULT_INPUT_PARAMETERS_ADAPTER.validate_python(parameters)


def validate_task_result_output_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a complete task-result output parameter mapping."""
    return _TASK_RESULT_OUTPUT_PARAMETERS_ADAPTER.validate_python(parameters)


class TaskStatusModel(StrEnum):
    """Task status enum.

    Attributes
    ----------
        SCHEDULED (str): The task is scheduled.
        RUNNING (str): The task is running.
        COMPLETED (str): The task is completed.
        FAILED (str): The task is failed.
        PENDING (str): The task is pending
        SKIPPED (str): The task is skipped

    """

    SCHEDULED = SCHDULED
    RUNNING = RUNNING
    COMPLETED = COMPLETED
    FAILED = FAILED
    PENDING = PENDING
    SKIPPED = SKIPPED
    CANCELLED = CANCELLED


class NativeExportStatus(StrEnum):
    """How far published calibration values got into a backend's native parameters.

    It describes the export only; ``database_updated`` on each output says whether the value
    reached the calibration database.
    """

    NOT_APPLICABLE = "not_applicable"
    """Nothing to export: no database update, no exporter, or no native mapping or value."""
    PENDING = "pending"
    """The database holds the values and the export has not reported back. A record that stays
    pending was interrupted."""
    COMPLETED = "completed"
    """The exporter wrote every value; ``verified`` says whether they were read back."""
    PARTIAL = "partial"
    """Some values are exported, others are unmapped, superseded, unverified, or failed."""
    FAILED = "failed"
    """Creating the exporter, mapping, writing, or verifying failed. Values that landed anyway
    are listed as completed in ``parameter_outcomes``."""
    SUPERSEDED = "superseded"
    """The database holds newer values, so these were not exported again."""
    UNKNOWN = "unknown"
    """The export may have run, and the exporter cannot verify it."""


RECOVERABLE_NATIVE_EXPORT_STATUSES: Final = (
    NativeExportStatus.PENDING,
    NativeExportStatus.FAILED,
    NativeExportStatus.PARTIAL,
    NativeExportStatus.UNKNOWN,
)
"""Statuses whose native parameters may differ from the calibration database."""


class NativeExportParameterOutcome(BaseModel):
    """The native export outcome of one published parameter."""

    parameter_name: str
    status: NativeExportStatus
    target_files: list[str] = Field(default_factory=list)
    changed_files: list[str] = Field(default_factory=list)
    verified: bool = False
    error: str | None = None
    exported_version: dict[str, Any] | None = Field(
        default=None,
        description="Stored version the backend was last known to be given, if any",
    )


class NativeExportRecord(BaseModel):
    """What is known about exporting one task result's published values to its backend.

    ``published_parameters`` is empty when the result wrote nothing to the calibration
    database. An empty ``changed_files`` proves neither success nor failure: an exporter may
    skip files that already hold the values, and one without verification may report nothing.
    """

    status: NativeExportStatus
    backend: str = ""
    chip_id: str = ""
    qid: str = ""
    target_type: Literal["qubit", "coupling"] | None = None
    published_parameters: list[str] = Field(default_factory=list)
    parameter_versions: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Stored value, unit, execution_id, task_id, and calibrated_at of each published "
            "parameter, compared with the database before a retry"
        ),
    )
    changed_files: list[str] = Field(default_factory=list)
    verified_files: list[str] = Field(default_factory=list)
    unmapped_parameters: list[str] = Field(default_factory=list)
    parameter_outcomes: list[NativeExportParameterOutcome] = Field(default_factory=list)
    verified: bool = Field(
        default=False, description="Whether every exported value was read back from the backend"
    )
    attempts: int = 0
    error: str | None = None
    updated_at: TimezoneAwareDatetime = None
    revision: int = Field(
        default=0,
        description="Increases with every stored change, so a writer can detect a stale copy",
    )
    claim_expires_at: TimezoneAwareDatetime = Field(
        default=None,
        description=(
            "Until when the worker that stored this record may be exporting; None once it "
            "reported back"
        ),
    )
    claim_id: str | None = Field(
        default=None, description="Identifies the worker's claim; None once it reported back"
    )
    resync_requested: bool = Field(
        default=False,
        description=(
            "Whether another run of the task published parameters while a worker held the "
            "claim, so the export has to be reconciled again"
        ),
    )
    resync_parameters: list[str] = Field(
        default_factory=list,
        description=(
            "Published parameters whose current database value is still to be exported, "
            "whatever parameter_versions says. Only names are queued, so runs that publish "
            "out of order queue the same thing"
        ),
    )

    def is_claimed(self, at: datetime) -> bool:
        """Whether a worker may still be exporting at ``at``."""
        return self.claim_expires_at is not None and self.claim_expires_at > at

    def is_revision_of(self, expected: "NativeExportRecord") -> bool:
        """Whether this stored record is still the one ``expected`` was read from."""
        return (self.revision, self.status, self.attempts, self.claim_id) == (
            expected.revision,
            expected.status,
            expected.attempts,
            expected.claim_id,
        )

    def with_publication(self, parameters: Sequence[str]) -> "NativeExportRecord":
        """This claimed record with a publication its worker does not know about yet."""
        return self.model_copy(
            update={
                "resync_requested": True,
                "revision": self.revision + 1,
                "published_parameters": sorted({*self.published_parameters, *parameters}),
                "resync_parameters": sorted({*self.resync_parameters, *parameters}),
            }
        )


class CalibDataModel(BaseModel):
    """Calibration data model.

    Attributes
    ----------
        qubit (dict[str, dict[str, Data]]): The calibration data for qubits.
        coupling (dict[str, dict[str, Data]]): The calibration data for couplings.

    """

    qubit: dict[str, dict[str, ParameterModel]] = Field(default_factory=dict)
    coupling: dict[str, dict[str, ParameterModel]] = Field(default_factory=dict)

    def put_qubit_data(self, qid: str, parameter_name: str, data: ParameterModel) -> None:
        if qid not in self.qubit:
            self.qubit[qid] = {}
        self.qubit[qid][parameter_name] = data

    def put_coupling_data(self, qid: str, parameter_name: str, data: ParameterModel) -> None:
        if qid not in self.coupling:
            self.coupling[qid] = {}
        self.coupling[qid][parameter_name] = data

    def __getitem__(self, key: str) -> dict[str, dict[str, ParameterModel]]:
        """Get the item by key."""
        if key == "qubit":
            return self.qubit
        if key == "coupling":
            return self.coupling
        raise KeyError(f"Invalid key: {key}")


class BaseTaskResultModel(BaseModel):
    """Base class for task results.

    Attributes
    ----------
        id (str): The unique identifier of the task result.
        name (str): The name of the task.
        upstream_id (str): The unique identifier of the upstream task.
        status (TaskStatus): The status of the task. e.g. "scheduled", "running", "completed", "failed".
        message (str): The message of the task.
        input_parameters (dict): The input parameters of the task.
        output_parameters (dict): The output parameters of the task.
        note (str): The note of the task.
        figure_path (list[str]): The path of the figure.
        start_at (datetime): The time when the task started.
        end_at (datetime): The time when the task ended.
        elapsed_time (timedelta): The elapsed time of the task.
        task_type (str): The type of the task.
        system_info (SystemInfoModel): The system information.

    """

    project_id: str | None = Field(default=None, description="Owning project identifier")
    task_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    upstream_id: str = ""
    status: TaskStatusModel = TaskStatusModel.SCHEDULED
    message: str = ""
    stack_trace: str = ""
    input_parameters: dict[str, Any] = {}
    output_parameters: dict[str, Any] = {}
    output_parameter_names: list[str] = []
    run_parameters: dict[str, Any] = {}
    quality_metrics: dict[str, float] = {}
    warnings: list[TaskWarning] = Field(default_factory=list)
    note: dict[str, Any] = {}
    figure_path: list[str] = []
    json_figure_path: list[str] = []
    raw_data_path: list[str] = []
    start_at: datetime | None = None
    end_at: datetime | None = None
    elapsed_time: ElapsedTime = None
    task_type: str = "global"
    system_info: SystemInfoModel = SystemInfoModel()
    invocation: TaskInvocation | None = Field(
        default=None,
        description="Planned step and call this result executed; None outside a step.",
    )
    native_export: NativeExportRecord | None = Field(
        default=None,
        description="Export of the published values to the backend; None before publication.",
    )

    @field_serializer("start_at", "end_at")
    @classmethod
    def _serialize_datetime(cls, v: datetime | None) -> str | None:
        """Serialize datetime to ISO format for JSON compatibility."""
        return format_iso(v)

    def diagnose(self) -> None:
        """Diagnose the task result and raise an error if the task failed."""
        if self.status == TaskStatusModel.FAILED:
            raise RuntimeError(f"Task {self.name} failed with message: {self.message}")

    def put_input_parameter(self, input_parameters: dict[str, Any]) -> None:
        """Put a parameter to the task result."""
        copied_parameters = deepcopy(input_parameters)
        # Process the copied_parameters
        for key, item in copied_parameters.items():
            if isinstance(item, np.ndarray):
                copied_parameters[key] = str(item.tolist())
            elif isinstance(item, range):
                copied_parameters[key] = str(list(item))
            else:
                copied_parameters[key] = item
        self.input_parameters = copied_parameters

    def put_run_parameter(self, run_parameters: dict[str, Any]) -> None:
        """Put run parameters to the task result."""
        self.run_parameters = deepcopy(run_parameters)

    def put_output_parameter(self, output_parameters: dict[str, Any]) -> None:
        import numpy as np

        """
        put a parameter to the task result.
        """
        copied_parameters = deepcopy(output_parameters)
        # Process the copied_parameters
        for key, item in copied_parameters.items():
            if isinstance(item, np.ndarray):
                copied_parameters[key] = str(item.tolist())
            elif isinstance(item, range):
                copied_parameters[key] = str(list(item))
            else:
                copied_parameters[key] = item
            self.output_parameter_names.append(key)
        self.output_parameters = copied_parameters

    def put_note(self, note: dict[str, Any]) -> None:
        """Put a note to the task result.

        Args:
        ----
            note (str): The note to put.

        """
        self.note = note

    def calculate_elapsed_time(self, start_at: datetime, end_at: datetime) -> timedelta:
        """Calculate the elapsed time.

        Args:
        ----
            start_at (datetime): The start time.
            end_at (datetime): The end time.

        Returns:
        -------
            timedelta: The elapsed time.

        """
        return end_at - start_at


class SystemTaskModel(BaseTaskResultModel):
    """System task result class.

    Attributes
    ----------
        task_type (str): The type of the task. e.g. "system".

    """

    task_type: Literal["system"] = "system"


class GlobalTaskModel(BaseTaskResultModel):
    """Global task result class.

    Attributes
    ----------
        task_type (str): The type of the task. e.g. "global".

    """

    task_type: Literal["global"] = "global"


class QubitTaskModel(BaseTaskResultModel):
    """Qubit task result class.

    Attributes
    ----------
        task_type (str): The type of the task. e.g. "qubit".
        qid (str): The qubit id.

    """

    task_type: Literal["qubit"] = "qubit"
    qid: str


class CouplingTaskModel(BaseTaskResultModel):
    """Coupling task result class.

    Attributes
    ----------
        task_type (str): The type of the task. e.g. "coupling".
        qid (str): The qubit id.

    """

    task_type: Literal["coupling"] = "coupling"
    qid: str


class MuxTaskModel(BaseTaskResultModel):
    """MUX task result class.

    For tasks that operate on a MUX (multiplexer) unit,
    typically affecting multiple qubits simultaneously.

    Attributes
    ----------
        task_type (str): The type of the task. e.g. "mux".
        mux_id (int): The MUX identifier.

    """

    task_type: Literal["mux"] = "mux"
    mux_id: int


class TaskResultModel(BaseModel):
    """Task result class.

    Attributes
    ----------
        global_tasks (list[GlobalTask]): The global tasks.
        qubit_tasks (dict[str, list[QubitTask]]): The qubit tasks.
        coupling_tasks (dict[str, list[CouplingTask]]): The coupling tasks.
        mux_tasks (dict[int, list[MuxTask]]): The MUX tasks keyed by mux_id.

    """

    system_tasks: list[SystemTaskModel] = []
    global_tasks: list[GlobalTaskModel] = []
    qubit_tasks: dict[str, list[QubitTaskModel]] = {}
    coupling_tasks: dict[str, list[CouplingTaskModel]] = {}
    mux_tasks: dict[int, list[MuxTaskModel]] = {}


class TaskModel(BaseModel):
    """Task model.

    Attributes
    ----------
        name (str): The name of the task. e.g. "CheckT1" ,"CheckT2Echo" ".
        description (str): Detailed description of the task.
        task_type (str): The type of the task. e.g. "global", "qubit", "coupling".

    """

    project_id: str | None = Field(None, description="Owning project identifier")
    username: str = Field(..., description="The username of the user who created the task")
    name: str = Field(..., description="The name of the task")
    backend: str | None = Field(None, description="The backend of the task")
    description: str = Field(..., description="Detailed description of the task")
    task_type: str = Field(..., description="The type of the task")
    input_parameters: dict[str, Any] = Field(..., description="The input parameters of the task")
    output_parameters: dict[str, Any] = Field(..., description="The output parameters of the task")
