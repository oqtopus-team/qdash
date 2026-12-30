"""Step catalog and helpers that resolve a step's name, calls, and context keys."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from qdash.common.manual_rounds import (
    PairRounds,
    QubitRounds,
    manual_pair_rounds,
    manual_qubit_rounds,
)
from qdash.datamodel.calibration_spec.defaults import BRINGUP_TASKS, configure_all_call
from qdash.datamodel.calibration_spec.steps import (
    CalibrationSpecStep,
    ConfigureAllStep,
    FilterByMetricStep,
    TwoQubitStep,
)
from qdash.datamodel.task_call import TaskCall, normalize_calls

TaskScope = Literal["qubit", "coupling"]
CalibrationSpecStepKind = Literal["calibration", "transform"]
"""Whether a step runs hardware (calibration) or only filters its targets (transform)."""


class StepCatalogEntry(BaseModel):
    """What the validator knows about one step type without importing it."""

    model_config = ConfigDict(frozen=True)

    type: str
    kind: CalibrationSpecStepKind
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


# Keys every run starts with, as in ``StepSequence._validate``.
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


def step_name(step: CalibrationSpecStep) -> str:
    """The step's name in execution history: its step_id, or its catalog name."""
    if isinstance(step, FilterByMetricStep):
        return f"filter_by_{step.metric}"
    own = getattr(step, "step_id", None)
    # An explicit step_id is kept as given, even "", so validation rejects it as the
    # worker's step sequence does, instead of falling back to the default name.
    return STEP_CATALOG[step.type].name if own is None else str(own)


def step_id(step: CalibrationSpecStep) -> str | None:
    """The plan-scoped identifier of a calibration step; None for transforms."""
    if STEP_CATALOG[step.type].kind != "calibration":
        return None
    return step_name(step)


def step_calls(step: CalibrationSpecStep) -> list[TaskCall]:
    """The calls a step will run on every target, with call ids filled in."""
    if isinstance(step, ConfigureAllStep):
        return [configure_all_call(step.call)]
    entry = STEP_CATALOG[step.type]
    if entry.task_scope is None:
        return []
    own = getattr(step, "tasks", None)
    calls = list(own) if own is not None else list(entry.default_tasks)
    return list(normalize_calls(calls))


def step_tasks(step: CalibrationSpecStep) -> list[str]:
    """Task names a step runs, in call order and with repeats."""
    return [call.name for call in step_calls(step)]


def step_provides(step: CalibrationSpecStep) -> frozenset[str]:
    """Context keys the step makes available, including its own step_id."""
    provided = set(STEP_CATALOG[step.type].provides)
    own_id = step_id(step)
    if own_id is not None and own_id != "":
        provided.add(own_id)
    return frozenset(provided)


def step_manual_rounds(
    step: CalibrationSpecStep,
) -> tuple[Literal["qubit"], QubitRounds] | tuple[Literal["coupling"], PairRounds] | None:
    """The parsed rounds of a manual step with its task scope; None for other steps."""
    if getattr(step, "execution_mode", None) != "manual":
        return None
    name = step_name(step)
    if isinstance(step, TwoQubitStep):
        return "coupling", manual_pair_rounds(step.rounds, step=name)
    return "qubit", manual_qubit_rounds(getattr(step, "rounds", None), step=name)


def step_continue_on_failure(step: CalibrationSpecStep) -> bool:
    """The step-level failure default its calls inherit."""
    return bool(getattr(step, "continue_on_failure", False))
