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
from qdash.datamodel.calibration_pipeline.defaults import (
    BRINGUP_TASKS,
    CHECK_1Q_TASKS,
    FULL_1Q_TASKS_AFTER_CHECK,
    FULL_2Q_TASKS,
    calls_with_configure,
    configure_all_call,
)
from qdash.datamodel.calibration_pipeline.steps import (
    ConfigureAllStep,
    CustomTwoQubitStep,
    FilterByMetricStep,
    PipelineStep,
    TwoQubitCalibrationStep,
)
from qdash.datamodel.task_call import TaskCall  # noqa: TC001 - Pydantic field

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


# Keys every pipeline starts with, as in ``Pipeline._validate``.
INITIAL_CONTEXT_KEYS: frozenset[str] = frozenset({"candidate_qids", "candidate_couplings"})

ONE_QUBIT_CHECK_METRICS: tuple[str, ...] = ("t1_average", "t2_echo_average")
ONE_QUBIT_FINE_TUNE_METRICS: tuple[str, ...] = (
    "x90_fidelity",
    "rb_fidelity",
    "t1_average",
    "t2_echo_average",
    "one_qubit_gate_coherence_limit",
)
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
            type="OneQubitCheck",
            kind="calibration",
            name="one_qubit_check",
            description="Coarse one-qubit characterization.",
            provides=frozenset({"one_qubit_check", "candidate_qids"}),
            task_scope="qubit",
            default_tasks=tuple(CHECK_1Q_TASKS),
            one_qubit_result=True,
            step_metrics=ONE_QUBIT_CHECK_METRICS,
        ),
        StepCatalogEntry(
            type="OneQubitFineTune",
            kind="calibration",
            name="one_qubit_fine_tune",
            description="Fine one-qubit calibration and benchmarking.",
            provides=frozenset({"one_qubit_fine_tune", "candidate_qids"}),
            task_scope="qubit",
            default_tasks=tuple(FULL_1Q_TASKS_AFTER_CHECK),
            one_qubit_result=True,
            step_metrics=ONE_QUBIT_FINE_TUNE_METRICS,
        ),
        StepCatalogEntry(
            type="CustomOneQubit",
            kind="calibration",
            name="custom_one_qubit",
            description="Any sequence of qubit task calls on the current candidates.",
            provides=frozenset({"candidate_qids"}),  # plus its own step_name
            task_scope="qubit",
            one_qubit_result=True,
        ),
        StepCatalogEntry(
            type="FilterByStatus",
            kind="transform",
            name="filter_by_status",
            description="Keep the qubits whose referenced step or call succeeded.",
            requires=frozenset({"one_qubit_check", "one_qubit_fine_tune"}),
            provides=frozenset({"candidate_qids"}),
        ),
        StepCatalogEntry(
            type="FilterByMetric",
            kind="transform",
            name="filter_by_metric",
            description="Keep the qubits whose metric from the referenced step or call meets a "
            "threshold.",
            requires=frozenset({"one_qubit_check", "one_qubit_fine_tune"}),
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
            type="TwoQubitCalibration",
            kind="calibration",
            name="two_qubit_calibration",
            description="Full coupling calibration on the scheduled pairs.",
            requires=frozenset({"candidate_qids"}),
            provides=frozenset({"two_qubit", "candidate_couplings"}),
            task_scope="coupling",
            default_tasks=tuple(FULL_2Q_TASKS),
        ),
        StepCatalogEntry(
            type="CustomTwoQubit",
            kind="calibration",
            name="custom_two_qubit",
            description="Any sequence of coupling task calls on the candidate couplings.",
            requires=frozenset({"candidate_qids"}),
            provides=frozenset({"candidate_couplings"}),  # plus its own step_name
            task_scope="coupling",
        ),
    )
}


def step_name(step: PipelineStep) -> str:
    """The step's name in execution history: its step_id, step_name, or catalog name."""
    if isinstance(step, FilterByMetricStep):
        return f"filter_by_{step.metric}"
    own = getattr(step, "step_name", None) or getattr(step, "step_id", None)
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
    return list(calls_with_configure(calls, configure=bool(getattr(step, "configure", False))))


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
    if isinstance(step, CustomTwoQubitStep | TwoQubitCalibrationStep):
        return "coupling", manual_pair_rounds(step.rounds, step=name)
    return "qubit", manual_qubit_rounds(getattr(step, "rounds", None), step=name)


def step_continue_on_failure(step: PipelineStep) -> bool:
    """The step-level failure default its calls inherit."""
    return bool(getattr(step, "continue_on_failure", False))
