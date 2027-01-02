"""Built-in calibration steps, in the form both the SDK and the worker accept.

Every class mirrors one step type of the calibration spec (version 4) field for field, with the
same defaults, and serializes with :meth:`ExecutionStep.to_spec` to that step's JSON
with only the fields that were set. The SDK sends that JSON to the server; the worker validates
the same JSON with the server's model and runs the spec made of it, so a step written
here runs the same way from a script and from a saved workflow.

Checks that need the chip, the task catalog or the whole calibration (task names, call ID
uniqueness, step order, manual round layout) are made by the server when validating, and by
the worker before anything is reserved.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from qdash.calibration._task_call import CALL_ID_PATTERN, TaskCall
from qdash.calibration.targets import ordered_rounds

__all__ = [
    "DEFAULT_MAX_PARALLEL_OPS",
    "HARDWARE_BATCH_MODES",
    "STEP_ID_PATTERN",
    "Barrier",
    "BringUp",
    "CalibrationStepDefinition",
    "ConfigureAll",
    "ExecutionStep",
    "FilterByMetric",
    "FilterByStatus",
    "GenerateCRSchedule",
    "OneQubit",
    "OneQubitExecutionMode",
    "OneQubitStepExecutionMode",
    "TwoQubit",
    "TwoQubitExecutionMode",
]

STEP_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
PLUGIN_NAME_PATTERN = r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$"
HARDWARE_BATCH_MODES: frozenset[str] = frozenset({"parallel_batch", "simultaneous_spectroscopy"})
"""One-qubit execution modes that batch the hardware themselves."""

OneQubitExecutionMode = Literal["auto", "parallel_batch", "simultaneous_spectroscopy"]
"""Modes of ``BringUp``, which has no manual rounds. ``"auto"`` runs the step on the
scheduler, in the order of its ``scheduling_policy``; the others batch the hardware."""

OneQubitStepExecutionMode = Literal["auto", "manual", "parallel_batch", "simultaneous_spectroscopy"]
"""Modes of ``OneQubit``. Listing ``rounds`` with the mode unset or ``"auto"`` means
``"manual"``."""

TwoQubitExecutionMode = Literal["automatic", "manual", "auto"]
"""Modes of ``TwoQubit``. ``"auto"`` and ``"automatic"`` are the same until the step lists
``rounds``: ``"auto"`` runs them as ``"manual"``, and ``"automatic"`` rejects them."""

DEFAULT_MAX_PARALLEL_OPS = 10
"""Pairs per automatically generated CR group when ``max_parallel_ops`` is unset."""


def _calls(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise ValueError("tasks must be a list of TaskCall entries")  # noqa: TRY004 - Pydantic validator: only ValueError becomes ValidationError
    calls = []
    for index, entry in enumerate(value):
        if isinstance(entry, str):
            raise ValueError(  # noqa: TRY004 - Pydantic validator: only ValueError becomes ValidationError
                f"tasks[{index}] is the task name {entry!r}; wrap it as TaskCall(name={entry!r})"
            )
        if isinstance(entry, TaskCall) and type(entry) is not TaskCall:
            # The worker's validated subclass, or another TaskCall subclass: keep what was set.
            calls.append(TaskCall.model_validate(entry.model_dump(exclude_unset=True)))
        else:
            calls.append(entry)
    return calls


class ExecutionStep(BaseModel):
    """Base of the built-in step definitions; each step that a run reaches is one Execution.

    A run records every step it reaches, measurement or not, in its own Execution in the
    step's order: calibration steps with their task results, ``FilterByStatus`` and
    ``FilterByMetric`` with the candidates they kept and why each excluded one was left out,
    and ``GenerateCRSchedule`` with the groups it planned. A step the run never reaches has
    no Execution. Building a definition is pure: it reads nothing and runs nothing.
    """

    model_config = ConfigDict(extra="forbid")

    type: ClassVar[str]

    def to_spec(self) -> dict[str, Any]:
        """The step as the calibration spec's JSON, with only the fields that were set."""
        return {"type": self.type, **self.model_dump(mode="json", exclude_unset=True)}


def _rounds_mean_manual(data: Any) -> Any:
    """Rounds listed with the mode left out or ``"auto"`` run as written: ``"manual"``. A
    ``None`` mode is refused, as the server refuses a ``null`` one."""
    if (
        isinstance(data, dict)
        and data.get("rounds") is not None
        and ("execution_mode" not in data or data["execution_mode"] == "auto")
    ):
        return {**data, "execution_mode": "manual"}
    return data


def _check_qubit_rounds(mode: str, rounds: Sequence[Sequence[str]] | None, step: str) -> None:
    if mode == "manual" and rounds is None:
        raise ValueError(f"{step}: execution_mode 'manual' needs rounds")
    if mode != "manual" and rounds is not None:
        raise ValueError(f"{step}: rounds need execution_mode 'manual', 'auto' or none")


def _check_scheduling(step: Any) -> None:
    """The server's checks of the Workflow Core V2 scheduling fields, as one message."""
    mode, manual = step.execution_mode, step.execution_mode == "manual"
    problems: list[str] = []
    if step.batch is True and manual:
        problems.append("batch=true would regroup the rounds, which run as written")
    if step.batch is False and mode in HARDWARE_BATCH_MODES:
        problems.append(f"batch=false contradicts execution_mode {mode!r}, which batches")
    if step.scheduling_policy is not None and mode in HARDWARE_BATCH_MODES:
        problems.append(f"execution_mode {mode!r} batches by itself; it takes no scheduling_policy")
    if step.batch is True and step.scheduling_policy == "serial":
        problems.append("batch=true runs targets together, scheduling_policy 'serial' one by one")
    if manual and (step.target_planner is not None or step.target_planner_options is not None):
        problems.append("a target planner plans the targets the rounds already fix")
    if not isinstance(step, TwoQubit) and step.max_parallel_ops is not None:
        if manual:
            problems.append("max_parallel_ops would split the rounds, which run as written")
        if step.max_parallel_workers is not None:
            problems.append(
                "max_parallel_workers caps the worker processes of parallel_batch and "
                "max_parallel_ops the ops of a Workflow Core V2 step; set one of them"
            )
    if isinstance(step, TwoQubit) and step.targets_from is not None:
        if step.target_planner is not None or step.target_planner_options is not None:
            problems.append("targets_from reuses an earlier plan; it takes no target planner")
        if manual:
            problems.append("targets_from reuses an earlier plan; manual rounds fix their own")
    if problems:
        raise ValueError(f"{step.step_id or step.type}: " + "; ".join(problems))


def _check_pair_rounds(
    mode: str, rounds: Sequence[Any] | None, max_parallel_ops: int | None, step: str
) -> None:
    _check_qubit_rounds(mode, rounds, step)
    if mode == "manual" and max_parallel_ops is not None:
        raise ValueError(
            f"{step}: max_parallel_ops only caps automatic groups; remove it with manual rounds"
        )


class ConfigureAll(ExecutionStep):
    """Configure every box of the targeted MUXes once."""

    type: ClassVar[str] = "ConfigureAll"

    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    mux_ids: list[int] | None = None
    call: TaskCall | None = None

    @field_validator("call")
    @classmethod
    def _configure_all(cls, value: TaskCall | None) -> TaskCall | None:
        if value is not None and value.name != "ConfigureAll":
            raise ValueError(
                f"a ConfigureAll step's call must name ConfigureAll, got {value.name!r}"
            )
        return value


class BringUp(ExecutionStep):
    """Initial characterization: spectroscopy and chevron per MUX and qubit.

    ``tasks`` defaults to the bring-up task calls; ``execution_mode`` applies to MUX targets.
    ``"parallel_batch"`` runs tasks with batch execution over box-atomic MUX chunks,
    one worker process per chunk (a MUX-level task over the chunk's MUX
    representatives, a qubit-level task over its qubits); ``max_parallel_workers`` (``parallel_batch``
    only) caps those processes, and unset uses the server's limit.

    ``scheduling_policy`` orders the step's ready work: ``"wavefront"`` (the default: each
    target goes on as soon as it can), ``"mux_first"`` (started MUXes finish before new ones),
    ``"round"`` (every target finishes a task call before any starts the next), ``"serial"`` (one
    call at a time) or a plugin's. The modes that batch the hardware themselves take none.
    """

    type: ClassVar[str] = "BringUp"

    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    tasks: list[TaskCall] | None = None
    execution_mode: OneQubitExecutionMode = "auto"
    continue_on_failure: bool = False
    max_parallel_workers: StrictInt | None = Field(default=None, ge=1)
    target_planner: str | None = Field(default=None, pattern=PLUGIN_NAME_PATTERN)
    target_planner_options: dict[str, Any] | None = None
    scheduling_policy: str | None = Field(default=None, pattern=PLUGIN_NAME_PATTERN)
    batch: StrictBool | None = None
    max_parallel_ops: StrictInt | None = Field(default=None, ge=1)

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)

    @model_validator(mode="after")
    def _workers(self) -> BringUp:
        _check_scheduling(self)
        if self.max_parallel_workers is not None and self.execution_mode != "parallel_batch":
            raise ValueError(
                f"{self.step_id or self.type}: max_parallel_workers applies only to "
                f"execution_mode 'parallel_batch', not {self.execution_mode!r}"
            )
        return self


def _qubit_rounds(value: Any) -> Any:
    return None if value is None else ordered_rounds(value, pairs=False)


class OneQubit(ExecutionStep):
    """The given task calls, in order, on every candidate qubit.

    ``tasks`` is required; put ``TaskCall(name="Configure")`` first to configure each qubit
    before its tasks. ``step_id`` defaults to ``"one_qubit"``; set it when a calibration runs
    several one-qubit steps. The step derives no step-level metrics: filter a call's output
    with ``FilterByMetric(call_id=..., metric=...)``. ``max_parallel_workers``
    (``parallel_batch`` only) caps the worker processes of the MUX chunks, and unset uses
    the server's limit. ``scheduling_policy`` orders the ready work, as on :class:`BringUp`.

    To run one group of qubits after another, each through every call, list ``rounds``, or
    name a planner that groups them, such as ``target_planner="qubex-local-slot"`` with
    ``target_planner_options={"strict_rounds": True}`` for one qubit of each MUX at a time.
    """

    type: ClassVar[str] = "OneQubit"

    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    tasks: list[TaskCall] = Field(min_length=1)
    execution_mode: OneQubitStepExecutionMode = "auto"
    rounds: list[list[str]] | None = None
    continue_on_failure: bool = False
    max_parallel_workers: StrictInt | None = Field(default=None, ge=1)
    target_planner: str | None = Field(default=None, pattern=PLUGIN_NAME_PATTERN)
    target_planner_options: dict[str, Any] | None = None
    scheduling_policy: str | None = Field(default=None, pattern=PLUGIN_NAME_PATTERN)
    batch: StrictBool | None = None
    max_parallel_ops: StrictInt | None = Field(default=None, ge=1)

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _ordered_rounds = field_validator("rounds", mode="before")(_qubit_rounds)
    _manual = model_validator(mode="before")(_rounds_mean_manual)

    @model_validator(mode="after")
    def _rounds(self) -> OneQubit:
        _check_qubit_rounds(self.execution_mode, self.rounds, self.step_id or self.type)
        _check_scheduling(self)
        if self.max_parallel_workers is not None and self.execution_mode != "parallel_batch":
            raise ValueError(
                f"{self.step_id or self.type}: max_parallel_workers applies only to "
                f"execution_mode 'parallel_batch', not {self.execution_mode!r}"
            )
        return self


class _FilterReference(ExecutionStep):
    """``step`` names the step to read; omitted, the latest earlier OneQubit or BringUp step.

    ``call_id`` reads that one call of the step.
    """

    step: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    call_id: str | None = Field(default=None, pattern=CALL_ID_PATTERN)


class FilterByStatus(_FilterReference):
    """Keep only the qubits whose referenced step or call succeeded.

    Each qubit is decided as soon as its own result is there, and one that passes goes on to
    the later steps without waiting for the others. Put a :class:`Barrier` before or after
    the filter to wait for every qubit.
    """

    type: ClassVar[str] = "FilterByStatus"


class FilterByMetric(_FilterReference):
    """Keep only the qubits whose metric meets ``threshold`` (``metric >= threshold``).

    With ``call_id``, ``metric`` is an output parameter of that call, e.g.
    ``FilterByMetric(call_id="X90InterleavedRandomizedBenchmarking",
    metric="x90_gate_fidelity", threshold=0.9)``. Without it, a metric the step derives;
    only ``BringUp`` derives any.

    Each qubit is decided on its own, as with :class:`FilterByStatus`, on what this run
    measured: a qubit without the metric is left out, whatever an earlier run stored.
    """

    type: ClassVar[str] = "FilterByMetric"

    metric: str = Field(min_length=1)
    threshold: float


class Barrier(ExecutionStep):
    """Wait until every earlier step finished on every target before any later step starts.

    Steps do not wait for each other as a whole: a target goes on as soon as its own inputs
    are ready. Add a barrier where the whole chip must settle first. It only orders: a target
    that failed or was filtered out stops nothing but its own later work. It may stand anywhere
    and repeat.

    ``step_id`` only names it in the plan; no other step refers to a barrier.
    """

    type: ClassVar[str] = "Barrier"

    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)


class GenerateCRSchedule(ExecutionStep):
    """Plan parallel cross-resonance groups for the candidate qubits."""

    type: ClassVar[str] = "GenerateCRSchedule"

    max_parallel_ops: int = Field(default=DEFAULT_MAX_PARALLEL_OPS, ge=1, le=100)
    inverse: bool = False


def _pair_rounds(value: Any) -> Any:
    if value is None:
        return None
    # Checked before any pair becomes a tuple: a set's order would set its direction, a
    # mapping would give its keys, and a string would split into its characters. Only the
    # checked lists are turned into tuples; anything else is left for the field to refuse.
    rounds = ordered_rounds(value, pairs=True)
    if not _listed(rounds):
        return rounds
    return [
        [tuple(pair) if _listed(pair) else pair for pair in round_] if _listed(round_) else round_
        for round_ in rounds
    ]


def _listed(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


class TwoQubit(ExecutionStep):
    """The given task calls, in order, on every candidate coupling.

    ``tasks`` is required. ``execution_mode="automatic"`` (the default) runs an earlier
    ``GenerateCRSchedule`` or groups the candidates itself, capped by ``max_parallel_ops``;
    ``"manual"`` runs the directed ``(control, target)`` pairs of ``rounds`` exactly as
    written (listing ``rounds`` alone selects it). ``step_id`` defaults to ``"two_qubit"``.

    Workflow Core V2 reads ``target_planner`` (such as ``"qubex-cr"``) with its
    ``target_planner_options``, ``batch`` (``None``: the backend decides; ``False``: no native
    batching), and ``targets_from`` (the step_id of an earlier ``TwoQubit`` whose planned
    couplings this step runs again); the V1 step runtime ignores them. ``scheduling_policy``
    orders the ready work, as on :class:`BringUp`, whatever planner chose the couplings.
    """

    type: ClassVar[str] = "TwoQubit"

    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    tasks: list[TaskCall] = Field(min_length=1)
    execution_mode: TwoQubitExecutionMode = "automatic"
    rounds: list[list[tuple[str, str]]] | None = None
    max_parallel_ops: int | None = Field(default=None, ge=1, le=100)
    continue_on_failure: bool = False
    target_planner: str | None = Field(default=None, pattern=PLUGIN_NAME_PATTERN)
    target_planner_options: dict[str, Any] | None = None
    scheduling_policy: str | None = Field(default=None, pattern=PLUGIN_NAME_PATTERN)
    batch: StrictBool | None = None
    targets_from: str | None = Field(default=None, pattern=STEP_ID_PATTERN)

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _normalize_rounds = field_validator("rounds", mode="before")(_pair_rounds)
    _manual = model_validator(mode="before")(_rounds_mean_manual)

    @model_validator(mode="after")
    def _rounds(self) -> TwoQubit:
        _check_pair_rounds(
            self.execution_mode, self.rounds, self.max_parallel_ops, self.step_id or self.type
        )
        _check_scheduling(self)
        return self


CalibrationStepDefinition = ExecutionStep
"""Earlier name of :class:`ExecutionStep`, kept for existing imports and ``isinstance`` checks."""

STEP_TYPES: dict[str, type[ExecutionStep]] = {
    cls.type: cls
    for cls in (
        ConfigureAll,
        BringUp,
        OneQubit,
        FilterByStatus,
        FilterByMetric,
        Barrier,
        GenerateCRSchedule,
        TwoQubit,
    )
}
"""Every built-in step definition by its spec ``type``."""

SPEC_V2_MIGRATION_URL = (
    "https://oqtopus-team.github.io/qdash/developer-guide/workflow/calibration-pipeline/"
    "#migrating-from-version-2"
)

_REMOVED_SPEC_V2_STEPS: dict[str, str] = {
    "OneQubitCheck": 'OneQubit(step_id="one_qubit_check", tasks=[...])',
    "OneQubitFineTune": 'OneQubit(step_id="one_qubit_fine_tune", tasks=[...])',
    "CustomOneQubit": "OneQubit(tasks=[...])",
    "TwoQubitCalibration": 'TwoQubit(step_id="two_qubit_calibration", tasks=[...])',
    "CustomTwoQubit": "TwoQubit(tasks=[...])",
}
"""Step classes of calibration spec version 2 and what replaces each in version 4."""


def removed_step_getattr(module_name: str, name: str) -> Any:
    """Resolve a missing attribute of a module that exports the built-in steps.

    A spec v2 step class raises ``ImportError`` rather than ``AttributeError``: for a missing
    name ``from module import name`` replaces an ``AttributeError`` with its own bare
    "cannot import name" message, which would hide the migration hint from the operator whose
    saved flow still imports it.
    """
    replacement = _REMOVED_SPEC_V2_STEPS.get(name)
    if replacement is None:
        raise AttributeError(f"module {module_name!r} has no attribute {name!r}")
    raise ImportError(
        f"{name} was removed in calibration spec v3 (QDash 1.12.0). "
        f"Use {replacement} from qdash.calibration instead. "
        "From QDash 1.12.0 saved flows are stored in MongoDB: update the flow that imports "
        f"{name} and save it again in QDash. Migration guide: {SPEC_V2_MIGRATION_URL}",
        name=module_name,
    )


if not TYPE_CHECKING:
    # Hidden from type checkers so a misspelled step name still fails static checks.

    def __getattr__(name: str) -> Any:
        return removed_step_getattr(__name__, name)
