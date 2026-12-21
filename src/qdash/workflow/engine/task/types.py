"""Type definitions for the task execution layer.

This module defines the protocols, models, and exceptions used across
the task execution components (executor, backend_saver, mux_distributor,
result_pipeline).

Centralising these definitions avoids circular imports between modules
that need to reference TaskProtocol or TaskExecutionResult.
"""

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import (
    BatchStrategy,
    InputParameterModel,
    OutputParameterModel,
    PostProcessResult,
    PreProcessResult,
    RunParameterModel,
    RunResult,
)


@runtime_checkable
class TaskProtocol(Protocol):
    """Protocol for task objects."""

    name: str
    r2_threshold: float
    backend: str
    input_parameters: dict[str, Any]
    input_parameters_from_snapshot: bool
    input_overrides: dict[str, Any]
    run_overrides: dict[str, Any]
    run_parameters: dict[str, Any]

    @property
    def persist_calibration_note(self) -> bool:
        """Whether qubex calibration-note values are published after the task."""
        ...

    def get_name(self) -> str:
        """Get task name."""
        ...

    def get_task_type(self) -> str:
        """Get task type."""
        ...

    def is_qubit_task(self) -> bool:
        """Check if qubit task."""
        ...

    def is_coupling_task(self) -> bool:
        """Check if coupling task."""
        ...

    def preprocess(self, backend: Any, qid: str) -> PreProcessResult | None:
        """Run preprocessing."""
        ...

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        """Reject re-execution snapshot run parameters the task cannot replay."""
        ...

    def prepare_run(self, backend: Any, qid: str) -> None:
        """Apply resolved inputs immediately before task execution."""
        ...

    def resolve_run_parameters(self, backend: Any, qid: str) -> None:
        """Resolve backend- or input-dependent run parameters before they are recorded.

        In single-qid ``TaskExecutor.execute()`` this runs after preprocess,
        explicit input overrides, and effective-input validation, and before
        ``prepare_run()`` and ``run()``. ``execute_batch()`` does not run
        preprocess, so inputs there come from a snapshot or the task defaults.
        """
        ...

    def run(self, backend: Any, qid: str) -> RunResult | None:
        """Run the task."""
        ...

    def batch_run(self, backend: Any, qids: list[str]) -> RunResult | None:
        """Run the task for a batch of qubits when it has no ``batch_strategy``."""
        ...

    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Extract serializable artifacts before postprocessing."""
        ...

    def extract_batch_raw_data(
        self, backend: Any, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        """Extract serializable artifacts grouped by qid from a batch result."""
        ...

    def postprocess(
        self, backend: Any, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Run postprocessing."""
        ...

    def attach_task_id(self, task_id: str) -> dict[str, OutputParameterModel]:
        """Attach task ID to output parameters."""
        ...


def batch_strategy_of(task: object) -> BatchStrategy | None:
    """The ``BatchStrategy`` that runs ``task``'s batches, or ``None`` for a legacy task.

    A task without a strategy runs its batches with ``batch_run`` and the optional
    legacy hooks below, as plugins built for contract 1.0 do.
    """
    strategy = getattr(task, "batch_strategy", None)
    return strategy if isinstance(strategy, BatchStrategy) else None


@runtime_checkable
class PostBatchRunParametersTask(Protocol):
    """A batch task that can report a qid's run parameters as ``batch_run`` measured them.

    The executor records each qid's run parameters before ``batch_run``. A task whose
    batch run changes a qid's measurement (for example a retry that widens one qubit's
    sweep) implements this optional hook so that qid's record names what ran.
    """

    def post_batch_run_parameters(self, qid: str) -> dict[str, RunParameterModel] | None:
        """``qid``'s own run parameters when ``batch_run`` changed them, else ``None``."""
        ...


@runtime_checkable
class BatchInputParametersTask(Protocol):
    """A batch task that resolves each qid's own calibration inputs before ``batch_run``.

    Batch execution runs no ``preprocess``, so without this optional hook a batch
    qid's record carries no inputs, and a re-execution could not replay them. The
    executor calls it after ``prepare_batch_inputs`` and records what it returns.
    """

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        """``qid``'s resolved inputs, or ``None`` when the task resolved none for it."""
        ...


@runtime_checkable
class BackendProtocol(Protocol):
    """Protocol for backend objects."""

    name: str


class TaskExecutionError(Exception):
    """Exception raised when task execution fails."""


class TaskPersistenceError(RuntimeError):
    """Saving a batch task's state or history failed after its measurement completed.

    The hardware already ran, so retrying the batch would measure again.
    ``abort_batch_retry`` tells the call runner to stop instead of retrying the
    batch MUX by MUX.
    """

    abort_batch_retry = True


class PostprocessValidationError(ValueError):
    """A task's postprocess rejected the result for one qid (``validation_error``).

    It is a ``ValueError`` so existing handlers treat it as a validation failure;
    the executor distinguishes it to still fan out a MUX-level result.
    """


MAX_STACK_TRACE_LENGTH = 10000
_TRUNCATED_STACK_TRACE_LENGTH = 9950


def truncate_stack_trace(stack_trace: str) -> str:
    """Cap a stack trace at the length stored on a task record."""
    if len(stack_trace) > MAX_STACK_TRACE_LENGTH:
        return stack_trace[:_TRUNCATED_STACK_TRACE_LENGTH] + "\n... (truncated)"
    return stack_trace


class TaskExecutionResult(BaseModel):
    """Result of task execution.

    This class encapsulates the complete result of a task execution,
    including output parameters, calibration data changes, and metadata.
    """

    task_name: str
    task_type: str
    qid: str
    success: bool = False
    message: str = ""
    stack_trace: str = ""
    output_parameters: dict[str, Any] = Field(default_factory=dict)
    r2: dict[str, float | None] | None = None
    calib_data_delta: CalibDataModel = Field(
        default_factory=lambda: CalibDataModel(qubit={}, coupling={})
    )

    model_config = {"arbitrary_types_allowed": True}
