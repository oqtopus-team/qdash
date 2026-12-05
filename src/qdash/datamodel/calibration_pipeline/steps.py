"""Step models of a calibration pipeline spec and the ``PipelineStep`` union."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from qdash.common.manual_rounds import pair_rounds_for_mode, qubit_rounds_for_mode
from qdash.datamodel.calibration_pipeline.defaults import STEP_ID_PATTERN, configure_all_call
from qdash.datamodel.calibration_pipeline.targets import QubitIdPair  # noqa: TC001 - Pydantic field

# Pydantic validates execution_mode against these Literals at runtime.
from qdash.datamodel.one_qubit_execution_mode import (  # noqa: TC001 - Pydantic field
    OneQubitExecutionMode,
    OneQubitStepExecutionMode,
)
from qdash.datamodel.task_call import CALL_ID_PATTERN, TaskCall, normalize_calls
from qdash.datamodel.two_qubit_execution_mode import (
    DEFAULT_MAX_PARALLEL_OPS,
    TwoQubitExecutionMode,
)


class _StepBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _calls_or_none(value: Any) -> Any:
    if value is None:
        return None
    return list(normalize_calls(value))


def _calls(value: Any) -> Any:
    return list(normalize_calls(value))


_EXECUTION_MODE_DESCRIPTION = (
    "Where and when the step's targets run; every target runs the step's full task list. "
    "parallel_by_round: the scheduler selects rounds of qubits from different MUXes and "
    "the next round starts after every qubit of the current round finishes. "
    "parallel_by_mux: MUXes run in parallel and the qubits of one MUX run one after "
    "another, each MUX advancing independently. sequential: one MUX and one qubit at a time. "
    "simultaneous_spectroscopy: experimental batch spectroscopy. "
    "manual: run the rounds listed in `rounds` exactly as written."
)
_QUBIT_ROUNDS_DESCRIPTION = (
    "Required with execution_mode manual and rejected otherwise: the rounds in run order, "
    'each a list of qubit IDs, e.g. [["0", "8"], ["1", "9"]]. The qubits of a round run in '
    "parallel and the next round starts after all of them finish. A qubit appears in one "
    "round only, the qubits of a round use different MUXes, and the rounds must name exactly "
    "the step's current qubits; nothing is regrouped, reordered or dropped."
)
_PAIR_ROUNDS_DESCRIPTION = (
    "Required with execution_mode manual and rejected otherwise: the rounds in run order, "
    'each a list of directed [control, target] pairs, e.g. [[["0", "1"], ["4", "5"]], '
    '[["8", "9"]]]. Each pair must be a chip coupling in that direction, the pairs of a round '
    "may not share a qubit, a MUX or a modeled readout/control module, and both qubits of "
    "every pair must be current candidates. Rounds are never regrouped, reversed or split."
)
_TWO_QUBIT_MODE_DESCRIPTION = (
    "automatic (default): run an earlier GenerateCRSchedule schedule or generate one from the "
    "candidate qubits. manual: run the pairs listed in `rounds` exactly as written."
)
_MAX_PARALLEL_OPS_DESCRIPTION = (
    f"Pairs per automatically generated CR group; omitted or null uses "
    f"{DEFAULT_MAX_PARALLEL_OPS}. Rejected with execution_mode manual unless omitted or null."
)


def _check_qubit_rounds(step: Any) -> Any:
    # catalog imports the step classes, so the validators import its helpers lazily.
    from qdash.datamodel.calibration_pipeline.catalog import step_name

    qubit_rounds_for_mode(step.execution_mode, step.rounds, step=step_name(step))
    return step


def _check_pair_rounds(step: Any) -> Any:
    from qdash.datamodel.calibration_pipeline.catalog import step_name

    pair_rounds_for_mode(
        step.execution_mode, step.rounds, step.max_parallel_ops, step=step_name(step)
    )
    return step


def _check_configure_call(step: Any) -> Any:
    from qdash.datamodel.calibration_pipeline.catalog import step_calls

    # Resolve the complete call list here so a conflicting implicit Configure
    # call is a validation problem of this step, not an error at plan time.
    step_calls(step)
    return step


_STEP_ID_DESCRIPTION = (
    "Identifier of this step, unique within the pipeline; filters reference it. "
    "Defaults to the step's name. Set it when a pipeline runs the same step type twice."
)
_TASKS_DESCRIPTION = (
    "Task calls to run on every target, in order. A task may appear more than once "
    "when each occurrence has its own call_id."
)
_CONTINUE_DESCRIPTION = (
    "Run a target's later calls after one of its calls fails. A call's on_failure "
    "overrides this for that call."
)


class ConfigureAllStep(_StepBase):
    """Configure every box of the targeted MUXes once."""

    type: Literal["ConfigureAll"]
    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    mux_ids: list[int] | None = Field(
        default=None, description="MUXes to configure; defaults to the targets' MUXes."
    )
    # Omitted from dumps when unset so a spec without it keeps its plan digest.
    call: TaskCall | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Settings of the ConfigureAll call, e.g. "
            '{"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}}. '
            "Its name must be ConfigureAll. The step's mux_ids, or the targets' MUXes, "
            "replace any run.mux_ids. Defaults to a call without settings of its own."
        ),
    )

    @field_validator("call")
    @classmethod
    def _check_call(cls, value: TaskCall | None) -> TaskCall | None:
        """Reject a call that names another task, as a problem at ``steps[i].call``."""
        if value is not None:
            configure_all_call(value)
        return value


class BringUpStep(_StepBase):
    """Initial characterization: resonator and qubit spectroscopy, chevron."""

    type: Literal["BringUp"]
    step_id: str | None = Field(
        default=None, pattern=STEP_ID_PATTERN, description=_STEP_ID_DESCRIPTION
    )
    tasks: list[TaskCall] | None = Field(
        default=None, description=_TASKS_DESCRIPTION + " Defaults to BRINGUP_TASKS."
    )
    # Omitted from dumps at its default so existing specs keep their plan digest.
    execution_mode: OneQubitExecutionMode = Field(
        default="parallel_by_mux",
        exclude_if=lambda value: value == "parallel_by_mux",
        description=(
            "How MUX targets run; explicit qubit targets run directly in parallel. "
            "parallel_by_mux (default): MUXes run in parallel and the qubits of one MUX run one "
            "after another. parallel_by_round: rounds of qubits from different MUXes. "
            "sequential: one MUX and one qubit at a time. simultaneous_spectroscopy: "
            "experimental batch spectroscopy. Bring-up has no manual rounds."
        ),
    )

    _normalize_tasks = field_validator("tasks", mode="before")(_calls_or_none)


class OneQubitCheckStep(_StepBase):
    """Coarse one-qubit characterization (Rabi, HPI, PI pulses)."""

    type: Literal["OneQubitCheck"]
    step_id: str | None = Field(
        default=None, pattern=STEP_ID_PATTERN, description=_STEP_ID_DESCRIPTION
    )
    execution_mode: OneQubitStepExecutionMode = Field(
        default="parallel_by_round", description=_EXECUTION_MODE_DESCRIPTION
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    rounds: list[list[str]] | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_QUBIT_ROUNDS_DESCRIPTION
    )
    tasks: list[TaskCall] | None = Field(
        default=None, description=_TASKS_DESCRIPTION + " Defaults to CHECK_1Q_TASKS."
    )
    configure: bool = Field(default=False, description="Run Configure before the first task.")

    _normalize_tasks = field_validator("tasks", mode="before")(_calls_or_none)
    _check_configure = model_validator(mode="after")(_check_configure_call)
    _check_rounds = model_validator(mode="after")(_check_qubit_rounds)


class OneQubitFineTuneStep(_StepBase):
    """Fine one-qubit calibration (DRAG, readout classification, benchmarking)."""

    type: Literal["OneQubitFineTune"]
    step_id: str | None = Field(
        default=None, pattern=STEP_ID_PATTERN, description=_STEP_ID_DESCRIPTION
    )
    execution_mode: OneQubitStepExecutionMode = Field(
        default="parallel_by_round", description=_EXECUTION_MODE_DESCRIPTION
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    rounds: list[list[str]] | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_QUBIT_ROUNDS_DESCRIPTION
    )
    tasks: list[TaskCall] | None = Field(
        default=None,
        description=_TASKS_DESCRIPTION + " Defaults to FULL_1Q_TASKS_AFTER_CHECK.",
    )
    configure: bool = Field(default=False, description="Run Configure before the first task.")

    _normalize_tasks = field_validator("tasks", mode="before")(_calls_or_none)
    _check_configure = model_validator(mode="after")(_check_configure_call)
    _check_rounds = model_validator(mode="after")(_check_qubit_rounds)


class CustomOneQubitStep(_StepBase):
    """Any sequence of qubit task calls on the current candidate qubits."""

    type: Literal["CustomOneQubit"]
    step_name: str = Field(
        default="custom_one_qubit",
        pattern=STEP_ID_PATTERN,
        description="Name and step_id of this step; unique within the pipeline.",
    )
    tasks: list[TaskCall] = Field(min_length=1, description=_TASKS_DESCRIPTION)
    execution_mode: OneQubitStepExecutionMode = Field(
        default="parallel_by_round", description=_EXECUTION_MODE_DESCRIPTION
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    rounds: list[list[str]] | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_QUBIT_ROUNDS_DESCRIPTION
    )
    continue_on_failure: bool = Field(default=False, description=_CONTINUE_DESCRIPTION)

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _check_rounds = model_validator(mode="after")(_check_qubit_rounds)


class _FilterReference(_StepBase):
    step: str | None = Field(
        default=None,
        pattern=STEP_ID_PATTERN,
        description=(
            "step_id of an earlier one-qubit step to read. Omitted: the latest of "
            "OneQubitFineTune and OneQubitCheck, as in version 1."
        ),
    )
    call_id: str | None = Field(
        default=None,
        pattern=CALL_ID_PATTERN,
        description="call_id within `step` to read; requires `step`.",
    )


class FilterByStatusStep(_FilterReference):
    """Keep only the qubits whose referenced step or call succeeded."""

    type: Literal["FilterByStatus"]


class FilterByMetricStep(_FilterReference):
    """Keep only the qubits whose metric from the referenced step or call meets the threshold."""

    type: Literal["FilterByMetric"]
    metric: str = Field(
        min_length=1,
        description=(
            'Metric name, e.g. "x90_fidelity". With call_id it is an output '
            'parameter of that call, e.g. "t2_star".'
        ),
    )
    threshold: float = Field(description="Qubits with metric >= threshold are kept.")


class GenerateCRScheduleStep(_StepBase):
    """Plan parallel cross-resonance groups for the candidate qubits."""

    type: Literal["GenerateCRSchedule"]
    max_parallel_ops: int = Field(default=10, ge=1, le=100)
    inverse: bool = Field(
        default=False,
        description="Reverse CR direction: control has the higher design frequency.",
    )


class _TwoQubitModeStep(_StepBase):
    """Two-qubit steps with an execution_mode; adds no fields.

    ``max_parallel_ops`` is ``None`` when unset, as in the workflow's two-qubit steps, so a
    client that serializes every field can send ``null`` for a manual step. Dumps keep their
    earlier form, and so their plan digest: a manual step leaves the cap out and an automatic
    step writes the cap it runs with.
    """

    @model_serializer(mode="wrap")
    def _dump_cap(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Drop a manual step's cap; write an automatic step's effective cap."""
        data = handler(self)
        if isinstance(data, dict) and "max_parallel_ops" in data:
            if getattr(self, "execution_mode", None) == "manual":
                del data["max_parallel_ops"]
            elif data["max_parallel_ops"] is None:
                data["max_parallel_ops"] = DEFAULT_MAX_PARALLEL_OPS
        return data


class TwoQubitCalibrationStep(_TwoQubitModeStep):
    """Full coupling calibration on the scheduled pairs."""

    type: Literal["TwoQubitCalibration"]
    step_id: str | None = Field(
        default=None, pattern=STEP_ID_PATTERN, description=_STEP_ID_DESCRIPTION
    )
    tasks: list[TaskCall] | None = Field(
        default=None, description=_TASKS_DESCRIPTION + " Defaults to FULL_2Q_TASKS."
    )
    # Omitted from dumps at their defaults so existing specs keep their plan digest.
    execution_mode: TwoQubitExecutionMode = Field(
        default="automatic",
        exclude_if=lambda value: value == "automatic",
        description=_TWO_QUBIT_MODE_DESCRIPTION,
    )
    rounds: list[list[QubitIdPair]] | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_PAIR_ROUNDS_DESCRIPTION
    )
    max_parallel_ops: int | None = Field(
        default=None, ge=1, le=100, description=_MAX_PARALLEL_OPS_DESCRIPTION
    )

    _normalize_tasks = field_validator("tasks", mode="before")(_calls_or_none)
    _check_rounds = model_validator(mode="after")(_check_pair_rounds)


class CustomTwoQubitStep(_TwoQubitModeStep):
    """Any sequence of coupling task calls on the candidate couplings."""

    type: Literal["CustomTwoQubit"]
    step_name: str = Field(
        default="custom_two_qubit",
        pattern=STEP_ID_PATTERN,
        description="Name and step_id of this step; unique within the pipeline.",
    )
    tasks: list[TaskCall] = Field(min_length=1, description=_TASKS_DESCRIPTION)
    # Omitted from dumps at their defaults so existing specs keep their plan digest.
    execution_mode: TwoQubitExecutionMode = Field(
        default="automatic",
        exclude_if=lambda value: value == "automatic",
        description=_TWO_QUBIT_MODE_DESCRIPTION,
    )
    rounds: list[list[QubitIdPair]] | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_PAIR_ROUNDS_DESCRIPTION
    )
    max_parallel_ops: int | None = Field(
        default=None, ge=1, le=100, description=_MAX_PARALLEL_OPS_DESCRIPTION
    )
    continue_on_failure: bool = Field(default=False, description=_CONTINUE_DESCRIPTION)

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _check_rounds = model_validator(mode="after")(_check_pair_rounds)


PipelineStep = Annotated[
    ConfigureAllStep
    | BringUpStep
    | OneQubitCheckStep
    | OneQubitFineTuneStep
    | CustomOneQubitStep
    | FilterByStatusStep
    | FilterByMetricStep
    | GenerateCRScheduleStep
    | TwoQubitCalibrationStep
    | CustomTwoQubitStep,
    Field(discriminator="type"),
]
