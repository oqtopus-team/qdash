"""Lower a calibration spec's logical workflow graph into Workflow Core V2 execution segments.

A spec runs its steps in order, but most of that order is not a real constraint: two
calibration steps in a row only need each op to wait for the ops whose outputs it reads or
overwrites. This module keeps the order only where the graph says it is needed. A run of
consecutive calibration steps without barriers becomes one :class:`CalibrationSegment`, a
single V2 plan whose dependencies V2 derives op by op, so a qubit finished with step 1
starts step 2 while others still run step 1. A step that reconfigures the hardware or
rewrites the targets (a ConfigureAll, a filter, CR scheduling), or runs its targets in a
hardware mode V2 does not schedule, becomes a :class:`BarrierSegment` that every segment
before it must finish and every one after it must wait for; it is run by the existing step
runtime, not by V2.

A step that fixes the order of its targets (manual ``rounds``, ``sequential``) keeps it in
its plan: round after round, isolated from the steps around it. A step that caps its
concurrency gets a segment of its own carrying the cap.

A step's targets may come from a :class:`~qdash.plugin_sdk.TargetPlanner`: its plan's
``ordering_groups`` become rounds, and its ``priorities`` and ``batch_hints`` only order
and group what V2 proposes. :func:`run_target_planner` checks a plan against its request
first, so a planner can select only targets the request offers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from qdash.datamodel.calibration_spec import (
    BringUpStep,
    OneQubitStep,
    TwoQubitStep,
    step_continue_on_failure,
    step_manual_rounds,
    step_name,
)
from qdash.datamodel.calibration_spec import step_calls as spec_step_calls
from qdash.datamodel.two_qubit_execution_mode import DEFAULT_MAX_PARALLEL_OPS
from qdash.plugin_sdk import TargetPlan, TargetPlanRequest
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
    from qdash.plugin_sdk import BaseBackend, BaseTask, TargetPlanner
    from qdash.workflow.v2 import CalibrationPlan

__all__ = [
    "BarrierSegment",
    "CalibrationSegment",
    "ExecutionSegment",
    "StepExecution",
    "lower_calibration_spec",
    "lower_logical_graph",
    "run_target_planner",
    "validate_target_plan",
]

BarrierReason = Literal["hardware_mode", "transform", "explicit"]

# Step types whose targets are couplings, and those whose targets are qubits.
_TWO_QUBIT_TYPES = frozenset({"TwoQubit"})
_ONE_QUBIT_TYPES = frozenset({"OneQubit", "BringUp"})
# One-qubit modes that batch or chunk the hardware themselves: the step runtime runs them.
_HARDWARE_MODES = frozenset({"simultaneous_spectroscopy", "parallel_batch"})


@dataclass(frozen=True)
class CalibrationSegment:
    """Consecutive calibration steps run as one V2 plan, ordered only by their data.

    ``max_concurrency`` is the most ops of the segment its runner may run at once (a step's
    ``max_parallel_ops``); ``None`` leaves that to the device's claims alone.
    """

    segment_id: str
    steps: tuple[LogicalStepNode, ...]
    plan: CalibrationPlan
    max_concurrency: int | None = None


@dataclass(frozen=True)
class StepExecution:
    """How a calibration step runs its targets, where V2 must not schedule them freely.

    ``rounds`` run the targets they name in that order (see
    :class:`~qdash.workflow.v2.StepPlanInput`); a qubit step's rounds must name every
    target. ``max_concurrency`` caps the step, in a segment of its own. ``hardware_mode``
    leaves the step to the step runtime, as a hardware-mode :class:`BarrierSegment`.

    ``target_plan`` is what a :class:`~qdash.plugin_sdk.TargetPlanner` chose (see
    :func:`run_target_planner`): its selected targets replace the step's, its
    ``ordering_groups`` are the step's rounds, and its ``priorities`` and ``batch_hints``
    go to the step's ops. It takes no ``rounds`` of its own and runs no hardware mode.
    """

    rounds: tuple[tuple[str, ...], ...] | None = None
    max_concurrency: int | None = None
    hardware_mode: bool = False
    target_plan: TargetPlan | None = None

    def __post_init__(self) -> None:
        if self.target_plan is None:
            return
        _check_plan_type(self.target_plan)
        if self.rounds is not None or self.hardware_mode:
            raise ValueError("a target plan fixes its own order and runs no hardware mode")

    @property
    def planned_rounds(self) -> tuple[tuple[str, ...], ...] | None:
        """The rounds the step runs: its own, or its target plan's ordering groups."""
        plan = self.target_plan
        if plan is None:
            return self.rounds
        return plan.ordering_groups if plan.selected_targets else None


_FREE = StepExecution()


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
    step_execution: Mapping[str, StepExecution] | None = None,
) -> tuple[ExecutionSegment, ...]:
    """Lower ``graph`` into execution segments, in step order.

    ``step_targets`` and ``step_calls`` give each calibration step's targets and calls, by
    the step's node key. Consecutive calibration steps without a barrier form one
    :class:`CalibrationSegment` (``segment-1``, ``segment-2``, ...); a hardware-mode,
    transform, or explicit barrier step forms a :class:`BarrierSegment`. A step runs on
    couplings when ``step_two_qubit`` says so, else when it is a TwoQubit step, else when
    its targets are couplings. ``step_execution`` fixes how a step runs its targets (see
    :class:`StepExecution`); a capped step forms a segment of its own.

    A calibration step's calls must be the ones the graph declares for it, task names and
    call ids in order; a QDash call without ``on_failure`` takes the step's
    ``continue_on_failure``.

    Raises:
        ValueError: A calibration step has no targets or no calls given, or empty ones, its
            calls differ from the graph's, its rounds name a target it does not have (or,
            for qubits, leave one out), or its plan cannot be built (see
            :func:`~qdash.workflow.v2.plan_from_steps`).
    """
    two_qubit = step_two_qubit or {}
    executions = dict[str, StepExecution](step_execution or {})

    def reason_of(node: LogicalStepNode) -> BarrierReason | None:
        reason = _barrier_reason(node)
        if reason is None and executions.get(node.key, _FREE).hardware_mode:
            return "hardware_mode"
        return reason

    def targets_of(node: LogicalStepNode) -> Sequence[str]:
        plan = executions.get(node.key, _FREE).target_plan
        if plan is None:
            return step_targets.get(node.key, ())
        # Given targets bound the plan, even none (a filter dropped every one); only a
        # step given no targets at all takes the plan's as they are.
        if node.key in step_targets:
            extra = sorted(set(plan.selected_targets) - set(step_targets[node.key]))
            if extra:
                raise ValueError(f"step {node.key!r}: its target plan selects {extra} it lacks")
        return plan.selected_targets

    calibration = [
        node for node in graph.nodes if reason_of(node) is None and node.kind == "calibration"
    ]
    # A target plan may select nothing (its planner excluded every candidate).
    missing = [
        node.key
        for node in calibration
        if (len(targets_of(node)) == 0 and executions.get(node.key, _FREE).target_plan is None)
        or len(step_calls.get(node.key, ())) == 0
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
        rounds = executions.get(node.key, _FREE).planned_rounds
        if rounds is not None:
            _check_rounds(node, rounds, targets_of(node), two_qubit)

    segments: list[ExecutionSegment] = []
    open_steps: list[LogicalStepNode] = []

    def plan_input(node: LogicalStepNode) -> StepPlanInput:
        execution = executions.get(node.key, _FREE)
        rounds, plan = execution.planned_rounds, execution.target_plan
        targets = targets_of(node)
        return StepPlanInput(
            step_id=node.key,
            # A coupling step's rounds may run only some of its targets.
            targets=tuple(targets) if rounds is None else tuple(t for r in rounds for t in r),
            calls=tuple(step_calls[node.key]),
            is_two_qubit=_is_two_qubit(node, targets, two_qubit),
            continue_on_failure=node.continue_on_failure,
            rounds=rounds,
            priorities=plan.priorities if plan is not None else None,
            batch_hints=plan.batch_hints if plan is not None else None,
        )

    def flush(max_concurrency: int | None = None) -> None:
        if not open_steps:
            return
        segment_id = f"segment-{sum(isinstance(s, CalibrationSegment) for s in segments) + 1}"
        inputs = [plan_input(node) for node in open_steps]
        plan = plan_from_steps(inputs, task_registry, name=segment_id, backend=backend)
        segments.append(CalibrationSegment(segment_id, tuple(open_steps), plan, max_concurrency))
        open_steps.clear()

    for node in graph.nodes:
        reason = reason_of(node)
        if reason is not None:
            flush()
            segments.append(BarrierSegment(node, reason))
        elif node.kind != "calibration":
            raise ValueError(f"step {node.key!r} is a {node.kind} step without a barrier mode")
        elif (cap := executions.get(node.key, _FREE).max_concurrency) is not None:
            flush()
            open_steps.append(node)
            flush(cap)
        else:
            open_steps.append(node)
    flush()
    return tuple(segments)


def validate_target_plan(
    planner: TargetPlanner, request: TargetPlanRequest, plan: TargetPlan
) -> TargetPlan:
    """Return ``plan`` if ``planner`` could make it for ``request``, else raise.

    A planner is a plugin, so nothing it returns is trusted. A request with neither
    candidate targets nor candidate qubits (every qubit filtered out) lets it select
    nothing, whatever the step's kind. For a one-qubit, bring-up or two-qubit step, every
    selected target must be a qubit (a coupling for two-qubit) by its syntax, on the
    request's topology when one is given, among the candidate targets when any are given,
    and on candidate qubits when any are given; for a custom step, among the candidate
    targets when any are given. Every plan may rank or hint only what it selected, and may
    not both select and exclude a target.

    Raises:
        TypeError: ``request`` is not a :class:`~qdash.plugin_sdk.TargetPlanRequest` or
            ``plan`` not a :class:`~qdash.plugin_sdk.TargetPlan` (whose construction
            checked its shape), however much it looks like one.
        ValueError: ``request``'s kind is not one ``planner`` supports, or ``plan`` breaks
            one of the rules above.
    """
    if not isinstance(request, TargetPlanRequest):
        raise TypeError(f"a target plan request must be a TargetPlanRequest, got {request!r}")
    _check_plan_type(plan)
    kind = request.operation_kind
    if kind not in planner.supported_kinds:
        raise ValueError(f"target planner {planner.name!r} does not plan {kind!r} steps")
    selected = plan.selected_targets

    def refuse(targets: Sequence[str], why: str) -> None:
        if targets:
            raise ValueError(f"{planner.name!r} selects {list(targets)}, which {why}")

    offered, qids = request.candidate_targets, request.candidate_qids
    if not offered and not qids:
        refuse(selected, "are not candidates: the request offers none")
    if kind in ("one_qubit", "bringup", "two_qubit"):
        site = "coupling" if kind == "two_qubit" else "qubit"
        refuse([t for t in selected if _target_kind(t) != site], f"are not {site} IDs")
        topology = request.topology
        if topology is not None:
            on_chip = (
                {f"{control}-{target}" for control, target in topology.couplings}
                if kind == "two_qubit"
                else set(topology.qubits)
            )
            refuse([t for t in selected if t not in on_chip], "are not on the chip")
        if offered:
            refuse([t for t in selected if t not in offered], "are not candidates")
        if qids:
            outside = [t for t in selected if not set(TargetId(t).qubits) <= qids]
            refuse(outside, "are not on candidate qubits")
    elif offered:
        refuse([t for t in selected if t not in offered], "are not candidates")
    both = sorted(set(selected) & {excluded.target for excluded in plan.excluded})
    if both:
        raise ValueError(f"{planner.name!r} both selects and excludes {both}")
    unselected = sorted((set(plan.priorities) | set(plan.batch_hints)) - set(selected))
    if unselected:
        raise ValueError(f"{planner.name!r} ranks or hints {unselected}, which it did not select")
    return plan


def _check_plan_type(plan: object) -> None:
    """Refuse anything but a :class:`~qdash.plugin_sdk.TargetPlan`: only its construction
    checks that the targets are strings and not, say, the characters of one."""
    if not isinstance(plan, TargetPlan):
        raise TypeError(f"a target plan must be a TargetPlan, got {plan!r}")


def _target_kind(target: str) -> str | None:
    """The kind of target ``target`` names, or ``None`` for a malformed ID."""
    try:
        return TargetId(target).kind
    except ValueError:
        return None


def run_target_planner(planner: TargetPlanner, request: TargetPlanRequest) -> TargetPlan:
    """Ask ``planner`` for the targets of ``request``'s step, and check its answer (see
    :func:`validate_target_plan`). A kind it does not support is refused before it plans.

    Raises:
        TypeError: ``request`` is not a :class:`~qdash.plugin_sdk.TargetPlanRequest`, or the
            planner returned something other than a :class:`~qdash.plugin_sdk.TargetPlan`.
        ValueError: As :func:`validate_target_plan` raises.
    """
    if not isinstance(request, TargetPlanRequest):
        raise TypeError(f"a target plan request must be a TargetPlanRequest, got {request!r}")
    if request.operation_kind not in planner.supported_kinds:
        kind = request.operation_kind
        raise ValueError(f"target planner {planner.name!r} does not plan {kind!r} steps")
    return validate_target_plan(planner, request, planner.plan(request))


def _check_rounds(
    node: LogicalStepNode,
    rounds: Sequence[Sequence[str]],
    targets: Sequence[str],
    step_two_qubit: Mapping[str, bool],
) -> None:
    """Refuse empty rounds, repeated targets, and rounds that run a target the step does
    not have or, on qubits, leave one of its targets out: as V1 does, nothing is added or
    dropped silently."""
    if not rounds or not all(rounds):
        raise ValueError(f"step {node.key!r}: rounds must be non-empty, as must each round")
    repeated = sorted({target for target in targets if list(targets).count(target) > 1})
    if repeated:
        raise ValueError(f"step {node.key!r}: targets repeat: {repeated}")
    named = [target for round_ in rounds for target in round_]
    unknown = sorted(set(named) - set(targets))
    if unknown:
        raise ValueError(f"step {node.key!r}: rounds name {unknown}, which are not its targets")
    if not _is_two_qubit(node, targets, step_two_qubit):
        unnamed = sorted(set(targets) - set(named))
        if unnamed:
            raise ValueError(f"step {node.key!r}: targets {unnamed} are in no round")


def _step_execution(
    step: CalibrationSpecStep,
    targets: Sequence[str],
    task_registry: Mapping[str, type[BaseTask]],
) -> StepExecution:
    """How ``step`` runs ``targets``, from its execution mode, rounds and cap.

    ``parallel_by_round``, ``parallel_by_mux`` and ``automatic`` leave the order to V2,
    under the device's claims. ``sequential`` runs one target at a time, in order, and
    ``manual`` the step's rounds. ``simultaneous_spectroscopy`` and ``parallel_batch``
    (which ``max_parallel_workers`` belongs to), and a bring-up with a MUX-level task,
    batch the hardware themselves and stay with the step runtime.
    """
    if isinstance(step, BringUpStep | OneQubitStep):
        mux_level = isinstance(step, BringUpStep) and any(
            (task_cls := task_registry.get(call.name)) is not None and task_cls.is_mux_level
            for call in spec_step_calls(step)
        )
        if step.execution_mode in _HARDWARE_MODES or mux_level:
            return StepExecution(hardware_mode=True)
        if step.execution_mode == "sequential":
            return StepExecution(rounds=tuple((target,) for target in targets))
    manual = step_manual_rounds(step)
    if isinstance(step, TwoQubitStep) and step.max_parallel_ops is not None:
        cap = step.max_parallel_ops
        if manual is not None:
            # As the spec refuses any cap, the default one too: it only groups
            # automatically scheduled pairs, and manual rounds run as written.
            raise ValueError(
                f"step {step_name(step)!r}: manual rounds take no max_parallel_ops={cap}"
            )
        if cap < 1:
            raise ValueError(f"step {step_name(step)!r}: max_parallel_ops must be >= 1, got {cap}")
        # The default cap is no constraint: a spec dump writes it for an unset one.
        if cap != DEFAULT_MAX_PARALLEL_OPS:
            return StepExecution(max_concurrency=cap)
    if manual is None:
        return _FREE
    if manual[0] == "qubit":
        return StepExecution(rounds=manual[1])
    couplings = tuple(
        tuple(TargetId.coupling(control, target).id for control, target in round_)
        for round_ in manual[1]
    )
    return StepExecution(rounds=couplings)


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
    ``default_run_parameters`` and ``task_parameters`` under the call's own settings. Each
    step runs its targets as its execution mode, rounds and cap say (see
    :class:`StepExecution`); a step left to the step runtime needs no targets here.

    Raises:
        ValueError: As :func:`lower_logical_graph` raises.
    """
    graph = spec.logical_graph()
    calls: dict[str, list[TaskCall]] = {}
    executions: dict[str, StepExecution] = {}
    for node, step in zip(graph.nodes, spec.steps, strict=True):
        if node.kind != "calibration" or _barrier_reason(node) is not None:
            continue
        execution = _step_execution(step, step_targets.get(node.key, ()), task_registry)
        executions[node.key] = execution
        if execution.hardware_mode:
            continue
        calls[node.key] = [
            _resolved_call(call, step, spec, task_registry) for call in spec_step_calls(step)
        ]
    return lower_logical_graph(
        graph,
        step_targets=step_targets,
        step_calls=calls,
        task_registry=task_registry,
        backend=backend,
        step_execution=executions,
    )
