"""Lower a calibration spec's logical workflow graph into execution segments.

A spec runs its steps in order, but most of that order is not a real constraint: two
calibration steps in a row only need each op to wait for the ops whose outputs it reads or
overwrites. This module keeps the order only where the graph says it is needed. A run of
consecutive calibration steps, filters and ``Barrier`` steps becomes one
:class:`CalibrationSegment`, a single core plan whose dependencies the scheduler derives op by
op, so a qubit finished with step 1 starts step 2 while others still run step 1:

* A filter becomes one condition per qubit, which gates that qubit's later ops (on a
  coupling, those of both its qubits) and is decided as soon as the qubit's own result is there.
* A ``Barrier`` step becomes one barrier op, which waits for every op before it however it
  ended; at the edge of a segment, which orders as much, it adds nothing.

A step that reconfigures the hardware (a ConfigureAll), plans later targets (CR scheduling),
or runs its targets in a hardware mode the scheduler does not schedule
(``HARDWARE_BATCH_MODES``), becomes a
:class:`BarrierSegment` that every segment before it must finish and every one after it must
wait for; it is run by the existing step runtime, not by the scheduler.

Each step is ordered by a scheduling policy: the one its ``scheduling_policy`` names, else its
execution mode's (:mod:`qdash.common.scheduling_policies`). One policy orders a whole segment, so
a step with another policy than the one before it starts a segment of its own
(``boundary="policy"``), which waits for the steps before it.

A two-qubit step whose planner picks its couplings from the surviving qubits and their
calibration (any planner but ``identity``) cannot be planned while the steps before it still
run, so it starts a segment of its own (``boundary="planning"``), planned once they ended. One
whose couplings are known beforehand (the ``identity`` planner's, manual ``rounds``,
``targets_from``, a CR schedule's) stays in the segment of the steps around it.

A step that fixes the order of its targets (manual ``rounds``, ``sequential``,
``parallel_by_round``) keeps it in its plan: round after round, isolated from the steps around
it. A step that caps its
concurrency (an automatic two-qubit step does, at least by the default cap) stays in the
plan of the steps around it, so it waits only for the data it reads and skips what a failed
input holds back; its segment carries the cap, which the scheduler holds over every batch.

A MUX-level task runs once per MUX, on its representative (local slot 0), for the other
targets of the MUX: each of these keeps an op of its own for the call, which the
representative's op measures. Which qubit represents which comes from
``PlanningContext.mux_representatives``.

A step's targets may come from a :class:`~qdash.plugin_sdk.TargetPlanner`: its plan's
``ordering_groups`` become rounds, and its ``priorities`` and ``batch_hints`` only order
and group what the policy proposes. :func:`run_target_planner` checks a plan against its request
first, so a planner can select only targets the request offers. Given a
:class:`PlanningContext`, :func:`lower_calibration_spec` asks each scheduled step's planner
(the step's ``scheduler``, else the backend's default, else ``identity``); a two-qubit step
with ``targets_from`` runs an earlier step's plan again, less what a filter dropped since.
:func:`preview_spec_target_plans` makes the same plans without lowering anything, and
:func:`target_plan_summary` writes one as JSON.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import TypeIs

from qdash.common.manual_rounds import round_qids
from qdash.common.scheduling_policies import (
    DEFAULT_SCHEDULING_POLICY,
    ROUND,
    scheduling_policy_name,
)
from qdash.datamodel.calibration_spec import (
    HARDWARE_BATCH_MODES,
    BringUpStep,
    OneQubitStep,
    TwoQubitStep,
    step_continue_on_failure,
    step_manual_rounds,
    step_name,
)
from qdash.datamodel.calibration_spec import step_calls as spec_step_calls
from qdash.datamodel.two_qubit_execution_mode import DEFAULT_MAX_PARALLEL_OPS
from qdash.plugin_sdk import ExcludedTarget, TargetPlan, TargetPlanRequest
from qdash.workflow.core import TargetId, TaskCall
from qdash.workflow.core.plan import resolve_on_failure
from qdash.workflow.planning.lowering import (
    BarrierPlanInput,
    FilterPlanInput,
    PlanInput,
    StepPlanInput,
    measures_together,
    plan_from_steps,
)
from qdash.workflow.planning.pair_planning import chip_couplings
from qdash.workflow.planning.step_metrics import STEP_METRIC_SOURCES
from qdash.workflow.planning.task_parameters import (
    normalize_default_run_parameters,
    resolve_task_params,
    should_update_calibration_parameters,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from qdash.datamodel.calibration_spec import (
        CalibrationSpec,
        CalibrationSpecStep,
        LogicalStepNode,
        LogicalWorkflowGraph,
    )
    from qdash.datamodel.task_call import TaskCall as SpecTaskCall
    from qdash.plugin_sdk import (
        BaseBackend,
        BaseTask,
        TargetPlanKind,
        TargetPlanner,
        TopologyView,
        WiringIR,
    )
    from qdash.workflow.core import CalibrationPlan

__all__ = [
    "BarrierSegment",
    "CalibrationSegment",
    "ExecutionSegment",
    "PlanningContext",
    "StepExecution",
    "lower_calibration_spec",
    "lower_logical_graph",
    "plan_spec_targets",
    "preview_spec_target_plans",
    "resolve_logical_graph",
    "resolve_step_planner",
    "run_target_planner",
    "target_plan_summary",
    "validate_target_plan",
]

BarrierReason = Literal["hardware_mode", "planning"]
SegmentBoundary = Literal["planning", "policy"]
"""Why a calibration segment was split from the calibration segment right before it."""

# Step types whose targets are couplings, and those whose targets are qubits.
_TWO_QUBIT_TYPES = frozenset({"TwoQubit"})
_ONE_QUBIT_TYPES = frozenset({"OneQubit", "BringUp"})


@dataclass(frozen=True)
class CalibrationSegment:
    """Consecutive steps run as one core plan, ordered only by their data and barriers.

    ``steps`` are its calibration steps, filters and barriers, in order. The plan's ``gates``
    and ``filters`` are those of its filters, which may read steps of earlier segments (see
    ``CalibrationPlan.external_reads``); a segment of filters alone has no ops to run, only
    gates to decide. ``boundary`` says why the segment was split from the calibration segment
    right before it: ``"planning"`` when its first step's targets are planned on that one's
    outcome, ``"policy"`` when only its ``scheduling_policy``, which orders its ops, differs.

    ``step_caps`` are the most ops of each capped step its runner may run at once, by step
    key (the step's ``max_parallel_ops``): a capped step shares the plan, and so its
    dependencies and failures, with the steps around it. ``max_concurrency`` is the most
    ops of the whole segment at once; ``None`` leaves that to the device's claims alone.
    Lowering sets only ``step_caps``.
    """

    segment_id: str
    steps: tuple[LogicalStepNode, ...]
    plan: CalibrationPlan
    max_concurrency: int | None = None
    step_caps: Mapping[str, int] = field(default_factory=dict)
    boundary: SegmentBoundary | None = None
    scheduling_policy: str = DEFAULT_SCHEDULING_POLICY


@dataclass(frozen=True)
class StepExecution:
    """How a calibration step runs its targets, where the scheduler must not schedule them freely.

    ``rounds`` run the targets they name in that order (see
    :class:`~qdash.workflow.core.StepPlanInput`); a qubit step's rounds must name every
    target. ``max_concurrency`` caps how many of the step's ops run at once, in the segment
    it shares with the steps around it (see :attr:`CalibrationSegment.step_caps`).
    ``hardware_mode``
    leaves the step to the step runtime, as a hardware-mode :class:`BarrierSegment`.

    ``target_plan`` is what a :class:`~qdash.plugin_sdk.TargetPlanner` chose (see
    :func:`run_target_planner`): its selected targets replace the step's, its
    ``ordering_groups`` are the step's rounds, and its ``priorities`` and ``batch_hints``
    go to the step's ops. It takes no ``rounds`` of its own and runs no hardware mode.

    ``batch`` is the step's native batching: ``False`` never, ``True`` every call (each must
    be batchable), ``None`` each call the backend's ``BatchCapability`` batches unasked;
    always within the task's and the backend's bounds (see
    :class:`~qdash.workflow.core.StepPlanInput`).

    ``plan_after_earlier_steps`` marks a step whose targets are chosen from what every
    earlier step left: it never shares a segment with a calibration step or filter before it.

    ``scheduling_policy`` names the policy that orders the step's ops; steps share a segment
    only with steps of the same one.
    """

    rounds: tuple[tuple[str, ...], ...] | None = None
    max_concurrency: int | None = None
    hardware_mode: bool = False
    target_plan: TargetPlan | None = None
    batch: bool | None = None
    plan_after_earlier_steps: bool = False
    scheduling_policy: str = DEFAULT_SCHEDULING_POLICY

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
    """Why ``node`` runs as a segment of its own, if it does; a ``Barrier`` step does not."""
    mode = node.barrier_mode
    if mode == "hardware_mode" or mode == "planning":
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
    candidate_qids: Collection[str] | None = None,
    mux_representatives: Mapping[str, str] | None = None,
) -> tuple[ExecutionSegment, ...]:
    """Lower ``graph`` into execution segments, in step order.

    ``step_targets`` and ``step_calls`` give each calibration step's targets and calls, by
    the step's node key. Consecutive calibration steps, filters and ``Barrier`` steps form one
    :class:`CalibrationSegment` (``segment-1``, ``segment-2``, ...), split where a step is
    planned after the ones before it (``StepExecution.plan_after_earlier_steps``) or its
    scheduling policy differs from theirs; a
    hardware-mode or planning step forms a :class:`BarrierSegment`. ``Barrier`` steps alone
    between two boundaries form no segment. Each filter decides on the qubits of its
    segment's steps and on ``candidate_qids``. A step runs on
    couplings when ``step_two_qubit`` says so, else when it is a TwoQubit step, else when
    its targets are couplings. ``step_execution`` fixes how a step runs its targets (see
    :class:`StepExecution`); a capped step shares its segment, which carries its cap.
    ``mux_representatives`` give each multiplexed qubit's MUX representative, which a step
    with a MUX-level task needs.

    A calibration step's calls must be the ones the graph declares for it, task names and
    call ids in order; a QDash call without ``on_failure`` takes the step's
    ``continue_on_failure``.

    Raises:
        ValueError: A calibration step has no targets or no calls given, or empty ones, its
            calls differ from the graph's, its rounds name a target it does not have (or,
            for qubits, leave one out), or its plan cannot be built (see
            :func:`~qdash.workflow.core.plan_from_steps`).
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
    boundary: SegmentBoundary | None = None
    nodes = {node.key: node for node in graph.nodes}
    candidates = tuple(sorted(candidate_qids or (), key=lambda qid: (len(qid), qid)))

    def plan_input(node: LogicalStepNode) -> PlanInput:
        if node.kind == "barrier":
            return BarrierPlanInput(node.key)
        if node.condition is not None:
            condition = node.condition
            source = nodes[condition.source_key]
            # Only a filter on the whole step needs telling which call measures the metric.
            measured = (
                STEP_METRIC_SOURCES.get(source.type, {}).get(condition.metric or "")
                if condition.source_call_id is None
                else None
            )
            return FilterPlanInput(
                step_id=node.key,
                kind=condition.kind,
                source_step=condition.source_key,
                source_calls=source.call_ids,
                call_id=condition.source_call_id,
                metric=condition.metric,
                threshold=condition.threshold,
                metric_call=(
                    measured.call_of(source.task_names, source.call_ids) if measured else None
                ),
                metric_outputs=measured.outputs if measured else (),
                targets=candidates,
            )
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
            batch=execution.batch,
            representatives=mux_representatives,
        )

    def open_policy() -> str | None:
        """The scheduling policy of the open steps (``None``: none of them has any op)."""
        return next(
            (
                executions.get(node.key, _FREE).scheduling_policy
                for node in open_steps
                if node.kind == "calibration"
            ),
            None,
        )

    def unfinished() -> bool:
        """Whether the open steps do anything a boundary would have to wait for."""
        return any(node.kind != "barrier" for node in open_steps)

    def flush() -> None:
        nonlocal boundary
        if not unfinished():
            # The boundary on either side orders as much as the barriers would.
            open_steps.clear()
            return
        segment_id = f"segment-{sum(isinstance(s, CalibrationSegment) for s in segments) + 1}"
        inputs = [plan_input(node) for node in open_steps]
        plan = plan_from_steps(inputs, task_registry, name=segment_id, backend=backend)
        caps = {
            node.key: cap
            for node in open_steps
            if (cap := executions.get(node.key, _FREE).max_concurrency) is not None
        }
        segments.append(
            CalibrationSegment(
                segment_id,
                tuple(open_steps),
                plan,
                step_caps=caps,
                boundary=boundary,
                scheduling_policy=open_policy() or DEFAULT_SCHEDULING_POLICY,
            )
        )
        open_steps.clear()
        boundary = None

    for node in graph.nodes:
        reason = reason_of(node)
        if reason is not None:
            flush()
            segments.append(BarrierSegment(node, reason))
        elif node.kind == "transform" or (node.kind == "filter" and node.condition is None):
            raise ValueError(f"step {node.key!r} is a {node.kind} step nothing here can run")
        else:
            execution = executions.get(node.key, _FREE)
            if execution.plan_after_earlier_steps and unfinished():
                flush()
                boundary = "planning"
            elif node.kind == "calibration" and open_policy() not in (
                None,
                execution.scheduling_policy,
            ):
                flush()
                boundary = "policy"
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


def _runs_on_hardware_mode(step: CalibrationSpecStep) -> bool:
    """Whether ``step`` batches the hardware itself and so stays with the step runtime."""
    return (
        isinstance(step, BringUpStep | OneQubitStep) and step.execution_mode in HARDWARE_BATCH_MODES
    )


def _is_manual(step: CalibrationSpecStep) -> bool:
    return step_manual_rounds(step) is not None


def _scheduling_policy(step: CalibrationSpecStep) -> str:
    """The name of the policy that orders ``step``'s ops: the one it names, else its
    execution mode's."""
    if not isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep):
        return DEFAULT_SCHEDULING_POLICY
    return (
        scheduling_policy_name(step.execution_mode, step.scheduling_policy)
        or DEFAULT_SCHEDULING_POLICY
    )


def _by_mux(
    targets: Sequence[str], representatives: Mapping[str, str]
) -> tuple[tuple[str, ...], ...]:
    """``targets`` by MUX, each MUX's representative first, and a target without one alone."""
    groups: dict[str, list[str]] = {}
    for target in targets:
        groups.setdefault(representatives.get(target, target), []).append(target)
    return tuple(
        tuple(sorted(members, key=lambda qid: qid != representative))
        for representative, members in groups.items()
    )


def _mux_slot_rounds(
    targets: Sequence[str], qid_to_mux: Mapping[str, int]
) -> tuple[tuple[str, ...], ...]:
    """``targets`` in rounds of one qubit per MUX: the first of every MUX, then the second, and
    so on. A qubit in no MUX shares its hardware with none of them, so it is in the first."""
    rounds: list[list[str]] = []
    taken: dict[int, int] = {}
    for target in targets:
        mux = qid_to_mux.get(target)
        slot = 0 if mux is None else taken.get(mux, 0)
        if mux is not None:
            taken[mux] = slot + 1
        if slot == len(rounds):
            rounds.append([])
        rounds[slot].append(target)
    return tuple(tuple(round_) for round_ in rounds)


def _step_execution(
    step: CalibrationSpecStep,
    targets: Sequence[str],
    representatives: Mapping[str, str],
    plan: TargetPlan | None = None,
) -> StepExecution:
    """How ``step`` runs ``targets``, from its execution mode, rounds, cap, batching and
    target ``plan``.

    ``auto``, ``parallel_by_mux`` and ``automatic`` leave the order to the step's scheduling
    policy, under the device's claims, and so does ``parallel_by_round`` but for the rounds
    :func:`_in_mux_slot_rounds` gives it. ``sequential`` runs one target at a time, in order
    (the plan's selection, when there is one), and ``manual`` the step's rounds. With
    ``representatives`` (those of a step with a MUX-level task, else empty), ``sequential``
    runs one MUX after another, each in a round of its own that starts one op at a time: a
    MUX-level call measures the whole MUX, so rounds may not part it.
    ``simultaneous_spectroscopy`` and ``parallel_batch`` (which ``max_parallel_workers``
    belongs to) batch the hardware themselves and stay with the step runtime.
    ``max_parallel_ops`` caps a step's concurrency; an automatic two-qubit step without one
    runs at most ``DEFAULT_MAX_PARALLEL_OPS`` pairs at once, as V1 grouped them, whether the
    spec leaves it unset or writes the default.
    """
    batch = step.batch if isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep) else None
    if _runs_on_hardware_mode(step):
        return StepExecution(hardware_mode=True)
    if isinstance(step, BringUpStep | OneQubitStep):
        cap = step.max_parallel_ops
        if step.execution_mode == "sequential":
            rounds = _by_mux(targets if plan is None else plan.selected_targets, representatives)
            if representatives:
                cap = 1
            if plan is not None:
                return StepExecution(
                    target_plan=_in_order(plan, rounds), max_concurrency=cap, batch=batch
                )
            return StepExecution(rounds=rounds, max_concurrency=cap, batch=batch)
        if step.execution_mode != "manual":
            return StepExecution(max_concurrency=cap, target_plan=plan, batch=batch)
    manual = step_manual_rounds(step)
    if isinstance(step, TwoQubitStep) and step.max_parallel_ops is not None and manual is not None:
        # As the spec refuses any cap, the default one too: it only groups automatically
        # scheduled pairs, and manual rounds run as written.
        raise ValueError(
            f"step {step_name(step)!r}: manual rounds take no "
            f"max_parallel_ops={step.max_parallel_ops}"
        )
    if isinstance(step, TwoQubitStep) and manual is None:
        cap = DEFAULT_MAX_PARALLEL_OPS if step.max_parallel_ops is None else step.max_parallel_ops
        if cap < 1:
            raise ValueError(f"step {step_name(step)!r}: max_parallel_ops must be >= 1, got {cap}")
        return StepExecution(max_concurrency=cap, target_plan=plan, batch=batch)
    if manual is None:
        return StepExecution(target_plan=plan, batch=batch)
    if manual[0] == "qubit":
        return StepExecution(rounds=manual[1], batch=batch)
    couplings = tuple(
        tuple(TargetId.coupling(control, target).id for control, target in round_)
        for round_ in manual[1]
    )
    return StepExecution(rounds=couplings, batch=batch)


def _in_mux_slot_rounds(execution: StepExecution, qid_to_mux: Mapping[str, int]) -> StepExecution:
    """``execution`` with its planned qubits in rounds of one per MUX (see
    :func:`_mux_slot_rounds`), each round after the one before it ended; as it is when a single
    round holds them all, or when its planner fixed an order of its own."""
    plan = execution.target_plan
    if plan is None or plan.ordering_groups is not None:
        return execution
    rounds = _mux_slot_rounds(plan.selected_targets, qid_to_mux)
    if len(rounds) < 2:
        return execution
    ordered = TargetPlan(
        selected_targets=tuple(target for round_ in rounds for target in round_),
        excluded=plan.excluded,
        priorities=plan.priorities,
        ordering_groups=rounds,
        batch_hints=plan.batch_hints,
        metadata=plan.metadata,
    )
    return replace(execution, target_plan=ordered)


def _without(execution: StepExecution, dropped: Collection[str]) -> StepExecution:
    """``execution`` with its rounds less every target on a ``dropped`` qubit; with none left,
    it runs no target."""
    kept = tuple(
        round_
        for given in execution.rounds or ()
        if (round_ := tuple(t for t in given if not set(TargetId(t).qubits) & set(dropped)))
    )
    if kept:
        return replace(execution, rounds=kept)
    return replace(execution, rounds=None, target_plan=TargetPlan(()))


def _in_order(plan: TargetPlan, rounds: tuple[tuple[str, ...], ...]) -> TargetPlan:
    """``plan`` with its selected targets in ``rounds``, which alone order them: a priority
    would reorder the targets of a round."""
    return TargetPlan(
        selected_targets=tuple(target for round_ in rounds for target in round_),
        excluded=plan.excluded,
        ordering_groups=rounds or None,
        batch_hints=plan.batch_hints,
        metadata=plan.metadata,
    )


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
    return TaskCall(
        name=call.name,
        call_id=call.resolved_call_id,
        run=resolved["run"],
        input=resolved["input"],
        run_defaults=resolved["run_parameters"],
        update_params=should_update_calibration_parameters(
            call.name, task_parameters=task_defaults, parameters=explicit
        ),
        on_failure=resolve_on_failure(
            call.on_failure, continue_on_failure=step_continue_on_failure(step)
        ),
    )


@dataclass(frozen=True)
class PlanningContext:
    """What a step's target planner is told about the chip, as a run knows it now.

    ``candidate_qids`` are the qubits still candidates (the run's, less what filters
    dropped): ``None`` puts no bound on the targets, while an empty set means no qubit is
    left, so no step runs any target. ``calibration_state`` is the current parameters by
    target, as a planner reads them. ``backend`` (a class, an instance or a backend name) gives the default planner of
    a step that names none; ``planners`` are planner instances by name, which win over the
    registry (a test's, or a deployment's own). ``mux_representatives`` give each multiplexed
    qubit the representative of its MUX (``MuxMapping.representatives_of``), which runs the
    MUX-level tasks.
    """

    chip_id: str
    candidate_qids: frozenset[str] | None = None
    topology: TopologyView | None = None
    wiring: WiringIR | None = None
    qid_to_mux: Mapping[str, int] = field(default_factory=dict)
    calibration_state: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    backend_capabilities: frozenset[str] = frozenset()
    backend: type[BaseBackend] | BaseBackend | str | None = None
    planners: Mapping[str, TargetPlanner] = field(default_factory=dict)
    mux_representatives: Mapping[str, str] = field(default_factory=dict)


_PLAN_KINDS: Mapping[str, Literal["one_qubit", "two_qubit", "bringup"]] = {
    "OneQubit": "one_qubit",
    "TwoQubit": "two_qubit",
    "BringUp": "bringup",
}


def resolve_step_planner(
    kind: TargetPlanKind,
    name: str | None,
    *,
    planners: Mapping[str, TargetPlanner] | None = None,
    backend: type[BaseBackend] | BaseBackend | str | None = None,
) -> TargetPlanner:
    """The planner of a step of ``kind`` that names ``name`` (``None``: none): a planner of
    ``planners`` by that name, else the registry's (the step's named one, else ``backend``'s
    default, else ``identity``). Every planner that plans a run's steps, and a ``GenerateCRSchedule``
    barrier's pairs, is resolved here.

    Raises:
        TargetPlannerRegistrationError: The planner does not plan steps of ``kind``.
    """
    from qdash.workflow.planning.registry import (
        TargetPlannerRegistrationError,
        resolve_target_planner,
    )

    planner = planners.get(name) if planners is not None and name is not None else None
    if planner is None:
        return resolve_target_planner(kind, name, backend=backend)
    if kind not in planner.supported_kinds:
        msg = f"Target planner {name!r} does not plan {kind!r} steps"
        raise TargetPlannerRegistrationError(msg)
    return planner


def _planner(
    step: BringUpStep | OneQubitStep | TwoQubitStep, planning: PlanningContext
) -> TargetPlanner:
    """The planner of ``step``: the one it names, else its backend's default, else
    ``identity``."""
    return resolve_step_planner(
        _PLAN_KINDS[step.type],
        step.scheduler,
        planners=planning.planners,
        backend=planning.backend,
    )


def _plannable(
    step: CalibrationSpecStep,
) -> TypeIs[BringUpStep | OneQubitStep | TwoQubitStep]:
    """Whether the scheduler plans ``step``'s targets: a calibration step it runs, not in manual rounds."""
    if not isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep):
        return False
    return not _runs_on_hardware_mode(step) and step.execution_mode != "manual"


def resolve_logical_graph(
    spec: CalibrationSpec, graph: LogicalWorkflowGraph | None = None
) -> LogicalWorkflowGraph:
    """Return ``graph`` when it was built from ``spec`` as it stands now, else rebuild it.

    A supplied graph whose digest no longer matches :meth:`CalibrationSpec.plan_digest`
    (for example after a mutation to ``spec``) is never trusted; rebuilding it re-runs
    step-chain validation and reflects the current spec.
    """
    if graph is not None and graph.digest == spec.plan_digest():
        return graph
    return spec.logical_graph()


def _shared_state(state: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Mapping[str, Any]]:
    """``state`` as a snapshot the requests made from it need not each copy, or ``state``
    itself with a ``qdash-plugin-sdk`` from before snapshots, whose requests all copy it."""
    try:
        from qdash.plugin_sdk._freeze import FrozenSnapshot
    except ImportError:
        return state
    return FrozenSnapshot(state)


def plan_spec_targets(
    spec: CalibrationSpec,
    *,
    planning: PlanningContext,
    step_targets: Mapping[str, Sequence[str]] | None = None,
    fixed: Mapping[str, TargetPlan] | None = None,
    assigned: Mapping[str, TargetPlan] | None = None,
    graph: LogicalWorkflowGraph | None = None,
) -> dict[str, TargetPlan]:
    """The target plan of every step the scheduler plans, by step key, in step order.

    A step's request offers the targets ``step_targets`` gives it (none: the planner picks
    among the candidate qubits) and its ``scheduler_options``; a given target on a qubit no
    longer a candidate is left out with why, and a step left with none of its given targets
    runs none. With no candidate qubit left at all, no step runs any target: each one the
    step was given, or the topology offers it, is left out with why. A two-qubit step with
    ``targets_from`` reuses that step's plan, less the couplings on qubits no longer
    candidates and, when ``step_targets`` gives it targets, less those it was not given. A
    plan in ``fixed`` (one a run already committed to) is kept as it is. A plan in
    ``assigned`` (one a barrier made for the step, such as a CR schedule's groups) replaces
    the step's planner: its targets and ordering groups run as they are, less the couplings
    on qubits no longer candidates. Nothing is read or written: planners see only
    ``planning``.

    Raises:
        ValueError: A plan breaks its request (see :func:`validate_target_plan`), or a
            ``targets_from`` step was not planned.
        TargetPlannerRegistrationError: A step names a planner that does not plan its kind.
    """
    given = step_targets or {}
    kept = dict(fixed or {})
    plans: dict[str, TargetPlan] = {}
    # Copied once for all the requests: only the first step that asks a planner pays for it.
    state: Mapping[str, Mapping[str, Any]] | None = None
    resolved_graph = resolve_logical_graph(spec, graph)
    for node, step in zip(resolved_graph.nodes, spec.steps, strict=True):
        if node.kind != "calibration" or _barrier_reason(node) is not None:
            continue
        if not _plannable(step):
            continue
        if node.key in kept:
            plans[node.key] = kept[node.key]
            continue
        given_plan = (assigned or {}).get(node.key)
        if given_plan is not None:
            source = str(given_plan.metadata.get("source_step", node.key))
            plans[node.key] = _reused_plan(
                given_plan, source, planning.candidate_qids, mark_source=False
            )
            continue
        source = step.targets_from if isinstance(step, TwoQubitStep) else None
        if source is not None:
            earlier = plans.get(source)
            if earlier is None:
                raise ValueError(f"step {node.key!r}: targets_from {source!r} has no plan")
            plans[node.key] = _reused_plan(
                earlier, source, planning.candidate_qids, given.get(node.key)
            )
            continue
        candidates = planning.candidate_qids
        offered, dropped = _offered(given.get(node.key), candidates)
        if offered is not None and not offered:
            plans[node.key] = TargetPlan((), excluded=dropped, metadata={"planner": "none"})
            continue
        if offered is None and candidates is not None and not candidates:
            plans[node.key] = _nothing_left(_PLAN_KINDS[step.type], planning.topology)
            continue
        if candidates is None:
            # No bound: every qubit of the chip, as far as the topology knows it.
            topology = planning.topology
            candidates = frozenset(topology.qubits) if topology is not None else frozenset()
        if state is None:
            state = _shared_state(planning.calibration_state)
        request = TargetPlanRequest(
            planning.chip_id,
            _PLAN_KINDS[step.type],
            task_names=tuple(call.name for call in spec_step_calls(step)),
            candidate_targets=offered or (),
            candidate_qids=candidates,
            topology=planning.topology,
            wiring=planning.wiring,
            qid_to_mux=planning.qid_to_mux,
            calibration_state=state,
            backend_capabilities=planning.backend_capabilities,
            options=step.scheduler_options or {},
        )
        plan = run_target_planner(_planner(step, planning), request)
        plans[node.key] = _with_excluded(plan, dropped) if dropped else plan
    return plans


def run_step_targets(
    spec: CalibrationSpec, graph: LogicalWorkflowGraph, planning: PlanningContext
) -> dict[str, list[str]]:
    """The targets a run of ``spec`` gives its steps, by step key, before any barrier: a
    manual step its rounds', a two-qubit step the spec's pairs, or, when only the identity
    planner would plan it, the chip's couplings among the candidates. Any other step plans
    among the candidates."""
    given: dict[str, list[str]] = {}
    for node, step in zip(graph.nodes, spec.steps, strict=True):
        manual = step_manual_rounds(step)
        if manual is not None:
            # A qubit round names qubits; a pair round names (control, target) pairs.
            given[node.key] = list(
                dict.fromkeys(
                    item if isinstance(item, str) else TargetId.coupling(*item).id
                    for round_ in manual[1]
                    for item in round_
                )
            )
            continue
        if not isinstance(step, TwoQubitStep) or step.targets_from is not None:
            continue
        if spec.targets.kind == "pairs":
            given[node.key] = [
                TargetId.coupling(control, target).id
                for control, target in spec.targets.directed_pairs()
            ]
        elif (
            planning.topology is not None
            and planning.candidate_qids is not None
            and resolve_step_planner(
                "two_qubit",
                step.scheduler,
                planners=planning.planners,
                backend=planning.backend,
            ).name
            == "identity"
        ):
            # The identity planner runs only the targets it is given.
            given[node.key] = chip_couplings(planning.topology, planning.candidate_qids)
    return given


def _offered(
    given: Sequence[str] | None, candidates: frozenset[str] | None
) -> tuple[tuple[str, ...] | None, tuple[ExcludedTarget, ...]]:
    """The given targets still on candidate qubits (``None``: none were given), and why each
    other one is left out. ``candidates`` of ``None`` bound nothing; an empty set leaves
    out every given target."""
    if given is None:
        return None, ()
    if candidates is None:
        return tuple(given), ()
    offered: list[str] = []
    dropped: list[ExcludedTarget] = []
    for target in given:
        missing = sorted(set(TargetId(target).qubits) - candidates)
        if missing:
            dropped.append(ExcludedTarget(target, f"qubits {missing} are no longer candidates"))
        else:
            offered.append(target)
    return tuple(offered), tuple(dropped)


_NO_CANDIDATES = "no candidate qubit is left"


def _nothing_left(kind: str, topology: TopologyView | None) -> TargetPlan:
    """The plan of a step offered no target once every qubit was dropped: the targets the
    topology would offer it, each left out."""
    if topology is None:
        targets: tuple[str, ...] = ()
    elif kind == "two_qubit":
        targets = tuple(
            dict.fromkeys(f"{control}-{target}" for control, target in topology.couplings)
        )
    else:
        targets = tuple(dict.fromkeys(topology.qubits))
    return TargetPlan(
        (),
        excluded=tuple(ExcludedTarget(target, _NO_CANDIDATES) for target in targets),
        metadata={"planner": "none", "reason": _NO_CANDIDATES},
    )


def _with_excluded(plan: TargetPlan, excluded: tuple[ExcludedTarget, ...]) -> TargetPlan:
    return TargetPlan(
        selected_targets=plan.selected_targets,
        excluded=plan.excluded + excluded,
        priorities=plan.priorities,
        ordering_groups=plan.ordering_groups,
        batch_hints=plan.batch_hints,
        metadata=plan.metadata,
    )


def preview_spec_target_plans(
    spec: CalibrationSpec,
    *,
    planning: PlanningContext,
    step_targets: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, TargetPlan]:
    """The target plan each scheduled step would run with, by step key, before anything
    runs: what :func:`plan_spec_targets` makes, with no side effect. A step after a filter
    is previewed on the candidates of ``planning``: in the filter's segment its gates leave
    out the targets the filter drops, and a later segment is planned again once the filter
    ran (see :func:`~qdash.workflow.execution.segment_runner.run_spec`)."""
    return plan_spec_targets(spec, planning=planning, step_targets=step_targets)


def _reused_plan(
    earlier: TargetPlan,
    source: str,
    candidates: frozenset[str] | None,
    given: Sequence[str] | None = None,
    *,
    mark_source: bool = True,
) -> TargetPlan:
    """``earlier`` again, without the couplings on qubits no longer in ``candidates``
    (``None``: no bound; empty: every one) and, when the step was ``given`` targets, without
    those it was not given. ``mark_source`` records ``source`` as the plan's
    ``targets_from``."""
    reasons: dict[str, str] = {}
    for target in earlier.selected_targets:
        if candidates is not None:
            missing = sorted(set(TargetId(target).qubits) - candidates)
            if missing:
                reasons[target] = f"qubits {missing} were dropped after step {source!r} planned it"
                continue
        if given is not None and target not in given:
            reasons[target] = f"step {source!r} planned it, but it is not among the step's targets"
    selected = tuple(target for target in earlier.selected_targets if target not in reasons)
    excluded = earlier.excluded + tuple(
        ExcludedTarget(target, reason) for target, reason in reasons.items()
    )
    groups = earlier.ordering_groups
    if groups is not None:
        kept = tuple(group for g in groups if (group := tuple(t for t in g if t in selected)))
        groups = kept or None
    return TargetPlan(
        selected_targets=selected,
        excluded=excluded,
        priorities={t: rank for t, rank in earlier.priorities.items() if t in selected},
        ordering_groups=groups,
        batch_hints={t: hint for t, hint in earlier.batch_hints.items() if t in selected},
        metadata={**earlier.metadata, "targets_from": source}
        if mark_source
        else dict(earlier.metadata),
    )


def target_plan_summary(plan: TargetPlan) -> dict[str, Any]:
    """``plan`` as plain JSON: its selected targets, each excluded target with why, its
    ordering groups (``None``: no fixed order) and its metadata."""
    groups = plan.ordering_groups
    return {
        "selected_targets": list(plan.selected_targets),
        "excluded": [{"target": e.target, "reason": e.reason} for e in plan.excluded],
        "ordering_groups": None if groups is None else [list(group) for group in groups],
        "metadata": _json(plan.metadata),
    }


def _json(value: Any) -> Any:
    """``value`` with read-only mappings as dicts, sequences as lists, and anything else
    that is not plain JSON (a non-finite number included) as its text."""
    if isinstance(value, Mapping):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else value
        return [_json(item) for item in items]
    if value is None or isinstance(value, str | bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    return str(value)


def _check_rounds_on_candidates(
    key: str, step: CalibrationSpecStep, candidates: frozenset[str]
) -> None:
    """Refuse manual rounds that would run a qubit no longer a candidate: they are never
    planned again, so nothing else keeps a dropped qubit off the hardware."""
    manual = step_manual_rounds(step)
    if manual is None:
        return
    named = round_qids(manual[1])
    dropped = sorted(set(named) - candidates, key=named.index)
    if dropped:
        raise ValueError(
            f"step {key!r}: its manual rounds run qubits {dropped}, which are no longer "
            "candidates; remove them from the rounds"
        )


def _plans_after_earlier_steps(
    step: CalibrationSpecStep, planning: PlanningContext | None, *, cr_scheduled: bool
) -> bool:
    """Whether ``step``'s couplings are only known once every step before it ended.

    So it is for a two-qubit step a planner other than ``identity`` plans: it picks among the
    surviving qubits by their calibration. Couplings are known beforehand for manual rounds,
    for ``targets_from`` (the source step's) and, when a ``GenerateCRSchedule`` ran before
    (``cr_scheduled``), for a step that names no planner (the schedule's groups). It depends on
    the spec and its planners alone, never on results, so planning a run again splits it alike.
    """
    if planning is None or not isinstance(step, TwoQubitStep):
        return False
    if step.execution_mode == "manual" or step.targets_from is not None:
        return False
    if cr_scheduled and step.scheduler is None:
        return False
    return _planner(step, planning).name != "identity"


def lower_calibration_spec(
    spec: CalibrationSpec,
    *,
    step_targets: Mapping[str, Sequence[str]],
    task_registry: Mapping[str, type[BaseTask]],
    backend: BaseBackend | None = None,
    planning: PlanningContext | None = None,
    plans: Mapping[str, TargetPlan] | None = None,
    ran: Collection[str] = (),
    graph: LogicalWorkflowGraph | None = None,
    drop_from_rounds: bool = False,
) -> tuple[ExecutionSegment, ...]:
    """Lower ``spec`` (see :func:`lower_logical_graph`), taking each step's calls from it.

    ``step_targets`` gives each calibration step's targets by its node key (its step_id).
    Each call carries the settings V1 would run it with: the spec's
    ``default_run_parameters`` and ``task_parameters`` under the call's own settings. Each
    step runs its targets as its execution mode, rounds, cap and ``batch`` say (see
    :class:`StepExecution`); a step left to the step runtime needs no targets here.

    With ``planning``, every scheduled step runs the targets its planner selects (see
    :func:`plan_spec_targets`); ``plans`` are plans already made for this context, by step
    key, used as they are. Without it, a step that names a ``scheduler`` or reuses
    ``targets_from`` is refused: it has nothing to plan with. Manual rounds are never
    planned, so with candidate qubits in ``planning`` a step's rounds may name only
    candidates; the steps of ``ran`` (a run's, already run) are not checked again. With
    ``drop_from_rounds`` a qubit that is no candidate is left out of them instead, as a filter
    of their own segment would leave it out. Filters decide on the candidate qubits of
    ``planning``.

    A ``parallel_by_round`` step on the ``round`` policy runs one qubit of every MUX at a time,
    in rounds, when ``planning`` knows the MUXes and no call of the step measures several of
    its targets at once: such a call would be split by the rounds.

    Raises:
        ValueError: As :func:`lower_logical_graph` raises, a step needs planning without a
            ``planning`` context, a plan breaks its request, or a step not yet run lists
            manual rounds on a qubit that is no longer a candidate.
    """
    resolved_graph = resolve_logical_graph(spec, graph)
    if plans is None and planning is not None:
        plans = plan_spec_targets(
            spec,
            planning=planning,
            step_targets=step_targets,
            graph=resolved_graph,
        )
    planned = plans or {}
    step_targets = dict(step_targets)
    calls: dict[str, list[TaskCall]] = {}
    executions: dict[str, StepExecution] = {}
    cr_scheduled = False
    for node, step in zip(resolved_graph.nodes, spec.steps, strict=True):
        cr_scheduled = cr_scheduled or node.kind == "transform"
        if node.kind != "calibration" or _barrier_reason(node) is not None:
            continue
        needs_planning = isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep) and (
            step.scheduler is not None
            or (isinstance(step, TwoQubitStep) and step.targets_from is not None)
        )
        if planning is None and needs_planning:
            raise ValueError(
                f"step {node.key!r} names a scheduler or targets_from, which needs a "
                "planning context to lower"
            )
        representatives = (
            planning.mux_representatives
            if planning is not None
            and any(
                (task_cls := task_registry.get(call.name)) is not None and task_cls.is_mux_level
                for call in spec_step_calls(step)
            )
            else {}
        )
        execution = _step_execution(
            step, step_targets.get(node.key, ()), representatives, planned.get(node.key)
        )
        if _plans_after_earlier_steps(step, planning, cr_scheduled=cr_scheduled):
            execution = replace(execution, plan_after_earlier_steps=True)
        policy = _scheduling_policy(step)
        executions[node.key] = execution = replace(execution, scheduling_policy=policy)
        if execution.hardware_mode:
            continue
        calls[node.key] = [
            _resolved_call(call, step, spec, task_registry) for call in spec_step_calls(step)
        ]
        candidates = planning.candidate_qids if planning is not None else None
        if candidates is not None and node.key not in ran:
            if drop_from_rounds and execution.rounds is not None and _is_manual(step):
                listed = step_targets.get(node.key, ())
                gone = {q for t in listed for q in TargetId(t).qubits} - candidates
                executions[node.key] = _without(execution, gone)
                step_targets[node.key] = [t for t in listed if gone.isdisjoint(TargetId(t).qubits)]
            else:
                _check_rounds_on_candidates(node.key, step, candidates)
        if (
            planning is not None
            and policy == ROUND
            and isinstance(step, BringUpStep | OneQubitStep)
            and step.execution_mode == "parallel_by_round"
            and not measures_together(
                StepPlanInput(
                    step_id=node.key,
                    targets=(),
                    calls=tuple(calls[node.key]),
                    batch=execution.batch,
                    representatives=planning.mux_representatives,
                ),
                task_registry,
                backend=backend,
            )
        ):
            executions[node.key] = _in_mux_slot_rounds(execution, planning.qid_to_mux)
    return lower_logical_graph(
        resolved_graph,
        step_targets=step_targets,
        step_calls=calls,
        task_registry=task_registry,
        backend=backend,
        step_execution=executions,
        candidate_qids=planning.candidate_qids if planning is not None else None,
        mux_representatives=planning.mux_representatives if planning is not None else None,
    )
