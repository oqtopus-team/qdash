"""Type definitions for the task execution layer.

This module defines the protocols, models, and exceptions used across
the task execution components (the runner, ``inputs``, ``results``, and ``state``).

Centralising these definitions avoids circular imports between modules
that need to reference TaskProtocol or TaskExecutionResult.
"""

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import (
    BatchRunner,
    InputParameterSpec,
    OutputParameterSpec,
    ParamsApplyRecord,
    PostProcessResult,
    RunResult,
)
from qdash.repository.calibration_state import CalibrationWriteResult


@runtime_checkable
class TaskProtocol(Protocol):
    """Protocol for task objects.

    ``BaseTask`` satisfies it. The engine only reads the class-level declarations, so
    they are read-only members here: a task may narrow them (``ClassVar[dict[...]]``) or
    set ``is_mux_level`` per instance.
    """

    name: str
    r2_threshold: float
    backend: str
    input_parameters: dict[str, Any]
    input_parameters_from_snapshot: bool
    input_overrides: dict[str, Any]
    run_overrides: dict[str, Any]
    run_parameters: dict[str, Any]

    @property
    def input_spec(self) -> Mapping[str, InputParameterSpec]:
        """Declared calibration inputs, a ``ClassVar`` on ``BaseTask``."""
        ...

    @property
    def output_spec(self) -> Mapping[str, OutputParameterSpec]:
        """Declared outputs and their publish targets, a ``ClassVar`` on ``BaseTask``."""
        ...

    @property
    def is_mux_level(self) -> bool:
        """Whether one qid's result is fanned out to the members of its MUX."""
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

    def resolve_inputs(self, backend: Any, qid: str) -> None:
        """Resolve the declared calibration inputs into ``input_parameters``."""
        ...

    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        """Reject re-execution snapshot run parameters the task cannot replay."""
        ...

    def prepare_run(self, backend: Any, qid: str) -> None:
        """Apply resolved inputs immediately before task execution."""
        ...

    def resolve_run_parameters(self, backend: Any, qid: str) -> None:
        """Resolve backend- or input-dependent run parameters before they are recorded.

        In single-qid ``TaskRunner.execute()`` this runs after ``resolve_inputs()``,
        explicit input overrides, and effective-input validation, and before
        ``prepare_run()`` and ``run()``. ``execute_batch()`` calls the batch runner's
        ``resolve_inputs`` instead, so inputs there come from the runner, a snapshot,
        or the task defaults.
        """
        ...

    def run(self, backend: Any, qid: str) -> RunResult | None:
        """Run the task."""
        ...

    @property
    def batch_runner(self) -> BatchRunner | None:
        """How the task measures a batch, or ``None`` when it cannot run one."""
        ...

    def extract_raw_data(self, backend: Any, qid: str, run_result: RunResult) -> list[Any]:
        """Extract ``qid``'s serializable artifacts before postprocessing."""
        ...

    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
        """Run postprocessing."""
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
    batch MUX by MUX. ``results`` holds each target's result of the batch when it
    failed: the targets that completed before the failure kept theirs, published
    included.
    """

    abort_batch_retry = True

    def __init__(self, *args: object) -> None:
        super().__init__(*args)
        self.results: dict[str, TaskExecutionResult] = {}


class PostprocessValidationError(ValueError):
    """A task's postprocess rejected the result for one qid (``validation_error``).

    It is a ``ValueError`` so existing handlers treat it as a validation failure;
    the task runner distinguishes it to still fan out a MUX-level result.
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

    ``task_id`` is the task result's ID, once its outcome is recorded.
    ``calibration_write`` is what the calibration database write of its outputs did (the
    values stored and their revisions), ``None`` when nothing was written.
    ``native_export_undo`` is what undoes the backend parameter files its export changed,
    ``None`` when it changed none or the backend cannot undo it. ``published``
    is whether the result was accepted and its outputs written to the database:
    ``False`` for a run that only stages its outputs (``update_parameters=False``), a
    rejected or failed one, or one the backend stores nothing for.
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
    task_id: str = ""
    calibration_write: CalibrationWriteResult | None = None
    native_export_undo: ParamsApplyRecord | None = None
    published: bool = False

    model_config = {"arbitrary_types_allowed": True}
