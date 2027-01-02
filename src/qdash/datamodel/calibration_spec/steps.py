"""Step models of a calibration spec and the discriminated ``CalibrationSpecStep`` union."""

from __future__ import annotations

from functools import partial
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from qdash.calibration.steps import HARDWARE_BATCH_MODES
from qdash.common.manual_rounds import mode_for_rounds, pair_rounds_for_mode, qubit_rounds_for_mode
from qdash.datamodel.calibration_spec.defaults import STEP_ID_PATTERN, configure_all_call
from qdash.datamodel.calibration_spec.targets import (
    QubitIdPair,
    ordered_rounds,
)

# Runtime imports: Pydantic validates execution_mode against these Literals.
from qdash.datamodel.one_qubit_execution_mode import (  # noqa: TC001 - Pydantic field
    BringUpExecutionMode,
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
    "parallel_by_round: one qubit of every MUX at a time; the qubits of a round finish a call "
    "before any of them starts the next one. "
    "parallel_by_mux: MUXes in parallel, each finished before a new one starts when workers are "
    "short. auto: each target as soon as its data and the hardware it needs are free. "
    "sequential: one qubit at a time. "
    "simultaneous_spectroscopy: experimental batch spectroscopy. "
    "manual: run the rounds listed in `rounds` exactly as written; listing `rounds` with the "
    "mode omitted or auto means manual."
)
_QUBIT_ROUNDS_DESCRIPTION = (
    "Required with execution_mode manual, which listing them with the mode omitted or auto "
    "selects, and rejected otherwise: the rounds in run order, "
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
    "candidate qubits. manual: run the pairs listed in `rounds` exactly as written; listing "
    "`rounds` with the mode omitted or auto means manual. auto: Workflow Core V2 asks the "
    "step's target planner (the V1 step runtime runs automatic)."
)
_MAX_PARALLEL_OPS_DESCRIPTION = (
    f"Pairs per automatically generated CR group; omitted or null uses "
    f"{DEFAULT_MAX_PARALLEL_OPS}. Rejected with execution_mode manual unless omitted or null."
)


def _check_qubit_rounds(step: Any) -> Any:
    # catalog imports the step classes, so the validators import its helpers lazily.
    from qdash.datamodel.calibration_spec.catalog import step_name

    qubit_rounds_for_mode(step.execution_mode, step.rounds, step=step_name(step))
    return step


def _check_pair_rounds(step: Any) -> Any:
    from qdash.datamodel.calibration_spec.catalog import step_name

    pair_rounds_for_mode(
        step.execution_mode, step.rounds, step.max_parallel_ops, step=step_name(step)
    )
    return step


_SCHEDULER_PATTERN = r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$"
_SCHEDULER_DESCRIPTION = (
    "Target planner of Workflow Core V2 that selects and ranks the step's targets, such as "
    '"qubex-cr" or "qubex-local-slot". Omitted: the backend\'s default planner, else every '
    "candidate as given. The V1 step runtime ignores it. Rejected with manual rounds."
)
_SCHEDULER_OPTIONS_DESCRIPTION = (
    'Settings for the step\'s target planner, e.g. {"strict_phase_order": true}; what each '
    "planner reads is its own. Rejected with manual rounds."
)
_SCHEDULING_POLICY_DESCRIPTION = (
    "Policy that orders the step's ready work on the scheduler: wavefront (each target goes on "
    "as soon as it can, compatible work batched), serial (one at a time, in plan order), "
    "mux_first (finish the MUXes already started before new ones), round (one call at a time "
    "across every target), or a plugin's. It never changes which targets run; that is the "
    "scheduler field. Omitted: the execution_mode's own, which is wavefront for auto, automatic and "
    "manual, serial for sequential, mux_first for parallel_by_mux and round for "
    "parallel_by_round. Rejected with parallel_batch and simultaneous_spectroscopy."
)
_BATCH_DESCRIPTION = (
    "Native batching of Workflow Core V2. Omitted: the backend decides. true: every call "
    "must run batched (a task with batch execution and no input overrides). false: each "
    "target runs in a hardware call of its own, while targets on independent hardware still "
    "run in parallel. true is rejected with sequential and with manual rounds; false with "
    "parallel_batch and simultaneous_spectroscopy, which batch by definition."
)
_STEP_MAX_PARALLEL_OPS_DESCRIPTION = (
    "The most of the step's targets that run at once under Workflow Core V2. Omitted: as "
    "many as the hardware allows. Rejected with manual rounds and with max_parallel_workers."
)
_TARGETS_FROM_DESCRIPTION = (
    "step_id of an earlier TwoQubit step whose planned couplings this step runs again, less "
    "those on qubits an earlier filter dropped (Workflow Core V2). Rejected with scheduler, "
    "scheduler_options and manual rounds."
)


def _rounds_mean_manual(data: Any) -> Any:
    """Rounds listed with the mode left out or ``auto`` ask for the rounds as written. A
    ``null`` mode is no mode at all and is refused, as the SDKs refuse it."""
    if isinstance(data, dict) and data.get("rounds") is not None:
        mode = data.get("execution_mode")
        if "execution_mode" in data and not isinstance(mode, str):
            return data
        resolved = mode_for_rounds(
            mode if isinstance(mode, str) else "",
            data["rounds"],
            mode_given="execution_mode" in data,
        )
        if resolved != mode:
            return {**data, "execution_mode": resolved}
    return data


def _check_scheduling(step: Any) -> Any:
    """Refuse the combinations of the V2 scheduling fields that contradict each other."""
    from qdash.datamodel.calibration_spec.catalog import step_name

    label, mode = step_name(step), step.execution_mode
    manual = mode == "manual"
    problems: list[str] = []
    if step.batch is True and mode == "sequential":
        problems.append("batch=true runs targets together, execution_mode 'sequential' one by one")
    if step.batch is True and manual:
        problems.append("batch=true would regroup the rounds, which run as written")
    if step.batch is False and mode in HARDWARE_BATCH_MODES:
        problems.append(f"batch=false contradicts execution_mode {mode!r}, which batches")
    if step.scheduling_policy is not None and mode in HARDWARE_BATCH_MODES:
        problems.append(f"execution_mode {mode!r} batches by itself; it takes no scheduling_policy")
    if step.batch is True and step.scheduling_policy == "serial":
        problems.append("batch=true runs targets together, scheduling_policy 'serial' one by one")
    if manual and (step.scheduler is not None or step.scheduler_options is not None):
        problems.append("a scheduler plans the targets the rounds already fix")
    cap = getattr(step, "max_parallel_ops", None)
    if not isinstance(step, TwoQubitStep) and cap is not None:
        if manual:
            problems.append("max_parallel_ops would split the rounds, which run as written")
        if step.max_parallel_workers is not None:
            problems.append(
                "max_parallel_workers caps the worker processes of parallel_batch and "
                "max_parallel_ops the ops of a Workflow Core V2 step; set one of them"
            )
    if getattr(step, "targets_from", None) is not None:
        if step.scheduler is not None or step.scheduler_options is not None:
            problems.append("targets_from reuses an earlier plan; it takes no scheduler")
        if manual:
            problems.append("targets_from reuses an earlier plan; manual rounds fix their own")
    if problems:
        raise ValueError(f"{label}: " + "; ".join(problems))
    return step


_STEP_ID_DESCRIPTION = (
    "Identifier of this step, unique within the spec; filters reference it. "
    "Defaults to the step's name. Set it when a spec runs the same step type twice."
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
    execution_mode: BringUpExecutionMode = Field(
        default="parallel_by_mux",
        exclude_if=lambda value: value == "parallel_by_mux",
        description=(
            "How the targets run. parallel_by_mux (default): MUXes in parallel, each finished "
            "before a new one starts when workers are short. parallel_by_round: one call at a "
            "time across every MUX. auto: each target as soon as its data and the hardware it "
            "needs are free. sequential: one qubit at a time. In all four a "
            "MUX-level task runs once per MUX, for every selected qubit of it. "
            "simultaneous_spectroscopy: "
            "experimental batch spectroscopy. parallel_batch: every call must be a task with batch "
            "execution; MUXes run in box-atomic chunks, one worker process per chunk, and each "
            "call runs once over the chunk's MUXes. Bring-up has no manual rounds."
        ),
    )
    # Omitted from dumps when false so existing specs keep their plan digest.
    continue_on_failure: bool = Field(
        default=False, exclude_if=lambda value: not value, description=_CONTINUE_DESCRIPTION
    )
    # Omitted from dumps when unset so existing specs keep their plan digest.
    # Strict, as the runtime step and the TypeScript SDK are: no bool or numeric string.
    max_parallel_workers: StrictInt | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda value: value is None,
        description=(
            "parallel_batch only: the most worker processes the step's MUX chunks run in. "
            "Unset uses the server's QDASH_MAX_PARALLEL_WORKERS, which also caps a larger value."
        ),
    )

    # The V2 scheduling fields are omitted from dumps when unset so existing specs keep
    # their plan digest.
    scheduler: str | None = Field(
        default=None,
        pattern=_SCHEDULER_PATTERN,
        exclude_if=lambda value: value is None,
        description=_SCHEDULER_DESCRIPTION,
    )
    scheduler_options: dict[str, Any] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=_SCHEDULER_OPTIONS_DESCRIPTION,
    )
    scheduling_policy: str | None = Field(
        default=None,
        pattern=_SCHEDULER_PATTERN,
        exclude_if=lambda value: value is None,
        description=_SCHEDULING_POLICY_DESCRIPTION,
    )
    batch: StrictBool | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_BATCH_DESCRIPTION
    )
    max_parallel_ops: StrictInt | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda value: value is None,
        description=_STEP_MAX_PARALLEL_OPS_DESCRIPTION,
    )

    _normalize_tasks = field_validator("tasks", mode="before")(_calls_or_none)
    _check_scheduling = model_validator(mode="after")(_check_scheduling)

    @model_validator(mode="after")
    def _check_max_parallel_workers(self) -> BringUpStep:
        from qdash.datamodel.calibration_spec.catalog import step_name
        from qdash.datamodel.one_qubit_execution_mode import validate_max_parallel_workers

        validate_max_parallel_workers(
            self.execution_mode, self.max_parallel_workers, step=step_name(self)
        )
        return self


class OneQubitStep(_StepBase):
    """The listed qubit task calls, in order, on every candidate qubit.

    The first one-qubit step runs on the spec's targets. After a filter or an earlier
    OneQubit or BringUp step it runs on the current candidate qubits.
    """

    type: Literal["OneQubit"]
    step_id: str | None = Field(
        default=None,
        pattern=STEP_ID_PATTERN,
        description=_STEP_ID_DESCRIPTION.replace("the step's name", '"one_qubit"'),
    )
    tasks: list[TaskCall] = Field(
        min_length=1,
        description=_TASKS_DESCRIPTION
        + ' Put a {"name": "Configure"} call first to configure each qubit before its tasks.',
    )
    execution_mode: OneQubitStepExecutionMode = Field(
        default="parallel_by_round", description=_EXECUTION_MODE_DESCRIPTION
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    rounds: list[list[str]] | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_QUBIT_ROUNDS_DESCRIPTION
    )
    continue_on_failure: bool = Field(default=False, description=_CONTINUE_DESCRIPTION)
    # Omitted from dumps when unset so existing specs keep their plan digest.
    # Strict, as the runtime step and the TypeScript SDK are: no bool or numeric string.
    max_parallel_workers: StrictInt | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda value: value is None,
        description=(
            "parallel_batch only: the most worker processes the step's MUX chunks run in. "
            "Unset uses the server's QDASH_MAX_PARALLEL_WORKERS, which also caps a larger value."
        ),
    )

    # The V2 scheduling fields are omitted from dumps when unset so existing specs keep
    # their plan digest.
    scheduler: str | None = Field(
        default=None,
        pattern=_SCHEDULER_PATTERN,
        exclude_if=lambda value: value is None,
        description=_SCHEDULER_DESCRIPTION,
    )
    scheduler_options: dict[str, Any] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=_SCHEDULER_OPTIONS_DESCRIPTION,
    )
    scheduling_policy: str | None = Field(
        default=None,
        pattern=_SCHEDULER_PATTERN,
        exclude_if=lambda value: value is None,
        description=_SCHEDULING_POLICY_DESCRIPTION,
    )
    batch: StrictBool | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_BATCH_DESCRIPTION
    )
    max_parallel_ops: StrictInt | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda value: value is None,
        description=_STEP_MAX_PARALLEL_OPS_DESCRIPTION,
    )

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _ordered_rounds = field_validator("rounds", mode="before")(partial(ordered_rounds, pairs=False))
    _rounds_mean_manual = model_validator(mode="before")(_rounds_mean_manual)
    _check_rounds = model_validator(mode="after")(_check_qubit_rounds)
    _check_scheduling = model_validator(mode="after")(_check_scheduling)

    @model_validator(mode="after")
    def _check_max_parallel_workers(self) -> OneQubitStep:
        from qdash.datamodel.calibration_spec.catalog import step_name
        from qdash.datamodel.one_qubit_execution_mode import validate_max_parallel_workers

        validate_max_parallel_workers(
            self.execution_mode, self.max_parallel_workers, step=step_name(self)
        )
        return self


class _FilterReference(_StepBase):
    step: str | None = Field(
        default=None,
        pattern=STEP_ID_PATTERN,
        description=(
            "step_id of an earlier OneQubit or BringUp step to read. Omitted: the latest "
            "OneQubit or BringUp step before this filter."
        ),
    )
    call_id: str | None = Field(
        default=None,
        pattern=CALL_ID_PATTERN,
        description=(
            "call_id to read within `step`, or within the latest earlier OneQubit or BringUp "
            "step when `step` is omitted."
        ),
    )


class FilterByStatusStep(_FilterReference):
    """Keep only the qubits whose referenced step or call succeeded.

    Each qubit is decided as soon as its own result is there; put a Barrier before or after
    the filter to wait for every qubit.
    """

    type: Literal["FilterByStatus"]


class FilterByMetricStep(_FilterReference):
    """Keep only the qubits whose metric from the referenced step or call meets the threshold.

    Decided qubit by qubit, as FilterByStatus is, on what this run measured.
    """

    type: Literal["FilterByMetric"]
    metric: str = Field(
        min_length=1,
        description=(
            'With call_id, an output parameter of that call, e.g. "x90_gate_fidelity" of '
            'X90InterleavedRandomizedBenchmarking or "t2_star" of CheckRamsey. Without '
            'call_id, a metric the step derives; only BringUp derives any, e.g. "qubit_frequency".'
        ),
    )
    threshold: float = Field(description="Qubits with metric >= threshold are kept.")


class BarrierStep(_StepBase):
    """Wait until every earlier step finished on every target, however it ended, before any
    later step starts. Without one, a target goes on as soon as its own inputs are ready."""

    type: Literal["Barrier"]
    step_id: str | None = Field(
        default=None,
        pattern=STEP_ID_PATTERN,
        description="Optional name of this barrier in the plan, unique within the spec.",
    )


class GenerateCRScheduleStep(_StepBase):
    """Plan parallel cross-resonance groups for the candidate qubits."""

    type: Literal["GenerateCRSchedule"]
    max_parallel_ops: int = Field(default=10, ge=1, le=100)
    inverse: bool = Field(
        default=False,
        description="Reverse CR direction: control has the higher design frequency.",
    )


class TwoQubitStep(_StepBase):
    """The listed coupling task calls, in order, on the candidate couplings.

    ``max_parallel_ops`` is ``None`` when unset, as in the workflow's two-qubit step, so a
    client that serializes every field can send ``null`` for a manual step. Dumps leave a
    manual step's cap out and write the cap an automatic step runs with.
    """

    type: Literal["TwoQubit"]
    step_id: str | None = Field(
        default=None,
        pattern=STEP_ID_PATTERN,
        description=_STEP_ID_DESCRIPTION.replace("the step's name", '"two_qubit"'),
    )
    tasks: list[TaskCall] = Field(min_length=1, description=_TASKS_DESCRIPTION)
    # Omitted from dumps at their defaults so specs without them keep their plan digest.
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
    # The V2 scheduling fields are omitted from dumps when unset so existing specs keep
    # their plan digest.
    scheduler: str | None = Field(
        default=None,
        pattern=_SCHEDULER_PATTERN,
        exclude_if=lambda value: value is None,
        description=_SCHEDULER_DESCRIPTION,
    )
    scheduler_options: dict[str, Any] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=_SCHEDULER_OPTIONS_DESCRIPTION,
    )
    scheduling_policy: str | None = Field(
        default=None,
        pattern=_SCHEDULER_PATTERN,
        exclude_if=lambda value: value is None,
        description=_SCHEDULING_POLICY_DESCRIPTION,
    )
    batch: StrictBool | None = Field(
        default=None, exclude_if=lambda value: value is None, description=_BATCH_DESCRIPTION
    )
    targets_from: str | None = Field(
        default=None,
        pattern=STEP_ID_PATTERN,
        exclude_if=lambda value: value is None,
        description=_TARGETS_FROM_DESCRIPTION,
    )

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _ordered_rounds = field_validator("rounds", mode="before")(partial(ordered_rounds, pairs=True))
    _rounds_mean_manual = model_validator(mode="before")(_rounds_mean_manual)
    _check_rounds = model_validator(mode="after")(_check_pair_rounds)
    _check_scheduling = model_validator(mode="after")(_check_scheduling)

    @model_serializer(mode="wrap")
    def _dump_cap(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Drop a manual step's cap; write an automatic step's effective cap."""
        data = handler(self)
        if isinstance(data, dict) and "max_parallel_ops" in data:
            if self.execution_mode == "manual":
                del data["max_parallel_ops"]
            elif data["max_parallel_ops"] is None:
                data["max_parallel_ops"] = DEFAULT_MAX_PARALLEL_OPS
        return data


CalibrationSpecStep = Annotated[
    ConfigureAllStep
    | BringUpStep
    | OneQubitStep
    | FilterByStatusStep
    | FilterByMetricStep
    | BarrierStep
    | GenerateCRScheduleStep
    | TwoQubitStep,
    Field(discriminator="type"),
]
