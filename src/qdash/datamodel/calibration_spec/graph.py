"""The logical workflow graph of a calibration spec.

A spec lists its steps in order; the graph states why that order matters. Each step is a
:class:`LogicalStepNode` identified by the same key its Execution records
(:func:`qdash.datamodel.step_record.step_keys`), with its calls and its barrier mode. Only
three kinds of step separate all the work before them from all the work after them: a step
that reconfigures the hardware (ConfigureAll, ``hardware_mode``), one that plans later
targets from the complete set of candidates (CR scheduling, ``planning``), and a Barrier
(``explicit``). Calibration steps and filters do not: a filter is a condition on each qubit
(:class:`StepCondition`), decided from that qubit's own result.

A :class:`ControlEdge` links consecutive steps, with the barrier mode that separates them as
its reason or ``order`` without one, and links the step a filter reads to that filter as
``conditional``. The graph is built from a validated spec alone, so the API and the worker
derive the same graph.
"""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from qdash.datamodel.calibration_spec.catalog import (
    STEP_CATALOG,
    CalibrationSpecStepKind,
    step_calls,
    step_continue_on_failure,
    step_id,
    step_name,
)
from qdash.datamodel.calibration_spec.chain import check_step_chain
from qdash.datamodel.calibration_spec.spec import step_chain_error, step_chain_item
from qdash.datamodel.calibration_spec.steps import FilterByMetricStep, FilterByStatusStep
from qdash.datamodel.step_record import step_keys

if TYPE_CHECKING:
    from qdash.datamodel.calibration_spec.spec import CalibrationSpec
    from qdash.datamodel.calibration_spec.steps import CalibrationSpecStep

BarrierMode = Literal["explicit", "planning", "hardware_mode", "none"]
"""How a step separates the steps before it from those after it."""

StepKind = CalibrationSpecStepKind
"""What a step does (see :data:`~qdash.datamodel.calibration_spec.CalibrationSpecStepKind`)."""

ControlEdgeReason = Literal[
    "order", "conditional", "explicit_barrier", "planning", "policy", "hardware_mode"
]
"""Why one step comes before another: ``conditional`` from the step a filter reads, ``order``
for the spec's order alone, which makes only the ops that share data wait. ``policy``, the
scheduling policies of the two differ, is never in the graph: only a run's segments show it."""

# Steps that leave the hardware in a new configuration, which every later step runs on.
_HARDWARE_MODE_STEP_TYPES = frozenset({"ConfigureAll"})
_BARRIER_MODES: dict[StepKind, BarrierMode] = {
    "calibration": "none",
    "filter": "none",
    "transform": "planning",
    "barrier": "explicit",
}


class StepCondition(BaseModel):
    """What a filter asks of each qubit: that every call of step ``source_key``, or the call
    ``source_call_id`` alone, succeeded and, with a ``metric``, measured at least ``threshold``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["status", "metric"]
    source_key: str
    source_call_id: str | None = None
    metric: str | None = None
    threshold: float | None = None


class LogicalStepNode(BaseModel):
    """One step of the spec: its 1-based ``index``, its Execution ``key``, and its calls, or,
    for a filter, its ``condition``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=1)
    key: str
    step_id: str | None
    name: str
    type: str
    kind: StepKind
    barrier_mode: BarrierMode
    call_ids: tuple[str, ...]
    task_names: tuple[str, ...]
    continue_on_failure: bool = False
    condition: StepCondition | None = None


class ControlEdge(BaseModel):
    """Step ``from_key`` runs before step ``to_key``, for ``reason``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_key: str
    to_key: str
    reason: ControlEdgeReason


class LogicalWorkflowGraph(BaseModel):
    """A spec's steps (``nodes``, in order) and the order constraints between them.

    ``digest`` is the spec's :meth:`~qdash.datamodel.calibration_spec.CalibrationSpec.plan_digest`,
    so the graph names the exact spec it was built from. No edge repeats.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None
    spec_version: int
    digest: str
    nodes: tuple[LogicalStepNode, ...]
    edges: tuple[ControlEdge, ...]


def build_logical_workflow_graph(spec: CalibrationSpec) -> LogicalWorkflowGraph:
    """The logical workflow graph of the validated ``spec`` (see the module docstring).

    Raises:
        ValueError: ``spec.steps`` no longer pass the step-chain check, as after a change
            made to them once the spec was validated; the message lists every problem.
    """
    steps = spec.steps
    check = check_step_chain([step_chain_item(step) for step in steps])
    if check.problems:
        raise ValueError("; ".join(step_chain_error(problem) for problem in check.problems))
    keys = step_keys([(step_name(step), step_id(step)) for step in steps])
    key_of = {
        own: key
        for step, key in zip(steps, keys, strict=True)
        if (own := step_id(step)) is not None
    }
    sources = {index: key_of[source] for index, source in check.sources.items()}
    nodes = tuple(
        _node(index, key, step, sources.get(index))
        for index, (key, step) in enumerate(zip(keys, steps, strict=True), 1)
    )
    edges: list[ControlEdge] = []
    for previous, node in pairwise(nodes):
        edges.append(
            ControlEdge(
                from_key=previous.key, to_key=node.key, reason=_order_reason(previous, node)
            )
        )
        if node.index in sources:
            edges.append(
                ControlEdge(from_key=sources[node.index], to_key=node.key, reason="conditional")
            )
    return LogicalWorkflowGraph(
        name=spec.name,
        spec_version=spec.spec_version,
        digest=spec.plan_digest(),
        nodes=nodes,
        edges=tuple(edges),
    )


def _order_reason(previous: LogicalStepNode, node: LogicalStepNode) -> ControlEdgeReason:
    """Why ``node`` follows ``previous``, the step right before it."""
    modes = {previous.barrier_mode, node.barrier_mode}
    if previous.barrier_mode == "hardware_mode":
        return "hardware_mode"
    if "explicit" in modes:
        return "explicit_barrier"
    return "planning" if "planning" in modes else "order"


def _condition(step: CalibrationSpecStep, source_key: str | None) -> StepCondition | None:
    """What ``step`` asks of each qubit, if it is a filter, reading the step ``source_key``."""
    if source_key is None or not isinstance(step, FilterByStatusStep | FilterByMetricStep):
        return None
    if isinstance(step, FilterByStatusStep):
        return StepCondition(kind="status", source_key=source_key, source_call_id=step.call_id)
    return StepCondition(
        kind="metric",
        source_key=source_key,
        source_call_id=step.call_id,
        metric=step.metric,
        threshold=step.threshold,
    )


def _node(
    index: int, key: str, step: CalibrationSpecStep, source_key: str | None
) -> LogicalStepNode:
    entry = STEP_CATALOG[step.type]
    calls = step_calls(step)
    hardware = step.type in _HARDWARE_MODE_STEP_TYPES
    return LogicalStepNode(
        index=index,
        key=key,
        step_id=step_id(step),
        name=step_name(step),
        type=step.type,
        kind=entry.kind,
        barrier_mode="hardware_mode" if hardware else _BARRIER_MODES[entry.kind],
        call_ids=tuple(call.resolved_call_id for call in calls),
        task_names=tuple(call.name for call in calls),
        continue_on_failure=step_continue_on_failure(step),
        condition=_condition(step, source_key),
    )
