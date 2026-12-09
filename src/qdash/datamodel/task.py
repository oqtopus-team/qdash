"""Task result and persistence models.

Task parameter declarations and runtime models are defined in ``qdash.plugin_sdk`` so that
plugins and the server share one class each; they are re-exported here for server code.
"""

import uuid
from copy import deepcopy
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal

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
from qdash.datamodel.field_types import ElapsedTime
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.plugin_sdk.parameters import (
    SWEEP_OVERRIDE_VALUE_TYPES,
    SWEEP_VALUE_TYPES,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterModel,
    ParameterSpec,
    RunParameterModel,
    RunParameterSpec,
    TaskDocumentation,
    TaskType,
    TaskTypes,
    TaskWarning,
    compatible_value_type,
    is_sweep_value_type,
)

__all__ = [
    "CANCELLED",
    "COMPLETED",
    "FAILED",
    "PENDING",
    "RUNNING",
    "SCHDULED",
    "SKIPPED",
    "SWEEP_OVERRIDE_VALUE_TYPES",
    "SWEEP_VALUE_TYPES",
    "BaseTaskResultModel",
    "CalibDataModel",
    "CouplingTaskModel",
    "DatabaseUpdate",
    "DatabaseUpdateModel",
    "GlobalTaskModel",
    "InputParameterModel",
    "InputParameterSpec",
    "MuxTaskModel",
    "OutputParameterModel",
    "OutputParameterSpec",
    "ParameterModel",
    "ParameterSpec",
    "QubitTaskModel",
    "RunParameterModel",
    "RunParameterSpec",
    "SystemTaskModel",
    "TaskDocumentation",
    "TaskModel",
    "TaskResultInputParameter",
    "TaskResultInputParameterModel",
    "TaskResultModel",
    "TaskResultOutputParameter",
    "TaskResultOutputParameterModel",
    "TaskResultParameterModel",
    "TaskStatusModel",
    "TaskType",
    "TaskTypes",
    "TaskWarning",
    "compatible_value_type",
    "is_sweep_value_type",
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
