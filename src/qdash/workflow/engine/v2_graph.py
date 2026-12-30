"""Lower a calibration spec's logical workflow graph into Workflow Core V2 execution segments.

A spec runs its steps in order, but most of that order is not a real constraint: two
calibration steps in a row only need each op to wait for the ops whose outputs it reads or
overwrites. This module keeps the order only where the graph says it is needed. A run of
consecutive calibration steps without barriers becomes one :class:`CalibrationSegment`, a
single V2 plan whose dependencies V2 derives op by op, so a qubit finished with step 1
starts step 2 while others still run step 1. A step that reconfigures the hardware or
rewrites the targets (a ConfigureAll, a filter, CR scheduling) becomes a
:class:`BarrierSegment` that every segment before it must finish and every one after it
must wait for; it is run by the existing step runtime, not by V2.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from qdash.datamodel.calibration_spec import (
    BringUpStep,
    OneQubitStep,
    TwoQubitStep,
    step_continue_on_failure,
)
from qdash.datamodel.calibration_spec import step_calls as spec_step_calls
from qdash.datamodel.two_qubit_execution_mode import DEFAULT_MAX_PARALLEL_OPS
from qdash.workflow.engine.task_parameters import (
    normalize_default_run_parameters,
    resolve_task_params,
    should_update_calibration_parameters,
)
from qdash.workflow.v2 import StepPlanInput, TargetId, TaskCall, plan_from_steps

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.datamodel.calibration_spec import (
        CalibrationSpec,
        CalibrationSpecStep,
        LogicalStepNode,
        LogicalWorkflowGraph,
    )
    from qdash.datamodel.task_call import TaskCall as SpecTaskCall
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.workflow.v2 import CalibrationPlan

__all__ = [
    "BarrierSegment",
    "CalibrationSegment",
    "ExecutionSegment",
    "lower_calibration_spec",
    "lower_logical_graph",
]

BarrierReason = Literal["hardware_mode", "transform", "explicit"]

# Step types whose targets are couplings, and those whose targets are qubits.
_TWO_QUBIT_TYPES = frozenset({"TwoQubit"})
_ONE_QUBIT_TYPES = frozenset({"OneQubit", "BringUp"})
# Execution modes that leave the order and grouping of targets to the scheduler, which V2
# schedules itself under the device's claims. Every other mode fixes them, as do rounds.
_SCHEDULED_ONE_QUBIT_MODES = frozenset({"parallel_by_round", "parallel_by_mux"})
_SCHEDULED_TWO_QUBIT_MODES = frozenset({"automatic"})


@dataclass(frozen=True)
class CalibrationSegment:
    """Consecutive calibration steps run as one V2 plan, ordered only by their data."""

    segment_id: str
    steps: tuple[LogicalStepNode, ...]
    plan: CalibrationPlan


@dataclass(frozen=True)
class BarrierSegment:
    """A step every earlier segment finishes before, and every later one waits for."""

    node: LogicalStepNode
    reason: BarrierReason


ExecutionSegment = CalibrationSegment | BarrierSegment


def _barrier_reason(node: LogicalStepNode) -> BarrierReason | None:
    mode = node.barrier_mode
    if mode == "hardware_mode" or mode == "transform" or mode == "explicit":
        return mode
    return None


def _is_two_qubit(
    node: LogicalStepNode, targets: Sequence[str], step_two_qubit: Mapping[str, bool]
) -> bool:
    """Whether ``node`` runs on couplings: as given, by its step type, else by its targets."""
    if node.key in step_two_qubit:
        return step_two_qubit[node.key]
    if node.type in _TWO_QUBIT_TYPES:
        return True
    if node.type in _ONE_QUBIT_TYPES or not targets:
        return False
    return TargetId(targets[0]).kind == "coupling"


def lower_logical_graph(
    graph: LogicalWorkflowGraph,
    *,
    step_targets: Mapping[str, Sequence[str]],
    step_calls: Mapping[str, Sequence[Any]],
    task_registry: Mapping[str, type[BaseTask]],
    backend: BaseBackend | None = None,
    step_two_qubit: Mapping[str, bool] | None = None,
) -> tuple[ExecutionSegment, ...]:
    """Lower ``graph`` into execution segments, in step order.

    ``step_targets`` and ``step_calls`` give each calibration step's targets and calls, by
    the step's node key. Consecutive calibration steps without a barrier form one
    :class:`CalibrationSegment` (``segment-1``, ``segment-2``, ...); a hardware-mode,
    transform, or explicit barrier step forms a :class:`BarrierSegment`. A step runs on
    couplings when ``step_two_qubit`` says so, else when it is a TwoQubit step, else when
    its targets are couplings.

    A calibration step's calls must be the ones the graph declares for it, task names and
    call ids in order; a QDash call without ``on_failure`` takes the step's
    ``continue_on_failure``.

    Raises:
        ValueError: A calibration step has no targets or no calls given, or empty ones, its
            calls differ from the graph's, or its plan cannot be built (see
            :func:`~qdash.workflow.v2.plan_from_steps`).
    """
    two_qubit = step_two_qubit or {}
    calibration = [
        node for node in graph.nodes if _barrier_reason(node) is None and node.kind == "calibration"
    ]
    missing = [
        node.key
        for node in calibration
        if len(step_targets.get(node.key, ())) == 0 or len(step_calls.get(node.key, ())) == 0
    ]
    if missing:
        raise ValueError(f"calibration steps without targets or calls: {missing}")
    for node in calibration:
        calls = step_calls[node.key]
        names = tuple(call.name for call in calls)
        call_ids = tuple(call.resolved_call_id for call in calls)
        if names != node.task_names or call_ids != node.call_ids:
            raise ValueError(
                f"step {node.key!r} runs {list(zip(names, call_ids, strict=True))}, but the "
                f"graph declares {list(zip(node.task_names, node.call_ids, strict=True))}"
            )

    segments: list[ExecutionSegment] = []
    open_steps: list[LogicalStepNode] = []

    def flush() -> None:
        if not open_steps:
            return
        segment_id = f"segment-{sum(isinstance(s, CalibrationSegment) for s in segments) + 1}"
        inputs = [
            StepPlanInput(
                step_id=node.key,
                targets=tuple(step_targets[node.key]),
                calls=tuple(step_calls[node.key]),
                is_two_qubit=_is_two_qubit(node, step_targets[node.key], two_qubit),
                continue_on_failure=node.continue_on_failure,
            )
            for node in open_steps
        ]
        plan = plan_from_steps(inputs, task_registry, name=segment_id, backend=backend)
        segments.append(CalibrationSegment(segment_id, tuple(open_steps), plan))
        open_steps.clear()

    for node in graph.nodes:
        reason = _barrier_reason(node)
        if reason is not None:
            flush()
            segments.append(BarrierSegment(node, reason))
        elif node.kind == "calibration":
            open_steps.append(node)
        else:
            raise ValueError(f"step {node.key!r} is a {node.kind} step without a barrier mode")
    flush()
    return tuple(segments)


def _fixed_execution(step: CalibrationSpecStep) -> list[str]:
    """The settings of ``step`` that fix the order, rounds or concurrency of its targets."""
    fixed: list[str] = []
    if isinstance(step, BringUpStep | OneQubitStep):
        if step.execution_mode not in _SCHEDULED_ONE_QUBIT_MODES:
            fixed.append(f"execution_mode={step.execution_mode!r}")
        if step.max_parallel_workers is not None:
            fixed.append(f"max_parallel_workers={step.max_parallel_workers}")
    if isinstance(step, OneQubitStep) and step.rounds is not None:
        fixed.append("rounds")
    if isinstance(step, TwoQubitStep):
        if step.execution_mode not in _SCHEDULED_TWO_QUBIT_MODES:
            fixed.append(f"execution_mode={step.execution_mode!r}")
        if step.rounds is not None:
            fixed.append("rounds")
        # An unset cap runs as the default one, and a spec dump writes it as such.
        if (step.max_parallel_ops or DEFAULT_MAX_PARALLEL_OPS) != DEFAULT_MAX_PARALLEL_OPS:
            fixed.append(f"max_parallel_ops={step.max_parallel_ops}")
    return fixed


def _resolved_call(
    call: SpecTaskCall,
    step: CalibrationSpecStep,
    spec: CalibrationSpec,
    task_registry: Mapping[str, type[BaseTask]],
) -> TaskCall:
    """``call`` with the spec's settings resolved as V1 resolves them for one task instance.

    Run values: the call's over the task's ``task_parameters`` entry, with the spec's
    ``default_run_parameters`` as shared fallbacks below them; inputs: the call's over the
    task's entry; publication: the call's, else the task's entry, else True; failure: the
    call's ``on_failure``, else the step's ``continue_on_failure``.
    """
    task_defaults = spec.canonical_task_parameters()
    explicit = call.settings()
    resolved = resolve_task_params(
        task_registry.get(call.name),
        call.name,
        default_run_parameters=normalize_default_run_parameters(dict(spec.default_run_parameters)),
        task_parameters=task_defaults,
        parameters=explicit,
    )
    continues = call.on_failure == "continue" or (
        call.on_failure is None and step_continue_on_failure(step)
    )
    return TaskCall(
        name=call.name,
        call_id=call.resolved_call_id,
        run=resolved["run"],
        input=resolved["input"],
        run_defaults=resolved["run_parameters"],
        update_params=should_update_calibration_parameters(
            call.name, task_parameters=task_defaults, parameters=explicit
        ),
        on_failure="continue" if continues else "stop",
    )


def lower_calibration_spec(
    spec: CalibrationSpec,
    *,
    step_targets: Mapping[str, Sequence[str]],
    task_registry: Mapping[str, type[BaseTask]],
    backend: BaseBackend | None = None,
) -> tuple[ExecutionSegment, ...]:
    """Lower ``spec`` (see :func:`lower_logical_graph`), taking each step's calls from it.

    ``step_targets`` gives each calibration step's targets by its node key (its step_id).
    Each call carries the settings V1 would run it with: the spec's
    ``default_run_parameters`` and ``task_parameters`` under the call's own settings.

    Raises:
        ValueError: A calibration step fixes the order, rounds or concurrency of its targets
            (an execution mode other than ``parallel_by_round``, ``parallel_by_mux`` or
            ``automatic``, manual ``rounds``, ``max_parallel_workers``, or a
            ``max_parallel_ops`` other than the default), which V2's own scheduling would not
            keep; or as
            :func:`lower_logical_graph` raises.
    """
    graph = spec.logical_graph()
    calls: dict[str, list[TaskCall]] = {}
    for node, step in zip(graph.nodes, spec.steps, strict=True):
        if node.kind != "calibration" or _barrier_reason(node) is not None:
            continue
        fixed = _fixed_execution(step)
        if fixed:
            raise ValueError(
                f"step {node.key!r} sets {', '.join(fixed)}, which V2 scheduling does not "
                "keep; run it as its own step instead"
            )
        calls[node.key] = [
            _resolved_call(call, step, spec, task_registry) for call in spec_step_calls(step)
        ]
    return lower_logical_graph(
        graph,
        step_targets=step_targets,
        step_calls=calls,
        task_registry=task_registry,
        backend=backend,
    )
