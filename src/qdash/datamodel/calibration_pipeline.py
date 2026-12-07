"""Declarative calibration pipeline specification, version 3.

A pipeline spec is what an agent (or a user) writes to run a calibration
without authoring a Python flow: targets, an ordered list of steps, and the
settings of every task call. Every step maps onto one of the Step classes in
``qdash.workflow.service.steps``; the spec cannot reference anything else, so
the handshake between the API (which validates and dispatches) and the worker
(which builds the Step objects) is this module alone.

Steps list :class:`~qdash.datamodel.task_call.TaskCall` entries, so one step can
run the same task several times with different settings. Each calibration step
has a ``step_id`` unique within the pipeline and each call a ``call_id`` unique
within its step; filters reference them to select exactly one step or call.
Version 3 has one one-qubit step type, ``OneQubit``, and one two-qubit step type,
``TwoQubit``, each running exactly the calls it lists. Older specs are rejected
with a description of the changes (:func:`check_spec_version`); QDash does not
convert them.

The module stays free of workflow imports so the API process, which has no
Prefect runtime, can validate a spec. ``STEP_CATALOG`` therefore restates each
Step class's ``requires`` / ``provides``; ``tests/qdash/workflow`` asserts the
two agree.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema  # noqa: TC002 - pydantic resolves it at runtime

from qdash.common.manual_rounds import (
    PairRounds,
    QubitRounds,
    manual_pair_rounds,
    manual_qubit_rounds,
    pair_rounds_for_mode,
    qubit_rounds_for_mode,
)

# Runtime imports: Pydantic validates execution_mode against these Literals.
from qdash.datamodel.one_qubit_execution_mode import (  # noqa: TC001 - pydantic resolves them at runtime
    OneQubitExecutionMode,
    OneQubitStepExecutionMode,
)
from qdash.datamodel.task_call import (
    CALL_ID_PATTERN,
    TaskCall,
    TaskSettings,
    calls_json,
    normalize_calls,
    plan_digest,
)
from qdash.datamodel.two_qubit_execution_mode import (
    DEFAULT_MAX_PARALLEL_OPS,
    TwoQubitExecutionMode,
)

if TYPE_CHECKING:
    from pydantic.config import JsonDict

    from qdash.datamodel.task_settings import TaskParametersDict

SPEC_VERSION = 3
STEP_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"

# ---------------------------------------------------------------------------
# Default task calls
# ---------------------------------------------------------------------------
# These are the standard call sequences the workflow templates build on; a
# OneQubit or TwoQubit step lists the calls it runs, often one of these lists.
# ``qdash.workflow.service.tasks`` re-exports them; keep the single copy here so
# both the worker and the API resolve a step's effective calls identically.

BRINGUP_TASKS: list[TaskCall] = [
    TaskCall(name="CheckResonatorSpectroscopy"),  # MUX-level: estimates readout_frequency
    TaskCall(name="CheckQubitSpectroscopy"),  # coarse_qubit_frequency, coarse_control_amplitude
    TaskCall(name="CheckControlAmplitude"),  # Refine coarse_control_amplitude from the seed
    TaskCall(name="CheckAdaptiveChevron"),
]

# Coarse one-qubit calibration: Rabi, then the HPI and PI pulses. DRAG pulses
# and coherence checks are a separate step so a pipeline can filter first.
CHECK_1Q_TASKS: list[TaskCall] = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CreatePIPulse"),
]

FULL_1Q_TASKS_AFTER_CHECK: list[TaskCall] = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CheckHPIPulse"),
    TaskCall(name="CreatePIPulse"),
    TaskCall(name="CheckPIPulse"),
    TaskCall(name="CreateDRAGHPIPulse"),
    TaskCall(name="CheckDRAGHPIPulse"),
    TaskCall(name="CreateDRAGPIPulse"),
    TaskCall(name="CheckDRAGPIPulse"),
    TaskCall(name="ReadoutClassification"),
    TaskCall(name="CheckT1Average"),
    TaskCall(name="CheckT2EchoAverage"),
    TaskCall(name="Check1QGateCoherenceLimit"),
    TaskCall(name="RandomizedBenchmarking"),
    TaskCall(name="X90InterleavedRandomizedBenchmarking"),
]

# The check pass and the full pass both run Rabi and the HPI/PI pulse creation,
# so one list holding both names every occurrence of those tasks.
_REPEATED_IN_FULL_1Q = {
    "CheckRabi": ("rabi_check", "rabi"),
    "CreateHPIPulse": ("hpi_pulse_check", "hpi_pulse"),
    "CreatePIPulse": ("pi_pulse_check", "pi_pulse"),
}
FULL_1Q_TASKS: list[TaskCall] = [
    *(
        TaskCall(name=call.name, call_id=_REPEATED_IN_FULL_1Q[call.name][0])
        for call in CHECK_1Q_TASKS
    ),
    *(
        TaskCall(name=call.name, call_id=_REPEATED_IN_FULL_1Q[call.name][1])
        if call.name in _REPEATED_IN_FULL_1Q
        else call
        for call in FULL_1Q_TASKS_AFTER_CHECK
    ),
]

FULL_2Q_TASKS: list[TaskCall] = [
    TaskCall(name="CheckCrossResonance"),
    TaskCall(name="CreateZX90"),
    TaskCall(name="CheckZX90"),
    TaskCall(name="CheckBellState"),
    TaskCall(name="CheckBellStateTomography"),
    TaskCall(name="Check2QGateCoherenceLimit"),
    TaskCall(name="ZX90InterleavedRandomizedBenchmarking"),
]

CONFIGURE_ALL_CALL = TaskCall(name="ConfigureAll")


def configure_all_call(call: TaskCall | None) -> TaskCall:
    """The single call a ConfigureAll step runs, with its call_id filled in.

    ``None`` means the default call without settings of its own. An explicit call
    must name the ConfigureAll task; its ``run.mux_ids`` is replaced at run time
    by the step's MUXes, which come from the step's ``mux_ids`` or its targets.
    """
    chosen = CONFIGURE_ALL_CALL if call is None else call
    if chosen.name != CONFIGURE_ALL_CALL.name:
        raise ValueError(
            f"a ConfigureAll step's call must name {CONFIGURE_ALL_CALL.name}, got {chosen.name!r}"
        )
    return chosen.model_copy(update={"call_id": chosen.resolved_call_id})


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------

QubitIdPair = Annotated[list[str], Field(min_length=2, max_length=2)]


class PipelineTargets(BaseModel):
    """Which qubits or couplings the pipeline starts from.

    Set exactly one of qids, mux_ids and pairs to a nonempty list without duplicates.
    exclude_qids may be nonempty only with mux_ids.
    """

    model_config = ConfigDict(extra="forbid")

    qids: list[str] | None = Field(
        default=None,
        description=(
            'Qubit ids as QDash lists them, e.g. ["0", "1"]. Set exactly one of qids, '
            "mux_ids and pairs, as a nonempty list without duplicates."
        ),
    )
    mux_ids: list[int] | None = Field(
        default=None,
        description=(
            "MUX ids; every qubit of each MUX is a target. Set exactly one of qids, "
            "mux_ids and pairs, as a nonempty list without duplicates."
        ),
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    pairs: list[QubitIdPair] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            'Directed coupling pairs [control, target], e.g. [["0", "1"], ["4", "5"]]; '
            "the candidate qubits are their qubits and the candidate couplings the pairs, "
            "in that direction. Set exactly one of qids, mux_ids and pairs."
        ),
    )
    # A plain default, unlike default_factory, appears in the JSON schema, so generated
    # clients treat the field as optional rather than nullable.
    exclude_qids: list[str] = Field(
        default=[],
        description="Qubits to leave out of the MUX targets. Must be empty with qids or pairs.",
    )

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> PipelineTargets:
        kinds = [bool(self.qids), bool(self.mux_ids), bool(self.pairs)]
        if kinds.count(True) != 1:
            raise ValueError(
                "targets need exactly one of qids, mux_ids or pairs, and it must not be empty"
            )
        if (self.mux_ids is None or len(self.mux_ids) == 0) and self.exclude_qids:
            raise ValueError("exclude_qids only applies to mux_ids targets")
        if self.qids is not None and len(set(self.qids)) != len(self.qids):
            raise ValueError("qids contains duplicates")
        if self.mux_ids is not None and len(set(self.mux_ids)) != len(self.mux_ids):
            raise ValueError("mux_ids contains duplicates")
        if self.pairs is not None:
            directed = [(control, target) for control, target in self.pairs]
            if len(set(directed)) != len(directed):
                raise ValueError("pairs contains duplicates")
            for control, target in directed:
                if control == target:
                    raise ValueError(f"pair [{control!r}, {target!r}] couples a qubit with itself")
        return self

    def pair_qids(self) -> list[str]:
        """The qubits of ``pairs``, sorted as ``CouplingTargets`` sorts them; empty without pairs."""
        return sorted({qid for pair in self.pairs or [] for qid in pair})


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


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
    qubit_rounds_for_mode(step.execution_mode, step.rounds, step=step_name(step))
    return step


def _check_pair_rounds(step: Any) -> Any:
    pair_rounds_for_mode(
        step.execution_mode, step.rounds, step.max_parallel_ops, step=step_name(step)
    )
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


class OneQubitStep(_StepBase):
    """The listed qubit task calls, in order, on every candidate qubit.

    The first one-qubit step runs on the pipeline targets. After a filter or an earlier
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

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _check_rounds = model_validator(mode="after")(_check_qubit_rounds)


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
    """Keep only the qubits whose referenced step or call succeeded."""

    type: Literal["FilterByStatus"]


class FilterByMetricStep(_FilterReference):
    """Keep only the qubits whose metric from the referenced step or call meets the threshold."""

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

    _normalize_tasks = field_validator("tasks", mode="before")(_calls)
    _check_rounds = model_validator(mode="after")(_check_pair_rounds)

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


PipelineStep = Annotated[
    ConfigureAllStep
    | BringUpStep
    | OneQubitStep
    | FilterByStatusStep
    | FilterByMetricStep
    | GenerateCRScheduleStep
    | TwoQubitStep,
    Field(discriminator="type"),
]

TaskScope = Literal["qubit", "coupling"]
PipelineStepKind = Literal["calibration", "transform"]
"""Whether a step runs hardware (calibration) or only filters its targets (transform)."""


class StepCatalogEntry(BaseModel):
    """What the validator knows about one step type without importing it."""

    model_config = ConfigDict(frozen=True)

    type: str
    kind: PipelineStepKind
    description: str
    name: str = Field(description="Default step name, and step_id when none is set.")
    requires: frozenset[str] = frozenset()
    provides: frozenset[str] = frozenset()
    task_scope: TaskScope | None = Field(
        default=None, description="task_type its tasks must have; None for steps without tasks."
    )
    default_tasks: tuple[TaskCall, ...] = ()
    one_qubit_result: bool = Field(
        default=False, description="Whether filters can read this step's per-qubit result."
    )
    step_metrics: tuple[str, ...] = Field(
        default=(), description="Metrics the step derives per qubit, for FilterByMetric."
    )


# Keys every pipeline starts with, as in ``StepSequence._validate``.
INITIAL_CONTEXT_KEYS: frozenset[str] = frozenset({"candidate_qids", "candidate_couplings"})

BRINGUP_METRICS: tuple[str, ...] = (
    "readout_frequency",
    "readout_amplitude",
    "coarse_qubit_frequency",
    "qubit_frequency",
)

STEP_CATALOG: dict[str, StepCatalogEntry] = {
    entry.type: entry
    for entry in (
        StepCatalogEntry(
            type="ConfigureAll",
            kind="calibration",
            name="configure_all",
            description="Configure every box of the targeted MUXes once.",
            provides=frozenset({"configure_all"}),
        ),
        StepCatalogEntry(
            type="BringUp",
            kind="calibration",
            name="bringup",
            description="Initial characterization: spectroscopy and chevron per MUX and qubit.",
            provides=frozenset({"bringup"}),
            task_scope="qubit",
            default_tasks=tuple(BRINGUP_TASKS),
            one_qubit_result=True,
            step_metrics=BRINGUP_METRICS,
        ),
        StepCatalogEntry(
            type="OneQubit",
            kind="calibration",
            name="one_qubit",
            description="The listed qubit task calls on the current candidate qubits.",
            provides=frozenset({"candidate_qids"}),  # plus its own step_id
            task_scope="qubit",
            one_qubit_result=True,
        ),
        StepCatalogEntry(
            type="FilterByStatus",
            kind="transform",
            name="filter_by_status",
            description="Keep the qubits whose referenced step or call succeeded.",
            provides=frozenset({"candidate_qids"}),
        ),
        StepCatalogEntry(
            type="FilterByMetric",
            kind="transform",
            name="filter_by_metric",
            description="Keep the qubits whose metric from the referenced step or call meets a "
            "threshold.",
            provides=frozenset({"candidate_qids"}),
        ),
        StepCatalogEntry(
            type="GenerateCRSchedule",
            kind="transform",
            name="generate_cr_schedule",
            description="Plan parallel cross-resonance groups for the candidate qubits.",
            requires=frozenset({"candidate_qids"}),
            provides=frozenset({"candidate_couplings"}),
        ),
        StepCatalogEntry(
            type="TwoQubit",
            kind="calibration",
            name="two_qubit",
            description="The listed coupling task calls on the candidate couplings.",
            requires=frozenset({"candidate_qids"}),
            provides=frozenset({"candidate_couplings"}),  # plus its own step_id
            task_scope="coupling",
        ),
    )
}


def step_name(step: PipelineStep) -> str:
    """The step's name in execution history: its step_id, or its catalog name."""
    if isinstance(step, FilterByMetricStep):
        return f"filter_by_{step.metric}"
    own = getattr(step, "step_id", None)
    return str(own) if own else STEP_CATALOG[step.type].name


def step_id(step: PipelineStep) -> str | None:
    """The plan-scoped identifier of a calibration step; None for transforms."""
    if STEP_CATALOG[step.type].kind != "calibration":
        return None
    return step_name(step)


def step_calls(step: PipelineStep) -> list[TaskCall]:
    """The calls a step will run on every target, with call ids filled in."""
    if isinstance(step, ConfigureAllStep):
        return [configure_all_call(step.call)]
    entry = STEP_CATALOG[step.type]
    if entry.task_scope is None:
        return []
    own = getattr(step, "tasks", None)
    calls = list(own) if own is not None else list(entry.default_tasks)
    return list(normalize_calls(calls))


def step_tasks(step: PipelineStep) -> list[str]:
    """Task names a step runs, in call order and with repeats."""
    return [call.name for call in step_calls(step)]


def step_provides(step: PipelineStep) -> frozenset[str]:
    """Context keys the step makes available, including its own step_id."""
    provided = set(STEP_CATALOG[step.type].provides)
    own_id = step_id(step)
    if own_id is not None and own_id != "":
        provided.add(own_id)
    return frozenset(provided)


def step_manual_rounds(
    step: PipelineStep,
) -> tuple[Literal["qubit"], QubitRounds] | tuple[Literal["coupling"], PairRounds] | None:
    """The parsed rounds of a manual step with its task scope; None for other steps."""
    if getattr(step, "execution_mode", None) != "manual":
        return None
    name = step_name(step)
    if isinstance(step, TwoQubitStep):
        return "coupling", manual_pair_rounds(step.rounds, step=name)
    return "qubit", manual_qubit_rounds(getattr(step, "rounds", None), step=name)


def step_continue_on_failure(step: PipelineStep) -> bool:
    """The step-level failure default its calls inherit."""
    return bool(getattr(step, "continue_on_failure", False))


# ---------------------------------------------------------------------------
# Spec
# ---------------------------------------------------------------------------


_RUN_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"


def _without_default(schema: JsonDict) -> None:
    """Leave the ``None`` default of an optional field out of its JSON schema."""
    schema.pop("default", None)


class CalibrationPipelineSpec(BaseModel):
    """A complete, runnable calibration pipeline."""

    model_config = ConfigDict(extra="forbid")

    spec_version: Literal[3] = Field(
        description=(
            "Spec format version. Older versions are rejected with a description of the "
            "changes; QDash does not convert them."
        ),
    )
    # Optional and omitted from dumps when unset: an unnamed run names each step's
    # execution after the step alone, while a given name prefixes them. The schema
    # shows an optional string, not a nullable one with a default.
    name: Annotated[str, StringConstraints(pattern=_RUN_NAME_PATTERN)] | SkipJsonSchema[None] = (
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Optional display name of the run. Each step's execution is named "
                "<name>_<step name> when given, and after the step alone when omitted."
            ),
            json_schema_extra=_without_default,
        )
    )
    targets: PipelineTargets
    steps: list[PipelineStep] = Field(min_length=1, max_length=32)
    # Deprecated in the schema only: pydantic's ``deprecated=`` would also warn on
    # every attribute read inside QDash. Validation reports it through
    # pipeline_warnings instead.
    # Plain defaults, unlike default_factory, appear in the JSON schema, so generated clients
    # treat these fields as optional rather than nullable.
    task_parameters: dict[str, TaskSettings] = Field(
        default={},
        description=(
            "Deprecated: set run, input and update_calibration_parameters on each "
            "task call instead. Common per-task defaults keyed by task name; every "
            "call of the task starts from them and a call's own settings take "
            "precedence. Still accepted and applied."
        ),
        json_schema_extra={"deprecated": True},
    )
    default_run_parameters: dict[str, Any] = Field(
        default={},
        description="Run parameters applied to every task, e.g. shots or interval.",
    )
    tags: list[str] = Field(default=[], max_length=16)

    @model_validator(mode="before")
    @classmethod
    def _current_version(cls, data: Any) -> Any:
        """Reject an older spec with the changes it needs, before field validation."""
        if isinstance(data, Mapping):
            problems = legacy_spec_problems(data)
            if problems:
                raise ValueError(str(UnsupportedPipelineSpecError(problems)))
        return data

    @model_validator(mode="after")
    def _structure(self) -> CalibrationPipelineSpec:
        errors = validate_step_chain(self.steps)
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def all_calls(self) -> list[tuple[PipelineStep, TaskCall]]:
        """Every (step, call) the pipeline runs per target, in order."""
        return [(step, call) for step in self.steps for call in step_calls(step)]

    def all_tasks(self) -> list[str]:
        """Every task name the pipeline runs, in order, with repeats."""
        return [call.name for _, call in self.all_calls()]

    def canonical_task_parameters(self) -> TaskParametersDict:
        """``task_parameters`` in the canonical entry form the worker merges."""
        return {name: settings.settings() for name, settings in self.task_parameters.items()}

    def plan(self) -> dict[str, Any]:
        """The validated plan: step ids, types and resolved calls, for history."""
        return {
            "spec_version": SPEC_VERSION,
            "name": self.name,
            "steps": [
                {
                    "index": index,
                    "step_id": step_id(step),
                    "name": step_name(step),
                    "type": step.type,
                    "kind": STEP_CATALOG[step.type].kind,
                    "calls": calls_json(step_calls(step)),
                }
                for index, step in enumerate(self.steps, start=1)
            ],
        }

    def plan_digest(self) -> str:
        """A stable version identifier of the full spec, as validated."""
        return plan_digest(self.model_dump(mode="json"))


# Output parameters that replace the step-level metrics the removed one-qubit steps
# derived: metric -> (task whose call produces it, output parameter of that call).
FORMER_ONE_QUBIT_METRICS: dict[str, tuple[str, str]] = {
    "x90_fidelity": ("X90InterleavedRandomizedBenchmarking", "x90_gate_fidelity"),
    "rb_fidelity": ("RandomizedBenchmarking", "fidelity"),
    "t1_average": ("CheckT1Average", "t1_average"),
    "t2_echo_average": ("CheckT2EchoAverage", "t2_echo_average"),
    "one_qubit_gate_coherence_limit": (
        "Check1QGateCoherenceLimit",
        "one_qubit_gate_coherence_limit",
    ),
}


def _metric_hint(metric: str) -> str:
    former = FORMER_ONE_QUBIT_METRICS.get(metric)
    if former is None:
        return 'e.g. call_id "X90InterleavedRandomizedBenchmarking" with metric "x90_gate_fidelity"'
    task, parameter = former
    return f"e.g. call_id {task!r} with metric {parameter!r}"


def _reference_errors(
    index: int,
    step: FilterByStatusStep | FilterByMetricStep,
    earlier: Mapping[str, PipelineStep],
    latest_one_qubit: str | None,
) -> list[str]:
    """Problems with the step or call a filter reads; empty when it resolves."""
    label = f"step {index} ({step.type})"
    if step.step is None:
        if latest_one_qubit is None:
            return [
                f"{label} reads the latest earlier OneQubit or BringUp step, but none runs "
                "before it; add one before the filter or set step"
            ]
        source_id = latest_one_qubit
        source = f"the latest earlier one-qubit step {source_id!r}"
    else:
        source_id = step.step
        source = f"step {source_id!r}"
    target = earlier.get(source_id)
    if target is None:
        known = ", ".join(sorted(earlier)) or "none"
        return [f"{label} references step {source_id!r}, which is not an earlier step ({known})"]
    entry = STEP_CATALOG[target.type]
    if not entry.one_qubit_result:
        return [f"{label} references step {source_id!r}, a {target.type} without qubit results"]
    if step.call_id is not None:
        call_ids = [call.resolved_call_id for call in step_calls(target)]
        if step.call_id not in call_ids:
            return [
                f"{label} references call {step.call_id!r}, which {source} does not "
                f"run ({', '.join(call_ids)})"
            ]
        return []
    if isinstance(step, FilterByMetricStep) and step.metric not in entry.step_metrics:
        derived = ", ".join(entry.step_metrics) or "none"
        return [
            f"{label} reads metric {step.metric!r} from {source}, a {target.type} whose "
            f"step-level metrics are {derived}; set call_id to read an output parameter of "
            f"one of its calls, {_metric_hint(step.metric)}"
        ]
    return []


def validate_step_chain(steps: Sequence[PipelineStep]) -> list[str]:
    """Check step order the way ``StepSequence._validate`` does, plus identity rules.

    A filter reads the step it names, or the latest OneQubit or BringUp step before it,
    so that step must run earlier, and a referenced call must be one of its calls.
    Calibration step ids must be unique. Returns human-readable problems; empty means
    sound.
    """
    errors: list[str] = []
    available: set[str] = set(INITIAL_CONTEXT_KEYS)
    seen_ids: dict[str, int] = {}
    earlier: dict[str, PipelineStep] = {}
    latest_one_qubit: str | None = None
    for index, step in enumerate(steps, start=1):
        entry = STEP_CATALOG[step.type]
        if isinstance(step, FilterByStatusStep | FilterByMetricStep):
            errors.extend(_reference_errors(index, step, earlier, latest_one_qubit))
        elif entry.requires and not (entry.requires & available):
            wanted = " or ".join(sorted(entry.requires))
            errors.append(
                f"step {index} ({step.type}) needs {wanted} from an earlier step, "
                f"but only {', '.join(sorted(available))} are available"
            )
        own_id = step_id(step)
        if own_id is not None and own_id != "":
            if own_id in seen_ids:
                errors.append(
                    f"step {index} ({step.type}) reuses step_id {own_id!r} of step "
                    f"{seen_ids[own_id]}; set a unique step_id on repeated steps"
                )
            else:
                seen_ids[own_id] = index
                earlier[own_id] = step
                if entry.one_qubit_result:
                    latest_one_qubit = own_id
        available |= step_provides(step)
    return errors


def pipeline_warnings(spec: CalibrationPipelineSpec) -> list[tuple[str, str]]:
    """Valid but probably unintended or deprecated choices, as (path, message) pairs.

    A non-empty ``task_parameters`` is deprecated in favor of settings on each call.

    A ``run.mux_ids`` for ConfigureAll, on a step's call or in ``task_parameters``,
    is replaced by the step's MUXes at run time, so it has no effect.
    """
    found: list[tuple[str, str]] = []
    if spec.task_parameters:
        found.append(
            (
                "task_parameters",
                "task_parameters is deprecated; it still applies, but set run, input and "
                "update_calibration_parameters on each call of "
                f"{', '.join(sorted(spec.task_parameters))} instead "
                "(default_run_parameters for run values every task shares)",
            )
        )
    found.extend(_ignored_mux_ids_warnings(spec))
    return found


def _ignored_mux_ids_warnings(spec: CalibrationPipelineSpec) -> list[tuple[str, str]]:
    """Warnings for ConfigureAll ``run.mux_ids`` values that the step replaces."""
    message = (
        "ConfigureAll runs on the step's mux_ids, or the targets' MUXes when unset, "
        "and replaces this value; set mux_ids on the ConfigureAll step instead"
    )
    found: list[tuple[str, str]] = []
    defaults = spec.task_parameters.get(CONFIGURE_ALL_CALL.name)
    has_configure_all = any(isinstance(step, ConfigureAllStep) for step in spec.steps)
    if has_configure_all and defaults is not None and "mux_ids" in (defaults.run or {}):
        found.append((f"task_parameters.{CONFIGURE_ALL_CALL.name}.run.mux_ids", message))
    return found + [
        (f"steps[{index}].call.run.mux_ids", message)
        for index, step in enumerate(spec.steps)
        if isinstance(step, ConfigureAllStep) and "mux_ids" in ((step.call and step.call.run) or {})
    ]


def pipeline_spec_json_schema() -> dict[str, Any]:
    """JSON schema of the spec, for tool definitions and the catalog endpoint."""
    return CalibrationPipelineSpec.model_json_schema()


# ---------------------------------------------------------------------------
# Older spec versions
# ---------------------------------------------------------------------------

# Step types removed in version 3, with their replacement and, for steps that had a
# default task list, that list and the step_id the step had by default.
_REMOVED_STEP_TYPES: dict[str, tuple[str, str | None, tuple[TaskCall, ...]]] = {
    "OneQubitCheck": ("OneQubit", "one_qubit_check", tuple(CHECK_1Q_TASKS)),
    "OneQubitFineTune": ("OneQubit", "one_qubit_fine_tune", tuple(FULL_1Q_TASKS_AFTER_CHECK)),
    "CustomOneQubit": ("OneQubit", None, ()),
    "TwoQubitCalibration": ("TwoQubit", "two_qubit_calibration", tuple(FULL_2Q_TASKS)),
    "CustomTwoQubit": ("TwoQubit", None, ()),
}
REMOVED_STEP_TYPES: frozenset[str] = frozenset(_REMOVED_STEP_TYPES)
"""Step types of earlier spec versions that version 3 rejects."""

SPEC_V3_CHANGES = (
    "Pipeline spec version 3 replaces OneQubitCheck, OneQubitFineTune and CustomOneQubit "
    "with OneQubit, and TwoQubitCalibration and CustomTwoQubit with TwoQubit. A OneQubit or "
    "TwoQubit step runs exactly the tasks it lists, so list them (the former defaults are "
    "CHECK_1Q_TASKS, FULL_1Q_TASKS_AFTER_CHECK and FULL_2Q_TASKS), and name it with step_id, "
    'which replaces step_name. Replace configure=true with a {"name": "Configure"} call '
    "first in tasks. OneQubit derives no step-level metrics: a FilterByMetric that read one "
    "sets call_id and an output parameter of that call, e.g. call_id "
    '"X90InterleavedRandomizedBenchmarking" with metric "x90_gate_fidelity". A filter '
    "without step reads the latest earlier OneQubit or BringUp step. Set spec_version to "
    f"{SPEC_VERSION} and resubmit; QDash does not convert older specs."
)


class UnsupportedPipelineSpecError(ValueError):
    """A spec of an earlier version, or one using step types that version 3 removed.

    ``problems`` holds ``(path, message)`` pairs; the message of the error also
    describes every change version 3 made, since QDash does not convert specs.
    """

    def __init__(self, problems: list[tuple[str, str]]) -> None:
        self.problems = problems
        details = "; ".join(f"{path}: {message}" for path, message in problems)
        super().__init__(f"{details}. {SPEC_V3_CHANGES}")


def _removed_step_problem(step_type: str, step: Mapping[str, Any]) -> str:
    replacement, default_id, default_tasks = _REMOVED_STEP_TYPES[step_type]
    changes = [f"replace type {step_type!r} with {replacement!r}"]
    if "step_name" in step:
        changes.append(f"rename step_name to step_id ({step['step_name']!r})")
    elif default_id is not None and "step_id" not in step:
        changes.append(f"set step_id {default_id!r} if a filter or reader refers to it")
    if "tasks" not in step and default_tasks:
        names = ", ".join(call.name for call in default_tasks)
        changes.append(f"list its former default tasks ({names})")
    if step.get("configure") is True:
        changes.append('replace configure=true with a {"name": "Configure"} call first in tasks')
    elif "configure" in step:
        changes.append("remove configure")
    return f"step type {step_type!r} was removed in spec_version 3; " + ", ".join(changes)


def legacy_spec_problems(spec: Mapping[str, Any]) -> list[tuple[str, str]]:
    """What keeps an older spec from being a version 3 spec, as (path, message) pairs.

    Empty for a spec that states version 3 and uses no removed step type; such a spec
    may still be invalid for other reasons, which validation reports.
    """
    problems: list[tuple[str, str]] = []
    version = spec.get("spec_version", 1)
    if version != SPEC_VERSION:
        problems.append(
            (
                "spec_version",
                f"spec_version {version!r} is no longer accepted; this QDash reads "
                f"spec_version {SPEC_VERSION}",
            )
        )
    steps = spec.get("steps")
    if not isinstance(steps, list):
        return problems
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            continue
        where = f"steps[{index}]"
        # Values that are not strings are left to field validation to report.
        step_type, metric = step.get("type"), step.get("metric")
        if not isinstance(step_type, str):
            continue
        if step_type in _REMOVED_STEP_TYPES:
            problems.append((where, _removed_step_problem(step_type, step)))
        elif (
            step_type == "FilterByMetric"
            and "call_id" not in step
            and isinstance(metric, str)
            and metric in FORMER_ONE_QUBIT_METRICS
            and version != SPEC_VERSION
        ):
            problems.append(
                (
                    where,
                    f"metric {metric!r} was a step-level metric of a removed one-qubit "
                    f"step; set call_id and an output parameter, {_metric_hint(metric)}",
                )
            )
    return problems


def check_spec_version(spec: Mapping[str, Any]) -> None:
    """Raise :class:`UnsupportedPipelineSpecError` for a spec QDash no longer reads.

    Older specs are not converted; the error names each change the spec needs.
    """
    if problems := legacy_spec_problems(spec):
        raise UnsupportedPipelineSpecError(problems)
