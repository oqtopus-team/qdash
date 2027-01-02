"""Lower QDash's plugin contracts (``BaseTask``, ``BaseBackend``, ``TaskCall``) into core plans.

A plugin task already declares what it reads (``input_spec``), what it writes
(``output_spec``), and whether it can measure many targets in one call
(``batch_runner``). These helpers turn those declarations into a :class:`TaskSpec`, a
backend's wiring into a :class:`Device`, and a step's task calls into a
:class:`CalibrationPlan`, without touching the database or Prefect.

Store keys are ``(target, parameter)``: an input with ``qid_role="control"`` on coupling
``"0-1"`` reads ``("0", name)``; a ``"self"`` or ``"coupling"`` input reads the target
itself. Inputs use their stored ``parameter_name`` when one is declared. An output is
stored under every calibration parameter name it publishes (``publish_targets``, else its
own name), on the task's own target, as V1's ``ResultSaver`` persists it: a coupling
task's outputs are stored on the coupling, whatever ``qid_role`` they declare.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal

from qdash.plugin_sdk import (
    BaseTask,
    BatchCapability,
    BatchSpec,
    SessionModeCapability,
    TaskTypes,
)
from qdash.workflow.core.operation import Device, TargetId
from qdash.workflow.core.plan import (
    CalibrationPlan,
    OnFailure,
    PlanBuilder,
    TaskCall,
    TaskSpec,
    resolve_on_failure,
)
from qdash.workflow.planning.wiring import load_wiring

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.core.conditions import ConditionKind

__all__ = [
    "BarrierPlanInput",
    "FilterPlanInput",
    "PlanInput",
    "StepPlanInput",
    "device_from_backend",
    "measures_together",
    "output_refs",
    "plan_from_calls",
    "plan_from_steps",
    "task_spec_from_base_task",
]

_ROLE_SCOPES = {"control": "control.", "target": "target."}


def _ref(qid_role: str, name: str) -> str:
    return _ROLE_SCOPES.get(qid_role, "") + name


def input_refs(task_cls: type[BaseTask], name: str) -> tuple[str, ...]:
    """Every plan parameter reference input ``name`` of ``task_cls`` may read.

    These are the stored names the SDK's input resolution tries, in order: the
    ``parameter_name`` (or the key), then ``parameter_aliases``, then
    ``fallback_parameter_names``. A ``default_only`` input reads nothing.
    """
    spec = task_cls.input_spec[name]
    if spec.resolution == "default_only":
        return ()
    names = (spec.parameter_name or name, *spec.parameter_aliases, *spec.fallback_parameter_names)
    return tuple(dict.fromkeys(_ref(spec.qid_role, n) for n in names))


def _check_published_name(task_name: str, output: str, target: object) -> str:
    if not isinstance(target, str) or not target.strip():
        raise ValueError(f"{task_name}.{output} publishes an empty parameter name: {target!r}")
    if "." in target:
        # A dotted name would read as a reference scoped to another qubit's key.
        raise ValueError(
            f"{task_name}.{output} publishes {target!r}: a parameter name cannot contain '.'"
        )
    return target


def published_names(task_cls: type[BaseTask], name: str) -> tuple[str, ...]:
    """The calibration parameter names output ``name`` publishes, in declared order: its
    ``publish_targets``, else its own name. An undeclared output publishes as itself.

    Repeats are kept, so :func:`check_publish_collisions` refuses them as V1 does.

    Raises:
        ValueError: A declared name is empty or contains ``.`` (the scope syntax of a
            plan reference, which a parameter name cannot carry).
    """
    spec = task_cls.output_spec.get(name)
    if spec is None:
        return (name,)
    targets = tuple(spec.publish_targets) or (name,)
    return tuple(_check_published_name(task_cls.name, name, target) for target in targets)


def output_refs(task_cls: type[BaseTask], name: str) -> tuple[str, ...]:
    """The plan parameter references output ``name`` of ``task_cls`` is stored under: one
    per published name, on the task's own target.

    V1's ``ResultSaver`` stores every published output on the task's target (a coupling
    task's on the coupling); an output's ``qid_role`` names the qubit it describes, not
    where it is stored, so it scopes nothing here.

    Raises:
        ValueError: ``name`` is not a declared output (so it has nowhere to be stored), or
            a published name is invalid (see :func:`published_names`).
    """
    spec = task_cls.output_spec.get(name)
    if spec is None:
        raise ValueError(f"output {name!r} is not declared in {task_cls.name}.output_spec")
    return published_names(task_cls, name)


def check_publish_collisions(task_name: str, published: Mapping[str, Iterable[str]]) -> None:
    """Refuse a calibration parameter name published twice, as V1 does.

    ``published`` maps each output to the names it publishes. Like V1's
    ``expand_publish_targets``, the check is by name, whichever qubit each output is stored
    on, and a name one output lists twice is refused too.

    Raises:
        ValueError: A name is published more than once.
    """
    owners: dict[str, str] = {}
    for output, names in published.items():
        for target in names:
            owner = owners.get(target)
            if owner is not None:
                detail = f"{owner!r} twice" if owner == output else f"{owner!r} and {output!r}"
                raise ValueError(f"Multiple outputs publish to '{target}' in {task_name}: {detail}")
            owners[target] = output


_BATCH_KINDS: Final[dict[str, Literal["one_qubit", "two_qubit"]]] = {
    TaskTypes.QUBIT: "one_qubit",
    TaskTypes.COUPLING: "two_qubit",
}
_STEP_BATCH_HINT: Final = "batch:"
"""Batch hint prefix that keeps a batching step's ops in batches of their own step."""


def task_batch_spec(
    task_cls: type[BaseTask], params: dict[str, Any] | None = None
) -> BatchSpec | None:
    """The ``BatchSpec`` of ``task_cls``'s batch runner, read from a task built with
    ``params`` (by default none); ``None`` for a task without one.

    Raises:
        ValueError: The task or its runner cannot be built to read it.
    """
    if not task_cls.supports_batch_run():
        return None
    try:
        runner = (task_cls() if params is None else task_cls(params)).batch_runner
        spec = None if runner is None else runner.batch_spec
    except Exception as err:
        raise ValueError(f"{task_cls.name}: its batch runner cannot be read: {err}") from err
    return spec


def task_spec_from_base_task(
    task_cls: type[BaseTask],
    *,
    mode: str = "default",
    default_ttl_s: float | None = None,
    batch_capability: BatchCapability | None = None,
) -> TaskSpec:
    """The :class:`TaskSpec` a plugin task declares.

    Only qubit and coupling tasks are supported. A MUX-level task (one run on the MUX's
    representative, whose results are fanned out to its other qubits) is ``once_per_group``.

    A task without a batch runner is marked not fusable, so the engine never puts two of its
    targets in one hardware call. A task with one batches at most its runner's
    ``BatchSpec.max_targets`` targets, and at most ``batch_capability``'s bound for its kind
    when one is given (a backend that declares none is lowered with ``BatchCapability()``,
    one target per call); its ``disjoint_resources`` and ``mode`` come with it.
    Outputs are optional: a task may accept only some of its declared outputs, and the ones
    it leaves out are not stored. Each output writes every name it publishes (see
    :func:`output_refs`).

    Raises:
        ValueError: The task is not a qubit or coupling task, two of its outputs publish the
            same calibration parameter name, or its batch runner cannot be read.
    """
    if task_cls.task_type not in (TaskTypes.QUBIT, TaskTypes.COUPLING):
        raise ValueError(
            f"{task_cls.name}: the scheduler runs qubit and coupling tasks, not {task_cls.task_type!r}"
        )
    check_publish_collisions(
        task_cls.name, {name: published_names(task_cls, name) for name in task_cls.output_spec}
    )
    writes = [ref for name in task_cls.output_spec for ref in output_refs(task_cls, name)]
    repeated = sorted({ref for ref in writes if writes.count(ref) > 1})
    if repeated:
        raise ValueError(f"{task_cls.name}: outputs resolve to the same parameter {repeated}")
    batch = task_batch_spec(task_cls)
    bound: int | None = None
    if batch is not None:
        kind = _BATCH_KINDS[task_cls.task_type]
        # A runner declared for another kind of target batches nothing of this task.
        bound = batch.max_targets if batch.target_kind in ("any", kind) else 1
        if batch_capability is not None:
            bound = min(bound, batch_capability.max_targets_for(kind))
    return TaskSpec(
        name=task_cls.name,
        reads=tuple(
            dict.fromkeys(ref for name in task_cls.input_spec for ref in input_refs(task_cls, name))
        ),
        # One group per input, even a single name: two inputs may overlap (one's alias is
        # another's own name), and each must be checked by its own lookup order.
        read_groups=tuple(
            refs for name in task_cls.input_spec if (refs := input_refs(task_cls, name))
        ),
        writes=tuple(writes),
        output_writes=tuple((name, output_refs(task_cls, name)) for name in task_cls.output_spec),
        roles=("drive", "readout"),
        default_ttl_s=default_ttl_s,
        mode=mode,
        fusable=batch is not None,
        outputs_optional=True,
        max_batch_size=bound,
        disjoint_resources=batch is not None and batch.disjoint_resources,
        batch_mode=None if batch is None else batch.mode,
        once_per_group=task_cls.is_mux_level,
    )


def device_from_backend(
    backend: BaseBackend,
    qid_to_mux: Mapping[str, int],
    *,
    couplings: Iterable[tuple[str, str]] = (),
    chip_id: str | None = None,
) -> Device:
    """The :class:`Device` of a backend's chip wiring, with ``couplings`` as its topology.

    The wiring comes from the backend's ``load_wiring_ir(chip_id)``, or else from the
    ``wiring.yaml`` its :class:`~qdash.plugin_sdk.WiringCapability` names. Without either,
    every target stays unmapped, so each op runs alone on the whole chip: slow, but safe.
    """
    adjacency: dict[str, set[str]] = {}
    for a, b in couplings:
        adjacency.setdefault(a, set()).add(b)
        adjacency.setdefault(b, set()).add(a)
    frozen = {q: frozenset(n) for q, n in adjacency.items()}
    wiring_ir = load_wiring(backend, chip_id) if chip_id is not None else None
    if wiring_ir is None:
        muxes = {qid: TargetId.mux(mux_id).id for qid, mux_id in qid_to_mux.items()}
        return Device(f"{backend.name}-unmapped", {}, {}, frozen, muxes=muxes)
    return Device.from_wiring_ir(wiring_ir, qid_to_mux, adjacency=frozen, name=backend.name)


def _mode(backend: BaseBackend | None, task_name: str) -> str:
    capability = backend.get_capability(SessionModeCapability) if backend is not None else None
    if capability is None:
        return "default"
    return capability.task_mode(task_name) or capability.default_mode or "default"


def _plan_call(call: Any, *, continue_on_failure: bool = False) -> TaskCall:
    """A core :class:`TaskCall` from a core call or any QDash ``TaskCall``-shaped object.

    A QDash call without ``on_failure`` takes its step's ``continue_on_failure``.
    """
    if isinstance(call, TaskCall):
        return call
    run = call.run if hasattr(call, "run") else call.run_params
    return TaskCall(
        name=call.name,
        call_id=call.call_id,
        run=dict(run or {}),
        input=dict(call.input or {}),
        update_params=call.update_calibration_parameters is not False,
        on_failure=resolve_on_failure(call.on_failure, continue_on_failure=continue_on_failure),
    )


@dataclass(frozen=True)
class StepPlanInput:
    """One step of a multi-step plan: ``calls`` in order on each of ``targets``.

    ``targets`` are qubit IDs, or directed couplings such as ``"0-1"`` when
    ``is_two_qubit``. ``barrier_before`` / ``barrier_after`` make every op of the step wait
    for every op before it / every op after it wait for the step; without them, ops of
    consecutive steps wait only for the ops they read from or write over.
    ``continue_on_failure`` is the step's failure policy for a QDash call that sets no
    ``on_failure`` of its own.

    ``rounds``, when set, fix the order of ``targets`` (which they must name exactly): each
    round starts once every op before it ended, however it ended, and the step is isolated
    the same way from the ops before and after it. A failure then skips only what depends
    on it, as when V1 runs rounds.

    ``priorities`` and ``batch_hints`` give each target's ops a soft dispatch priority and
    batch affinity (see ``TaskRun.priority`` and ``TaskRun.batch_hint``); neither ever
    makes an op wait.

    ``batch`` controls native batching, always within the bounds of the task's
    ``BatchSpec`` and the backend's ``BatchCapability``: ``False`` keeps every op in a
    hardware call of its own (ops on independent hardware still run at once); ``True``
    requires every call to be batchable (a task with batch execution and no input
    overrides); ``None`` batches a call only when the backend batches its runner's mode
    unasked (``BatchCapability.auto_batch_modes``), both bounds exceed one, and it overrides
    no input. A batching step's ops share calls only with their own step's.

    A runner says with ``BatchSpec.grouping`` which targets gain from a shared call, for the
    run parameters of each call: ``"mux"`` batches the qubits of each MUX together with
    ``batch`` unset too, when ``representatives`` name the MUXes, and ``"none"`` never batches.
    """

    step_id: str
    targets: tuple[str, ...]
    calls: tuple[Any, ...]
    is_two_qubit: bool = False
    barrier_before: bool = False
    barrier_after: bool = False
    continue_on_failure: bool = False
    rounds: tuple[tuple[str, ...], ...] | None = None
    priorities: Mapping[str, int] | None = None
    batch_hints: Mapping[str, str] | None = None
    batch: bool | None = None
    representatives: Mapping[str, str] | None = None
    """Each target's MUX representative (its own, for a representative). A step with a
    MUX-level task needs one for every target: such a call runs on the representative, for the
    step's other targets of its MUX (see
    :meth:`~qdash.workflow.core.plan.PlanBuilder.add_sites`)."""


@dataclass(frozen=True)
class FilterPlanInput:
    """A filter of a multi-step plan: each qubit's later ops run only if the qubit passes.

    It reads what ``source_step`` did on the qubit, in this plan or earlier in the run:
    ``call_id`` alone, or every one of ``source_calls`` (the step's call IDs, in order); see
    :meth:`~qdash.workflow.core.plan.PlanBuilder.add_filter`, also for ``metric_call`` and
    ``metric_outputs``, which a metric filter on the whole step reads. ``targets`` are qubits
    to decide on besides those the plan's steps run on.
    """

    step_id: str
    kind: ConditionKind
    source_step: str
    source_calls: tuple[str, ...]
    call_id: str | None = None
    metric: str | None = None
    threshold: float | None = None
    metric_call: str | None = None
    metric_outputs: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class BarrierPlanInput:
    """A barrier of a multi-step plan: everything after it waits until everything before it
    ended, however it ended."""

    step_id: str


PlanInput = StepPlanInput | FilterPlanInput | BarrierPlanInput


def _step_specs(
    step: StepPlanInput,
    task_registry: Mapping[str, type[BaseTask]],
    backend: BaseBackend | None,
) -> tuple[list[TaskCall], dict[str, TaskSpec]]:
    """``step``'s calls and their task specs, after checking its targets and tasks."""
    kind = "coupling" if step.is_two_qubit else "qubit"
    for target in step.targets:
        if TargetId(target).kind != kind:
            raise ValueError(f"step {step.step_id!r}: target {target!r} is not a {kind}")
    if len(set(step.targets)) != len(step.targets):
        raise ValueError(f"step {step.step_id!r}: targets repeat: {list(step.targets)}")
    if step.rounds is not None:
        named = [target for round_ in step.rounds for target in round_]
        if sorted(named) != sorted(step.targets):
            raise ValueError(
                f"step {step.step_id!r}: rounds {[list(r) for r in step.rounds]} must name "
                f"its targets {list(step.targets)} once each"
            )
    plan_calls = [
        _plan_call(call, continue_on_failure=step.continue_on_failure) for call in step.calls
    ]
    # A backend that declares no BatchCapability measures one target per call.
    capability = (
        backend.get_capability(BatchCapability) or BatchCapability()
        if backend is not None
        else None
    )
    specs: dict[str, TaskSpec] = {}
    expected = TaskTypes.COUPLING if step.is_two_qubit else TaskTypes.QUBIT
    for call in plan_calls:
        task_cls = task_registry.get(call.name)
        if task_cls is None:
            raise ValueError(f"task {call.name!r} is not registered")
        if task_cls.task_type != expected:
            raise ValueError(f"{call.name} is a {task_cls.task_type} task, targets are {kind}s")
        if task_cls.is_mux_level:
            standalone = [t for t in step.targets if t not in (step.representatives or {})]
            if standalone:
                raise ValueError(
                    f"step {step.step_id!r}: MUX-level {call.name} cannot run on {standalone}, "
                    "which are in no MUX of the chip topology"
                )
        specs[call.name] = task_spec_from_base_task(
            task_cls, mode=_mode(backend, call.name), batch_capability=capability
        )
    groupings = {
        call.resolved_call_id: _grouping(task_registry[call.name], call) for call in plan_calls
    }
    if step.batch is False:
        plan_calls = [replace(call, fusable=False) for call in plan_calls]
    elif step.batch is None:
        plan_calls = [
            # An explicit fusable=False of the call always holds.
            replace(
                call,
                fusable=call.fusable
                and (
                    _batches_by_mux(step, call, groupings[call.resolved_call_id])
                    or _auto_batches(specs[call.name], call, capability, kind)
                ),
            )
            for call in plan_calls
        ]
    else:
        for call in plan_calls:
            if not specs[call.name].fusable:
                raise ValueError(
                    f"step {step.step_id!r}: batch=true, but {call.name} has no batch execution"
                )
            if len(call.input or {}) > 0:
                raise ValueError(
                    f"step {step.step_id!r}: batch=true, but call {call.resolved_call_id!r} "
                    "overrides inputs, which run per target"
                )
    plan_calls = [
        replace(call, fusable=False) if groupings[call.resolved_call_id] == "none" else call
        for call in plan_calls
    ]
    return plan_calls, specs


def _grouping(task_cls: type[BaseTask], call: TaskCall) -> str:
    """The ``BatchSpec.grouping`` of ``call``'s runner, under the call's run parameters."""
    # One the task does not declare is for the run of the op itself to refuse.
    run = {name: value for name, value in (call.run or {}).items() if name in task_cls.run_spec}
    params: dict[str, Any] = {"run": run}
    if call.run_defaults is not None:
        params["run_parameters"] = dict(call.run_defaults)
    spec = task_batch_spec(task_cls, params)
    return "none" if spec is None else spec.grouping


def _batches_by_mux(step: StepPlanInput, call: TaskCall, grouping: str) -> bool:
    """Whether ``call`` measures the qubits of each of ``step``'s MUXes together unasked."""
    return grouping == "mux" and bool(step.representatives) and len(call.input or {}) == 0


def _mux_hints(
    step: StepPlanInput, calls: Sequence[TaskCall], task_registry: Mapping[str, type[BaseTask]]
) -> dict[str, str]:
    """``step``'s batch hints, narrowed to one MUX each when it batches only because a call
    gains from measuring the qubits of a MUX together."""
    hints: dict[str, str] = dict(step.batch_hints or {})
    if step.batch is not None or not any(
        _batches_by_mux(step, call, _grouping(task_registry[call.name], call)) for call in calls
    ):
        return hints
    for target, representative in (step.representatives or {}).items():
        if target in step.targets:
            mux = f"mux:{representative}"
            hints[target] = f"{mux}/{hints[target]}" if target in hints else mux
    return hints


def measures_together(
    step: StepPlanInput,
    task_registry: Mapping[str, type[BaseTask]],
    *,
    backend: BaseBackend | None = None,
) -> bool:
    """Whether some call of ``step`` measures several of its targets in one hardware call: a
    MUX-level task, or one that may batch.

    Raises:
        ValueError: As :func:`plan_from_steps` refuses the step.
    """
    calls, specs = _step_specs(step, task_registry, backend)
    return any(
        specs[call.name].once_per_group
        or (
            call.fusable and specs[call.name].fusable and (specs[call.name].max_batch_size or 1) > 1
        )
        for call in calls
    )


def _auto_batches(
    spec: TaskSpec, call: TaskCall, capability: BatchCapability | None, kind: str
) -> bool:
    """Whether a call of a step that leaves ``batch`` unset batches: the backend batches
    its runner's mode unasked, its and the runner's bounds exceed one, and the call
    overrides no input (which applies per target)."""
    if capability is None or spec.batch_mode is None or len(call.input or {}) > 0:
        return False
    batch_kind = "two_qubit" if kind == "coupling" else "one_qubit"
    return (
        spec.batch_mode in capability.auto_batch_modes
        and capability.max_targets_for(batch_kind) > 1
        and (spec.max_batch_size or 1) > 1
    )


def plan_from_steps(
    steps: Sequence[PlanInput],
    task_registry: Mapping[str, type[BaseTask]],
    *,
    name: str = "workflow",
    backend: BaseBackend | None = None,
) -> CalibrationPlan:
    """One plan running ``steps`` in order, ordered only where they must be.

    Consecutive steps share one plan without barriers, so an op of a later step waits only
    for the earlier ops whose outputs it reads or overwrites (its target's, or for a
    coupling its control's and target's): a qubit that finished step 1 starts step 2 while
    slower qubits still run step 1. A step's ``barrier_before`` or ``barrier_after`` adds
    one barrier there, and ``rounds`` an ordering one before and after the step, as a
    :class:`BarrierPlanInput` does; adjacent requests share one, and requests at the start or
    end of the plan add none; a step without targets or calls runs nothing and neither
    separates steps nor places a barrier. Targets and calls are used as
    :func:`plan_from_calls` uses them.

    A :class:`FilterPlanInput` orders nothing: it gates the later ops of each target, which
    wait for what the filter reads on that target alone. After a barrier it decides once the
    barrier is done.

    Raises:
        ValueError: Two steps share a ``step_id``, a target does not match its step's
            ``is_two_qubit``, a target repeats within a step, a task is not registered, a
            task's type does not match its step's targets, or a MUX-level task has a target
            without a representative or in another round than its representative.
    """
    step_ids = [step.step_id for step in steps]
    repeated = sorted({step_id for step_id in step_ids if step_ids.count(step_id) > 1})
    if repeated:
        raise ValueError(f"steps repeat a step_id: {repeated}")
    builder = PlanBuilder(name)
    specs: dict[str, TaskSpec] = {}
    # The barrier no op runs after yet: another one there would order nothing more. Before the
    # first op nothing needs ordering at all.
    settled: OnFailure | None = "stop"
    pending: OnFailure | None = None
    explicit = False
    for step in steps:
        if isinstance(step, BarrierPlanInput):
            pending, explicit = _barrier(pending, "continue"), True
            continue
        if isinstance(step, FilterPlanInput):
            if explicit and pending is not None and settled not in ("stop", pending):
                # Placed before the filter, which then decides after it.
                builder.barrier(on_failure=pending)
                settled, pending, explicit = pending, None, False
            builder.add_filter(
                step.step_id,
                kind=step.kind,
                source_step=step.source_step,
                source_calls=step.source_calls,
                call_id=step.call_id,
                metric=step.metric,
                threshold=step.threshold,
                metric_call=step.metric_call,
                metric_outputs=step.metric_outputs,
                targets=step.targets,
            )
            continue
        calls, step_specs = _step_specs(step, task_registry, backend)
        specs |= step_specs
        if not (step.targets and calls):
            # Named all the same: a filter that reads it finds no result for any target.
            builder.add_sites(step.step_id, (), calls)
            continue
        isolated: OnFailure | None = "continue" if step.rounds is not None else None
        before = _barrier(pending, "stop" if step.barrier_before else None, isolated)
        if before is not None and settled not in ("stop", before):
            builder.barrier(on_failure=before)
        ranks, hints = step.priorities, step.batch_hints
        if any(call.fusable and specs[call.name].fusable for call in calls):
            # One hint keeps the step's batches its own; a planner's own hint (a slot, say)
            # narrows it to that group, so both hold: groups never mix, each one batches.
            native = f"{_STEP_BATCH_HINT}{step.step_id}"
            given = _mux_hints(step, calls, task_registry)
            hints = {
                target: f"{native}/{given[target]}" if target in given else native
                for target in step.targets
            }
        if step.rounds is None:
            builder.add_sites(
                step.step_id,
                step.targets,
                calls,
                priorities=ranks,
                batch_hints=hints,
                representatives=step.representatives,
            )
        else:
            builder.add_rounds(
                step.step_id,
                step.rounds,
                calls,
                priorities=ranks,
                batch_hints=hints,
                representatives=step.representatives,
            )
        settled, explicit = None, False
        pending = _barrier("stop" if step.barrier_after else None, isolated)
    return builder.build(specs)


def _barrier(*requests: OnFailure | None) -> OnFailure | None:
    """The one barrier that serves ``requests`` (``None``: none asked for): a stopping one
    when any asks to stop, since it orders as well."""
    if "stop" in requests:
        return "stop"
    return "continue" if "continue" in requests else None


def plan_from_calls(
    targets: Sequence[str],
    calls: Sequence[Any],
    task_registry: Mapping[str, type[BaseTask]],
    *,
    step_id: str = "step",
    backend: BaseBackend | None = None,
    is_two_qubit: bool = False,
) -> CalibrationPlan:
    """One step running ``calls`` in order on every target.

    ``targets`` are qubit IDs, or directed couplings such as ``"0-1"`` (control first) when
    ``is_two_qubit``; they are used exactly as given, never reversed, completed, or
    deduplicated into another order. ``calls`` may be core :class:`TaskCall` objects or
    QDash ``TaskCall`` models (``name``, ``call_id``, ``run``, ``input``, ``on_failure``,
    ``update_calibration_parameters``); a missing ``on_failure`` means ``"stop"``. Each
    task's mode comes from the backend's :class:`~qdash.plugin_sdk.SessionModeCapability`.

    Raises:
        ValueError: A target does not match ``is_two_qubit``, a target repeats, a task is
            not registered, or a task's type does not match the targets.
    """
    step = StepPlanInput(step_id, tuple(targets), tuple(calls), is_two_qubit=is_two_qubit)
    return plan_from_steps([step], task_registry, name=step_id, backend=backend)
