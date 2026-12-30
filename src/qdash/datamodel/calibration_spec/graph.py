"""The logical workflow graph of a calibration spec.

A spec lists its steps in order; the graph states why that order matters. Each step is a
:class:`LogicalStepNode` identified by the same key its Execution records
(:func:`qdash.datamodel.step_record.step_keys`), with its calls and its barrier mode: a
step that reconfigures the hardware (ConfigureAll) is a hardware-mode barrier, a step
that only rewrites the candidate targets (filters, CR scheduling) is a transform barrier,
and a calibration step is no barrier. A :class:`ControlEdge` links consecutive steps, as
``hardware_mode`` after a hardware-mode barrier and ``order`` otherwise, and links the
step a filter reads to that filter as ``transform_input``.

The graph is built from a validated spec alone, so the API and the worker derive the same
graph. ``StepKind`` ``"barrier"`` and the ``"explicit"`` barrier mode, with
``"explicit_barrier"`` edges, are reserved for an explicit barrier step, which no spec
step type is yet.
"""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from qdash.datamodel.calibration_spec.catalog import (
    STEP_CATALOG,
    step_calls,
    step_continue_on_failure,
    step_id,
    step_name,
)
from qdash.datamodel.calibration_spec.chain import check_step_chain
from qdash.datamodel.calibration_spec.spec import step_chain_error, step_chain_item
from qdash.datamodel.step_record import step_keys

if TYPE_CHECKING:
    from qdash.datamodel.calibration_spec.spec import CalibrationSpec
    from qdash.datamodel.calibration_spec.steps import CalibrationSpecStep

BarrierMode = Literal["explicit", "transform", "hardware_mode", "none"]
"""How a step separates the steps before it from those after it."""

StepKind = Literal["calibration", "transform", "barrier"]
"""Whether a step runs hardware, only rewrites its targets, or only separates steps."""

ControlEdgeReason = Literal["order", "transform_input", "explicit_barrier", "hardware_mode"]
"""Why one step must run before another."""

# Steps that leave the hardware in a new configuration, which every later step runs on.
_HARDWARE_MODE_STEP_TYPES = frozenset({"ConfigureAll"})


class LogicalStepNode(BaseModel):
    """One step of the spec: its 1-based ``index``, its Execution ``key``, and its calls."""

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
    nodes = tuple(
        _node(index, key, step)
        for index, (key, step) in enumerate(zip(keys, steps, strict=True), 1)
    )
    key_of = {node.step_id: node.key for node in nodes if node.step_id is not None}
    sources = check.sources
    edges: list[ControlEdge] = []
    for previous, node in pairwise(nodes):
        reason = "hardware_mode" if previous.barrier_mode == "hardware_mode" else "order"
        edges.append(ControlEdge(from_key=previous.key, to_key=node.key, reason=reason))
        if node.index in sources:
            edge = ControlEdge(
                from_key=key_of[sources[node.index]], to_key=node.key, reason="transform_input"
            )
            if edge not in edges:
                edges.append(edge)
    return LogicalWorkflowGraph(
        name=spec.name,
        spec_version=spec.spec_version,
        digest=spec.plan_digest(),
        nodes=nodes,
        edges=tuple(edges),
    )


def _node(index: int, key: str, step: CalibrationSpecStep) -> LogicalStepNode:
    entry = STEP_CATALOG[step.type]
    calls = step_calls(step)
    if step.type in _HARDWARE_MODE_STEP_TYPES:
        barrier: BarrierMode = "hardware_mode"
    elif entry.kind == "transform":
        barrier = "transform"
    else:
        barrier = "none"
    return LogicalStepNode(
        index=index,
        key=key,
        step_id=step_id(step),
        name=step_name(step),
        type=step.type,
        kind=entry.kind,
        barrier_mode=barrier,
        call_ids=tuple(call.resolved_call_id for call in calls),
        task_names=tuple(call.name for call in calls),
        continue_on_failure=step_continue_on_failure(step),
    )
