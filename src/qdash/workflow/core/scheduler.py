"""The admission scheduler: the only place that decides what may touch the hardware now.

A policy proposes batches; the scheduler admits an op into a batch only when every check passes:

* it is the op submitted under its ID and is ready: its read/write predecessors are done;
* every input is valid in the store from now through the batch's estimated end of
  acquisition;
* every resource claim fits (``exclusive``, ``count``, ``budget``, ``mode``), none is
  quarantined, and the batch respects the profile's size and compatibility;
* the crosstalk rule admits it next to everything already on the hardware.

A batch is checked first and only then held: the checks never change the scheduler, and once
they all pass its claims are taken in one step. An admitted op is ``running`` until the
executor reports its whole batch done with :meth:`Scheduler.complete_batch`, which releases the
batch's claims and ends every op in it at once: ``succeeded`` (its published values reach
the store), ``failed``, or ``ambiguous``. An op that cannot run because an upstream op did
not succeed is ``skipped``, and so is an op a gate excluded (see below). What ran is never replayed: only :meth:`Scheduler.cancel`, before
anything touched the hardware, returns ops to ``ready``.

A hardware failure whose effect is unknown (``ambiguous``) quarantines the physical
resources it held: nothing is replayed on them until an operator releases them, because a
measurement may have left the device in an unknown state. While anything is quarantined, an
op that would run alone on the whole chip (an unmapped site or role) is not admitted either.

An op with ``gate_ids`` also waits for those :class:`ConditionGate` conditions. Each gate is
decided once, in the same step that ends the last op it reads, from the outcomes and
outputs of this run alone. An eligible gate releases the ops waiting for it; one that
excludes its target skips them at once, so they never become ready, hold a resource, or
reach a backend. :attr:`Scheduler.excluded_ops` tells them from ops a failure skipped. A gate
reads only ops submitted before the ops it gates, so gates never close a cycle.

One hardware call may measure a group of targets on one op's behalf: the others' ops are
delegated (``TaskRun.measured_by``). A delegated op goes through its own dependencies and
gates but never becomes ready. Once it waits for nothing, its turn has come, and the op that
measures it, which claims the resources of the whole group, becomes ready when each of them
either had its turn or ended. Those that had it start with that op's batch
(``Batch.delegated``), and each ends with its own outcome; without one, it fails as the
measuring op did. When that op never runs, they fail after a failure, but end with no result,
which stops nothing, when a gate excluded it or the plan has no such op.

Resources are held by internal holder IDs (``#h<n>``), never by caller-visible batch IDs, so
no batch ID a caller chooses can release or reuse another batch's claims.

The scheduler never reads a clock: callers pass ``now``. The simulator and a live executor
drive the same scheduler.
"""

from __future__ import annotations

import hashlib
import json
import sys
from bisect import bisect_left, bisect_right, insort
from collections import deque
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from qdash.workflow.core.conditions import (
    DELEGATED,
    MISSING,
    ConditionGate,
    GateDecision,
    evaluate_gate,
)
from qdash.workflow.core.crosstalk import ActiveSet, CrosstalkRule, NoCrosstalk
from qdash.workflow.core.dependencies import DependencyTracker
from qdash.workflow.core.operation import (
    Batch,
    Device,
    HardwareProfile,
    ParamKey,
    TaskRun,
    check_limit,
)
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.policy import Context, PluginPolicy
from qdash.workflow.core.resources import (
    CHIP_SCOPE,
    SHARED_SCOPE,
    AdmissionError,
    Claim,
    ResourceSpec,
    ResourceTracker,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from qdash.workflow.core.policy import Policy

__all__ = [
    "UNSUCCESSFUL",
    "Admission",
    "AdmissionError",
    "Event",
    "EventLog",
    "OpOutcome",
    "OpStatus",
    "PolicyStallError",
    "Scheduler",
]

OpStatus = Literal["pending", "ready", "running", "succeeded", "failed", "skipped", "ambiguous"]
TERMINAL: frozenset[str] = frozenset({"succeeded", "failed", "skipped", "ambiguous"})
UNSUCCESSFUL: frozenset[str] = frozenset({"failed", "skipped", "ambiguous"})
IN_FLIGHT: frozenset[str] = frozenset({"running"})
_Ending = tuple[str, OpStatus, str]
"""An op to end: its ID, how it ends, and why."""
_Inputs = tuple[dict[ParamKey, int], "dict[ParamKey, Mapping[ParamKey, int]]"]
"""What an op was bound to: the version of each input, and what each was computed from."""
_NEW_HOLDER = "#new"
_SOLO = "solo:"
"""Prefix of the batch key of an op that shares no hardware call."""
_HELD_REFUSALS = frozenset({"busy", "mode", "capacity"})
"""Refusals a held resource causes: they last until that resource is released."""
"""Holder used to check claims for a batch not admitted yet; never generated."""
_STEP_CAP = "step-cap:"
"""Prefix of the internal ``count`` resource that caps how many ops of one step run at
once (see :func:`_step_cap_resources`)."""


def _step_cap_resources(step_ids: Iterable[str], taken: Collection[str]) -> dict[str, str]:
    """An internal resource name for each step, none of them in ``taken``.

    ``taken`` holds every name a physical or host resource may have. A name that is already
    one (a wiring resource called ``step-cap:cr``, say) gets a ``#n`` suffix instead, so a
    step cap never takes over a hardware resource, nor a hardware resource a step cap.
    """
    names: dict[str, str] = {}
    used = set(taken)
    for step_id in step_ids:
        name, suffix = f"{_STEP_CAP}{step_id}", 1
        while name in used:
            suffix += 1
            name = f"{_STEP_CAP}{step_id}#{suffix}"
        used.add(name)
        names[step_id] = name
    return names


_BATCH_BOUND = frozenset(
    {
        "batch_full",
        "in_flight_cap",
        "incompatible",
        "not_fusable",
        "same_qubit",
        "shared_resource",
        "stale_input",
    }
)
"""Refusals that depend on the batch an op would join: alone or in another, it may start.
Every other refusal holds for the rest of a dispatch, whose admissions only take more."""


@dataclass(frozen=True)
class _RefreshOrder:
    """The scheduler's view of submitted ops that a refresh writer orders itself against."""

    scheduler: Scheduler

    def unstarted(self, op_id: str) -> bool:
        return self.scheduler.status(op_id) in ("pending", "ready")

    def running(self, op_id: str) -> bool:
        return self.scheduler.status(op_id) in IN_FLIGHT

    def ancestors(self, op_id: str) -> set[str]:
        return self.scheduler.ancestors(op_id)


class PolicyStallError(RuntimeError):
    """The policy chose nothing although an op was admissible and nothing was running."""


@dataclass(frozen=True, slots=True)
class Admission:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


@dataclass(frozen=True)
class OpOutcome:
    """How one op of a finished batch ended, as the executor that ran it reports it.

    A ``succeeded`` op carries what it ``published``: the values its run stored at the
    authority (the database), under the keys the op declares; nothing for a call that only
    measures. A ``failed`` op carries its ``error``. ``delegated`` is for an op another target's
    call was to measure (``TaskRun.measured_by``) that got no result of its own: it ends like
    one nothing measured, which is no failure (see
    :data:`~qdash.workflow.core.conditions.DELEGATED`).

    ``outputs`` are what the op measured, by output name, whether or not it published them
    (``update_params=False`` publishes nothing): gates read them, and the store never does.
    """

    status: Literal["succeeded", "failed", "delegated"]
    published: Mapping[ParamKey, Any] = field(default_factory=dict)
    error: str = ""
    outputs: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    time: float
    kind: str
    op_ids: tuple[str, ...] = ()
    batch_id: str | None = None
    detail: str = ""


class EventLog:
    """Append-only record of every scheduler decision, for replay and profiling.

    ``max_events`` bounds memory on long runs: only the most recent events are kept, while
    ``seq`` keeps counting every event ever appended (:attr:`total`). ``None`` keeps all.
    """

    def __init__(self, *, max_events: int | None = None) -> None:
        check_limit("max_events", max_events)
        self.max_events = max_events
        self._events: deque[Event] = deque(maxlen=max_events)
        self._seq = 0

    @property
    def total(self) -> int:
        """How many events were ever appended, dropped ones included."""
        return self._seq

    def append(
        self,
        time: float,
        kind: str,
        op_ids: Iterable[str] = (),
        batch_id: str | None = None,
        detail: str = "",
    ) -> Event:
        event = Event(self._seq, time, kind, tuple(op_ids), batch_id, detail)
        self._seq += 1
        self._events.append(event)
        return event

    def __iter__(self) -> Iterator[Event]:
        return iter(self._events)

    def __len__(self) -> int:
        """How many events are retained."""
        return len(self._events)

    def of_kind(self, kind: str) -> tuple[Event, ...]:
        return tuple(e for e in self._events if e.kind == kind)

    def digest(self) -> str:
        rows = [
            (e.seq, round(e.time, 9), e.kind, e.op_ids, e.batch_id, e.detail) for e in self._events
        ]
        return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class _OpInfo:
    """Per-op constants, computed once at submit from the canonical op and never again."""

    device_claims: frozenset[Claim]
    claims: tuple[Claim, ...]
    """Device and host claims, unbound modes set to the op's own mode (the only one it runs in)."""
    key: str
    targets: int
    acquire_s: float
    blocking: tuple[tuple[str, str | None], ...] = ()
    """``(resource, mode)`` of each claim on an exclusive or mode resource: the ones a held
    resource blocks for every op claiming them alike (see ``Scheduler._park``)."""
    fusable: bool = False
    """Whether its batch key lets it share a hardware call with another op."""
    batch_limit: int = 1
    """The most ops a batch holding it may hold: the profile's bound, and its own."""
    exclusive: frozenset[str] = frozenset()
    """Its exclusive device resources, which a ``disjoint_resources`` batch may not share."""
    group: str = ""
    """Its MUX, else its target: the work a policy may want to finish together."""


@dataclass
class _OpState:
    op: TaskRun
    index: int
    info: _OpInfo
    preds: frozenset[str] = frozenset()
    order_only: frozenset[str] = frozenset()
    """Predecessors that only order it (write-after-read, write-after-write): it waits for
    them to end, however they end, and never stops for one that did not succeed."""
    status: OpStatus = "pending"
    waiting: int = 0
    wave: int = 0
    """How many calls the longest chain of ops before it holds (see ``Scheduler.wave``)."""
    attempts: int = 0
    batch_id: str | None = None
    reason: str = ""
    """Why the op ended unsuccessfully (failed, skipped, ambiguous), when known."""
    bound: dict[ParamKey, int] = field(default_factory=dict)
    bound_values: dict[ParamKey, Any] = field(default_factory=dict)
    bound_ancestry: dict[ParamKey, Mapping[ParamKey, int]] = field(default_factory=dict)
    """What each bound input was computed from: the store forgets it once one is replaced."""
    outputs: dict[ParamKey, Any] = field(default_factory=dict)
    unstored: bool = False
    """It published values the store refused: whatever ``on_failure`` says, its dependents
    never run on what the store still holds instead."""
    revoked: bool = False
    """An input was invalidated while it was measured with, so what it published is void."""
    measured: Mapping[str, Any] = field(default_factory=dict)
    """What it measured in this run, by output name, for the gates that read it."""
    unmeasured: bool = False
    """A delegated op that ended without a result, as nothing measured it."""
    inherits: frozenset[ParamKey] = frozenset()
    """The failed inputs of earlier plans a delegated op would be the first to write."""
    unwritten: frozenset[ParamKey] = frozenset()
    """What an unmeasured op was to write that the op before it had failed to: still failed,
    so no reader goes on after it."""


@dataclass
class _GateState:
    gate: ConditionGate
    decision: GateDecision
    waiting: int = 0
    """How many of the ops it reads have not ended."""
    dependents: list[str] = field(default_factory=list)
    """The ops submitted while it was pending, which wait for it."""


@dataclass
class _Running:
    batch: Batch
    started: float
    holder: str


def _count(counts: dict[Any, int], key: Any, delta: int) -> None:
    """Add ``delta`` to ``counts[key]``, dropping a key whose count reaches zero."""
    count = counts.get(key, 0) + delta
    if count > 0:
        counts[key] = count
    else:
        counts.pop(key, None)


def _may_fuse(first: TaskRun, other: TaskRun) -> bool:
    """Fusion rules no profile can relax: both ops fusable, same step, task and call id,
    mode, run parameters, input overrides, and publication: one hardware call either
    publishes every result or none, so a measurement-only op never shares it with a
    publishing one. A profile's batch key can only add restrictions."""
    return (
        first.fusable
        and other.fusable
        and first.step_id == other.step_id
        and first.task_name == other.task_name
        and first.call_id == other.call_id
        and first.mode == other.mode
        and first.run_key == other.run_key
        and first.update_params == other.update_params
    )


@dataclass
class _Candidate:
    """A batch being checked: what its ops claim together, held only once admitted."""

    batch_id: str
    mode: str
    ops: list[TaskRun] = field(default_factory=list)
    ids: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)
    """Ops left out for a reason no other batch of this dispatch avoids."""
    key: str = ""
    qubits: set[str] = field(default_factory=set)
    claims: list[Claim] = field(default_factory=list)
    amounts: dict[str, float] = field(default_factory=dict)
    modes: dict[str, str] = field(default_factory=dict)
    targets: int = 0
    acquire_s: float = 0.0
    expires_at: float = float("inf")
    limit: int | None = None
    """The most ops the batch may hold: the tightest ``_OpInfo.batch_limit`` of its ops."""
    exclusive: set[str] = field(default_factory=set)
    """The exclusive device resources its ops claim."""
    disjoint: bool = False
    """Whether its ops may share no exclusive device resource."""
    delegated: list[TaskRun] = field(default_factory=list)
    """The ops its ops measure for besides themselves."""
    overlapping: bool = False
    """Whether two of its ops already share an exclusive device resource: no op that needs
    disjoint resources may join it then, whatever order its ops joined in."""


class Scheduler:
    """Authoritative admission, phase tracking, and store commits for one run.

    ``max_events`` bounds the :class:`EventLog`.

    ``serial_modes`` is for a backend whose session serves one mode for the whole chip, so
    switching modes means waiting for every running batch and setting the session up again.
    Admission refuses a batch whose mode differs from a running batch's (``serial_mode``),
    and each dispatch offers its policy one mode at a time: while a batch runs, its mode;
    with nothing running, the last mode first, and another mode only when none of its ops
    can start (see :meth:`_mode_phases`).

    ``max_in_flight_ops`` caps how many ops run at once, over every running batch: a
    proposal larger than the room left starts as far as it fits. ``step_caps`` caps how many
    ops of one step run at once, by step ID: each op of a capped step claims one of the
    step's internal ``count`` resource, so the cap holds over every batch while the step
    shares the plan, and its dependencies, with the steps around it. That resource is named
    apart from every device and profile resource, so a cap never replaces, nor is replaced
    by, a hardware resource: the op claims both.
    """

    def __init__(
        self,
        device: Device,
        profile: HardwareProfile,
        *,
        store: ParamStore | None = None,
        crosstalk: CrosstalkRule | None = None,
        max_attempts: int = 3,
        max_events: int | None = None,
        serial_modes: bool = False,
        max_in_flight_ops: int | None = None,
        step_caps: Mapping[str, int] | None = None,
    ) -> None:
        check_limit("max_in_flight_ops", max_in_flight_ops)
        caps = dict(step_caps or {})
        for step_id, cap in caps.items():
            check_limit(f"step {step_id!r} cap", cap)
        self.max_in_flight_ops = max_in_flight_ops
        self.step_caps = caps
        self.device = device
        self.profile = profile
        self.store = store if store is not None else ParamStore()
        self.crosstalk: CrosstalkRule = crosstalk if crosstalk is not None else NoCrosstalk()
        self.max_attempts = max_attempts
        self.serial_modes = serial_modes
        self.last_mode: str | None = None
        """The mode of the batch admitted last."""
        self.events = EventLog(max_events=max_events)
        physical = {**device.resources, **profile.resource_specs()}
        taken = {
            *physical,
            CHIP_SCOPE,
            *(claim.resource for claims in device.wiring.values() for claim in claims),
        }
        self._step_cap_names = _step_cap_resources(caps, taken)
        capped = {
            name: ResourceSpec(name, "count", caps[step_id])
            for step_id, name in self._step_cap_names.items()
        }
        self.tracker = ResourceTracker({**physical, **capped})
        self.active = ActiveSet()
        self.busy_s: dict[str, float] = {}
        self.revision = 0
        self._deps = DependencyTracker()
        self._ops: dict[str, _OpState] = {}
        self._delegates: dict[str, tuple[str, ...]] = {}
        """The delegated ops each op measures for, by its ID."""
        self._succ: dict[str, list[str]] = {}
        self._ready: dict[str, None] = {}
        self._ready_ops: tuple[TaskRun, ...] | None = None
        """:meth:`ready_ops`, kept until the ready set changes."""
        self._ready_index: list[int] = []
        """The canonical indexes of the ready ops, kept sorted as ops come and go."""
        self._by_index: list[_OpState] = []
        self._ready_modes: dict[str, int] = {}
        self._ready_priorities: dict[int, int] = {}
        self._ready_fusable = 0
        """How many ready ops may share a hardware call with another (no ``solo:`` key)."""
        self._running_modes: dict[str, int] = {}
        """How many batches of each mode are in their hardware phase."""
        self._parked: dict[str, str] = {}
        """Ready ops a held resource blocks, each with that resource: until it is released,
        nothing can start them (holdings only grow meanwhile), so no policy is shown them."""
        self._parked_on: dict[str, dict[str, None]] = {}
        self._claimants: dict[str, dict[str, str | None]] = {}
        """Per resource, the ready ops that claim it, with the mode each claims (``None``
        for a claim of another kind): what one held resource blocks, found at once."""
        self._startable: tuple[TaskRun, ...] | None = None
        """:meth:`startable_ops`, kept until the ready or parked ops change."""
        self._started_groups: dict[str, int] = {}
        """How many ops of each MUX, or target in none, have started (see :meth:`started`)."""
        self._flying: set[str] = set()
        self._running: dict[str, _Running] = {}
        self._used_batch_ids: set[str] = set()
        self._unsuccessful: deque[str] = deque()
        self._gates: dict[str, _GateState] = {}
        self._gates_reading: dict[str, list[str]] = {}
        """Per op not ended yet, the gates that read it: what its end may decide."""
        self._decided_gates: deque[_GateState] = deque()
        """Gates decided whose dependents have not been released or skipped yet."""
        self._prior: dict[str, OpOutcome] = {}
        self._excluded: dict[str, GateDecision] = {}
        self._batch_seq = 0
        self._holder_seq = 0

    def submit(
        self,
        ops: Iterable[TaskRun],
        now: float = 0.0,
        *,
        refresh: bool = False,
        gates: Iterable[ConditionGate] = (),
        prior_outcomes: Mapping[str, OpOutcome] | None = None,
        failed_inputs: Collection[ParamKey] = (),
    ) -> None:
        """Append ops to the canonical order; dependencies follow from their reads/writes.

        Claims, batch key and costs are evaluated here, once, from the op as submitted; the
        scheduler never re-evaluates them, and only this exact op is admitted under its ID.

        ``refresh`` submits replacement producers for expired or invalidated keys: each is
        placed ahead of the readers of its keys that have not started yet (instead of
        waiting for them), and those readers wait for it, unless that would close a cycle.

        ``gates`` are the conditions the ops' ``gate_ids`` name, with any no op waits for. A
        gate may read ops that ran before this scheduler existed, in an earlier plan of the
        run: ``prior_outcomes`` says how they ended, and an op in neither counts as never run
        on its target. Without ``prior_outcomes`` such a gate is refused.

        ``failed_inputs`` are the keys an earlier plan of the run should have produced but did
        not: an op that reads one is skipped, as after a failure in its own plan, unless an op
        before it writes the key. A delegated op that nothing measures writes nothing.

        Raises:
            ValueError: An op or gate ID repeats, an op runs after or is gated by something
                unknown, a gate reads an unknown op or one submitted after an op it gates, or
                an op is measured by one not submitted with it. Nothing changed.
        """
        submitted = tuple(ops)
        delegated = self._delegated_ops(submitted)
        staged: list[tuple[TaskRun, _OpInfo]] = []
        seen: set[str] = set()
        for op in submitted:
            if op.op_id in self._ops or op.op_id in seen:
                raise ValueError(f"op {op.op_id!r} was already submitted")
            unknown = sorted(p for p in op.after if p not in self._ops and p not in seen)
            if unknown:
                raise ValueError(f"op {op.op_id!r} runs after unknown ops {unknown}")
            seen.add(op.op_id)
            staged.append((op, self._info(op, delegated.get(op.op_id, ()))))
        conditions = tuple(gates)
        self._check_gates([op for op, _ in staged], conditions, prior_outcomes)
        self._prior.update(prior_outcomes or {})
        self._add_gates(conditions, seen, now)
        self._delegates.update(
            {op_id: tuple(op.op_id for op in found) for op_id, found in delegated.items()}
        )
        unproduced = set(failed_inputs)
        for op, info in staged:
            if refresh:
                preds, moved = self._deps.add_refresh(op, _RefreshOrder(self))
            else:
                preds, moved = self._deps.add(op), ()
            state = _OpState(op, len(self._ops), info, preds, self._deps.order_only(op.op_id))
            self._ops[op.op_id] = state
            state.wave = self._wave(state)
            self._by_index.append(state)
            self.events.append(now, "submit", (op.op_id,), detail=",".join(sorted(preds)))
            blocked = not unproduced.isdisjoint(op.reads)
            if op.measured_by is not None:
                state.inherits = frozenset(unproduced & op.writes)
            unproduced -= op.writes
            for pred_id in sorted(preds, key=lambda p: self._ops[p].index):
                pred = self._ops[pred_id]
                if pred.status in TERMINAL:
                    blocked = blocked or not self._satisfies(pred, state)
                    continue
                state.waiting += 1
                self._succ.setdefault(pred_id, []).append(op.op_id)
            state.waiting += len(self._delegates.get(op.op_id, ()))
            for reader in moved:
                self._order_after(state, self._ops[reader])
            for gate_id in op.gate_ids:
                gate = self._gates[gate_id]
                if gate.decision.state == "pending":
                    state.waiting += 1
                    gate.dependents.append(op.op_id)
            if blocked or self._exclusion(op) is not None:
                self._end(self._block([op.op_id], now, cause="upstream"), now)
            elif state.waiting == 0 and (endings := self._proceed(state, now)):
                self._end(endings, now)
        self.revision += 1

    def _delegated_ops(self, ops: Sequence[TaskRun]) -> dict[str, list[TaskRun]]:
        """The delegated ops of ``ops``, by the op of them that measures them. One that names
        no op of the run is left out: nothing measures it."""
        places = {op.op_id: index for index, op in enumerate(ops)}
        found: dict[str, list[TaskRun]] = {}
        for index, op in enumerate(ops):
            if op.measured_by is None:
                continue
            place = places.get(op.measured_by)
            if op.measured_by in self._ops or (
                place is not None and (place > index or ops[place].measured_by is not None)
            ):
                raise ValueError(
                    f"op {op.op_id!r} is measured by {op.measured_by!r}, which must come before "
                    "it in the same plan and measure itself"
                )
            if place is not None:
                found.setdefault(op.measured_by, []).append(op)
        return found

    def _check_gates(
        self,
        ops: Sequence[TaskRun],
        gates: Sequence[ConditionGate],
        prior_outcomes: Mapping[str, OpOutcome] | None,
    ) -> None:
        """Refuse gates and gated ops that could never be decided (see :meth:`submit`)."""
        new = {gate.gate_id: gate for gate in gates}
        repeated = sorted(set(new) & set(self._gates))
        if repeated or len(new) != len(gates):
            raise ValueError(f"gates were already submitted or repeat: {repeated or sorted(new)}")
        staged = {op.op_id for op in ops}
        clashing = sorted(
            op_id for op_id in prior_outcomes or {} if op_id in staged or op_id in self._ops
        )
        if clashing:
            raise ValueError(f"prior outcomes name ops of this run's plan: {clashing}")
        if prior_outcomes is None:
            unknown = sorted(
                {
                    op_id
                    for gate in gates
                    for op_id in gate.reads
                    if op_id not in staged and op_id not in self._ops and op_id not in self._prior
                }
            )
            if unknown:
                raise ValueError(f"gates read ops {unknown}, which have no outcome to read")
        later = set(staged)
        for op in ops:
            for gate_id in op.gate_ids:
                gate = new.get(gate_id)
                if gate is None:
                    if gate_id not in self._gates:
                        raise ValueError(f"op {op.op_id!r} needs unknown gate {gate_id!r}")
                    continue
                ahead = sorted(later.intersection(gate.reads))
                if ahead:
                    raise ValueError(
                        f"op {op.op_id!r} needs gate {gate_id!r}, which reads {ahead}, not "
                        "submitted before it"
                    )
            later.discard(op.op_id)

    def _add_gates(
        self, gates: Iterable[ConditionGate], staged: Collection[str], now: float
    ) -> None:
        """Keep ``gates``, each counting the ops it waits for (``staged`` ones, about to be
        submitted, included), and decide those that wait for none."""
        for gate in gates:
            pending = GateDecision(gate.gate_id, gate.filter_id, gate.target, "pending")
            state = self._gates[gate.gate_id] = _GateState(gate, pending)
            for op_id in gate.reads:
                found = self._ops.get(op_id)
                if op_id in staged or (found is not None and found.status not in TERMINAL):
                    state.waiting += 1
                    self._gates_reading.setdefault(op_id, []).append(gate.gate_id)
            if state.waiting == 0:
                self._decide(state, now)

    def _decide(self, state: _GateState, now: float) -> None:
        """Decide a gate everything it reads ended for; its dependents follow in
        :meth:`_advance`."""
        statuses: dict[str, str] = {}
        outputs: dict[str, Mapping[str, Any]] = {}
        for op_id in state.gate.reads:
            own, prior = self._ops.get(op_id), self._prior.get(op_id)
            if own is not None and own.unmeasured:
                statuses[op_id] = DELEGATED
            elif own is not None:
                statuses[op_id], outputs[op_id] = own.status, own.measured
            elif prior is not None:
                statuses[op_id], outputs[op_id] = prior.status, prior.outputs
            else:
                statuses[op_id] = MISSING
        state.decision = decision = evaluate_gate(state.gate, statuses, outputs)
        detail = f"{decision.gate_id}: {decision.state}"
        if decision.reason:
            detail = f"{detail} ({decision.reason})"
        self.events.append(now, "gate", detail=detail)
        self._decided_gates.append(state)

    def _note_end(self, op_id: str, now: float) -> None:
        """Decide every gate that was waiting for ``op_id`` alone, which just ended."""
        for gate_id in self._gates_reading.pop(op_id, ()):
            state = self._gates[gate_id]
            state.waiting -= 1
            if state.waiting == 0:
                self._decide(state, now)

    def _apply_gate(self, gate: _GateState, now: float) -> list[_Ending]:
        """Release the ops that waited for a decided ``gate``, or skip them if it excluded
        its target; what ends with them is returned, for the caller to end.

        An op a failure skipped while the gate was still waiting (for a barrier, say) is
        recorded as excluded all the same: when the gate decides changes nothing it leaves out.
        """
        waiting = [op_id for op_id in gate.dependents if self._ops[op_id].status == "pending"]
        skipped = [op_id for op_id in gate.dependents if self._ops[op_id].status == "skipped"]
        gate.dependents.clear()
        endings: list[_Ending] = []
        excluded = gate.decision.state == "excluded"
        for op_id in skipped:
            if excluded and op_id not in self._excluded:
                self._exclude(self._ops[op_id], gate.decision, now)
            endings += self._unmeasured(self._ops[op_id])
        if excluded:
            return endings + self._block(waiting, now, cause=gate.decision.gate_id)
        for op_id in waiting:
            endings += self._arrived(self._ops[op_id], now)
        return endings

    def _arrived(self, state: _OpState, now: float) -> list[_Ending]:
        """Count off one of the things a pending op waits for, and let it go on after the
        last one (see :meth:`_proceed`)."""
        state.waiting -= 1
        return self._proceed(state, now) if state.waiting == 0 else []

    def _proceed(self, state: _OpState, now: float) -> list[_Ending]:
        """Let a pending op that waits for nothing go on: it becomes ready, a barrier ends,
        and a delegated op had its turn, so the op that measures it waits for one less. What
        ends with it is returned, for the caller to end."""
        op = state.op
        if op.is_barrier:
            return [(op.op_id, "succeeded", "barrier")]
        if op.measured_by is None:
            self._set(state, "ready")
            return []
        measuring = self._ops.get(op.measured_by)
        if measuring is None:
            return [(op.op_id, "succeeded", f"not measured: no op {op.measured_by}")]
        if measuring.status in TERMINAL:
            return self._unmeasured(measuring)
        return self._arrived(measuring, now)

    def _had_turn(self, measuring: _OpState) -> list[_OpState]:
        """The delegated ops of ``measuring`` that wait for nothing but it."""
        found = (self._ops.get(op_id) for op_id in self._delegates.get(measuring.op.op_id, ()))
        return [s for s in found if s is not None and s.status == "pending" and s.waiting == 0]

    def _unmeasured(self, measuring: _OpState) -> list[_Ending]:
        """How the delegated ops that had their turn end, now that ``measuring`` ended without
        measuring them: as it did, or with no result when a gate excluded it. They still wait
        while one of its gates is undecided: it may yet be excluded."""
        op = measuring.op
        if op.op_id not in self._delegates:
            return []
        if any(self._gates[gate_id].decision.state == "pending" for gate_id in op.gate_ids):
            return []
        status: OpStatus = "succeeded" if op.op_id in self._excluded else "failed"
        note = f"not measured: {op.op_id} {measuring.reason or measuring.status}"
        return [(state.op.op_id, status, note) for state in self._had_turn(measuring)]

    def _exclude(self, state: _OpState, decision: GateDecision, now: float) -> None:
        """Record that ``decision``, not a failure, left a skipped op out."""
        op_id = state.op.op_id
        self._excluded[op_id] = decision
        state.reason = f"excluded by {decision.gate_id}: {decision.reason}"
        self.events.append(now, "excluded", (op_id,), detail=decision.gate_id)

    def _exclusion(self, op: TaskRun) -> GateDecision | None:
        """The decision of the first gate that excludes ``op``, if any."""
        decisions = (self._gates[gate_id].decision for gate_id in op.gate_ids)
        return next((decision for decision in decisions if decision.state == "excluded"), None)

    def gate_decisions(self) -> dict[str, GateDecision]:
        """What each gate decided so far, by gate ID, in submission order."""
        return {gate_id: state.decision for gate_id, state in self._gates.items()}

    @property
    def excluded_ops(self) -> dict[str, GateDecision]:
        """The ops skipped because a gate excluded their target, each with the decision, in
        the order they were skipped. No other skipped op is here: those follow a failure."""
        return dict(self._excluded)

    def _order_after(self, writer: _OpState, reader: _OpState) -> None:
        """Make an unstarted ``reader`` wait for refresh ``writer``, or, if the reader is
        already among the writer's ancestors, keep the writer waiting for the reader."""
        measuring = self._ops.get(reader.op.measured_by or "")
        if measuring is not None and reader.status == "pending" and reader.waiting == 0:
            # Its turn had come; now it waits again, and so does the op that measures it.
            measuring.waiting += 1
            if measuring.status == "ready":
                self._set(measuring, "pending")
        if reader.op.op_id in self.ancestors(writer.op.op_id):
            writer.preds |= {reader.op.op_id}
            writer.waiting += 1
            self._succ.setdefault(reader.op.op_id, []).append(writer.op.op_id)
            return
        reader.preds |= {writer.op.op_id}
        reader.waiting += 1
        self._succ.setdefault(writer.op.op_id, []).append(reader.op.op_id)
        if reader.status == "ready":
            self._set(reader, "pending")

    def ancestors(self, op_id: str) -> set[str]:
        """Every unfinished op ``op_id`` transitively waits for, through its gates too."""
        stack = self._unfinished_upstream(op_id)
        seen: set[str] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self._unfinished_upstream(current))
        return seen

    def _unfinished_upstream(self, op_id: str) -> list[str]:
        """The unfinished ops ``op_id`` waits for itself: its predecessors, the delegated ops
        whose turn has not come, and what its undecided gates read."""
        state = self._ops[op_id]
        found = [p for p in state.preds if self._ops[p].status not in TERMINAL]
        found += self._awaited(op_id)
        for gate_id in state.op.gate_ids:
            gate = self._gates[gate_id]
            if gate.decision.state == "pending":
                found += [
                    p
                    for p in gate.gate.reads
                    if p in self._ops and self._ops[p].status not in TERMINAL
                ]
        return found

    def _awaited(self, op_id: str) -> list[str]:
        """The delegated ops ``op_id`` measures for whose turn has not come."""
        found = (self._ops.get(other) for other in self._delegates.get(op_id, ()))
        return [
            s.op.op_id for s in found if s is not None and s.status == "pending" and s.waiting > 0
        ]

    def _info(self, op: TaskRun, delegated: Sequence[TaskRun] = ()) -> _OpInfo:
        """``op``'s constants. It claims the device resources of every site it measures; the
        host's only for its own, as it is the one the backend acquires."""
        group = dict.fromkeys(site for member in (op, *delegated) for site in member.sites)
        device_claims = self.device.op_claims(replace(op, sites=tuple(group)) if delegated else op)
        host_claims = tuple(self.profile.host_claims(op))
        internal = set(self._step_cap_names.values())
        clashing = sorted(
            claim.resource for claim in (*device_claims, *host_claims) if claim.resource in internal
        )
        if clashing:
            # Only a claim made up after the scheduler named its caps can get here.
            raise ValueError(f"op {op.op_id!r} claims {clashing}, which name step caps")
        cap_name = self._step_cap_names.get(op.step_id)
        step_claims = (Claim(cap_name, 1.0),) if cap_name is not None and not op.is_barrier else ()
        claims: list[Claim] = []
        for raw in sorted(
            (*device_claims, *host_claims, *step_claims),
            key=lambda c: (c.resource, c.mode or "", c.amount),
        ):
            unbound = raw.mode is None and self.tracker.spec(raw.resource).kind == "mode"
            claims.append(Claim(raw.resource, raw.amount, op.mode) if unbound else raw)
        key = self.profile.batch_compatibility_key(op)
        return _OpInfo(
            device_claims=device_claims,
            claims=tuple(claims),
            key=key,
            targets=max(1, len(op.qubits)),
            acquire_s=self.profile.acquire_s(op),
            blocking=tuple(
                (claim.resource, claim.mode)
                for claim in claims
                if self.tracker.spec(claim.resource).kind in ("exclusive", "mode")
            ),
            fusable=not key.startswith(_SOLO),
            batch_limit=min(self.profile.max_batch_for(op), op.max_batch_size or sys.maxsize),
            exclusive=frozenset(
                claim.resource
                for claim in device_claims
                if self.tracker.spec(claim.resource).kind == "exclusive"
            ),
            group=self.device.mux_of(op) or ",".join(op.sites),
        )

    def state(self, op_id: str) -> _OpState | None:
        return self._ops.get(op_id)

    def status(self, op_id: str) -> OpStatus:
        return self._ops[op_id].status

    def ops(self) -> tuple[TaskRun, ...]:
        return tuple(s.op for s in self._ops.values())

    def index(self, op_id: str) -> int:
        return self._ops[op_id].index

    def writer_op(self, key: ParamKey) -> TaskRun | None:
        """The op that writes ``key`` last in the logical (serial) order; a refresh writer
        placed ahead of a read-modify-write op is not it."""
        writer = self._deps.writer_of(key)
        return self._ops[writer].op if writer is not None else None

    def _wave(self, state: _OpState) -> int:
        """One more than the latest op ``state`` follows, by data, order or a gate; a barrier
        is no call, so it adds none."""
        before = set(state.preds)
        for gate_id in state.op.gate_ids:
            before.update(self._gates[gate_id].gate.reads)
        found = [self._ops[op_id] for op_id in before if op_id in self._ops]
        return max((s.wave + (not s.op.is_barrier) for s in found), default=0)

    def wave(self, op_id: str) -> int:
        """How deep ``op_id`` is in the plan: 0 for an op that follows none, else one more
        than the deepest call it follows. The calls of one step count up along each target."""
        return self._ops[op_id].wave

    def running_wave(self) -> int | None:
        """The lowest :meth:`wave` of the running ops; ``None`` when nothing runs."""
        return min((self._ops[op_id].wave for op_id in self._flying), default=None)

    def started(self, op_id: str) -> bool:
        """Whether an op of the same MUX (or, in none, on the same target) as ``op_id`` has
        started already."""
        return self._started_groups.get(self._ops[op_id].info.group, 0) > 0

    def batch_limit(self, op_id: str) -> int:
        """The most ops a batch holding ``op_id`` may have: the profile's bound, and its own."""
        return self._ops[op_id].info.batch_limit

    def claims_of(self, op_id: str) -> tuple[tuple[Claim, ...], frozenset[str]]:
        """What submitted ``op_id`` claims, and which of those are exclusive device resources."""
        info = self._ops[op_id].info
        return info.claims, info.exclusive

    def bound_inputs(self, op_id: str) -> dict[ParamKey, Any]:
        """Input values ``op_id`` was bound to at admission."""
        return dict(self._ops[op_id].bound_values)

    def outputs(self, op_id: str) -> dict[ParamKey, Any]:
        return dict(self._ops[op_id].outputs)

    def ready_ops(self) -> tuple[TaskRun, ...]:
        """Ops whose predecessors are done, in canonical order."""
        if self._ready_ops is None:
            by_index = self._by_index
            self._ready_ops = tuple(by_index[i].op for i in self._ready_index)
        return self._ready_ops

    def ready_modes(self) -> frozenset[str]:
        """The modes of the ready ops."""
        return frozenset(self._ready_modes)

    def ready_fusable(self) -> bool:
        """Whether some ready op may share a hardware call with another: without one, every
        op runs alone whatever the profile's batch size."""
        return self._ready_fusable > 0

    def ready_priorities_uniform(self) -> bool:
        """Whether every ready op has one ``priority``: canonical order is priority order."""
        return len(self._ready_priorities) <= 1

    def iter_ready(self) -> Iterator[TaskRun]:
        """The ready ops in canonical order, read lazily: an op that leaves the ready set
        meanwhile (admitted, say) moves no other one past the reader."""
        order, by_index = self._ready_index, self._by_index
        last = -1
        while True:
            position = bisect_right(order, last)
            if position >= len(order):
                return
            last = order[position]
            yield by_index[last].op

    def iter_startable(self, modes: frozenset[str] | None = None) -> Iterator[TaskRun]:
        """:meth:`startable_ops` of ``modes`` (``None``: any), read lazily: a caller that
        needs a few reads a few, never every ready op, and it ends once every ready op is
        parked (see :meth:`may_start`)."""
        parked, ready = self._parked, self._ready
        for op in self.iter_ready():
            if len(parked) >= len(ready):
                return
            if op.op_id in parked or (modes is not None and op.mode not in modes):
                continue
            yield op

    def startable_ops(self) -> tuple[TaskRun, ...]:
        """Ready ops, in canonical order, but for those a held resource was found to block
        (see :meth:`may_start`): those wait until it is released."""
        if self._startable is None:
            parked = self._parked
            self._startable = (
                tuple(op for op in self.ready_ops() if op.op_id not in parked)
                if parked
                else self.ready_ops()
            )
        return self._startable

    def _park(self, op_id: str, reason: str) -> None:
        """Hide ready ``op_id`` until the resource ``reason`` names is released, when a
        held resource blocks it; any other reason may pass by itself, so it stays shown.

        Every other ready op that resource blocks alike is parked with it: one an exclusive
        resource held by others blocks, or one claiming a mode resource held in another
        mode."""
        kind, _, resource = reason.partition(":")
        # An op at odds with itself (two modes of one resource, more than its capacity)
        # waits on no release: it is not parked, as nothing would show it again.
        if kind not in _HELD_REFUSALS or not self.tracker.is_held(resource):
            return
        blocked: list[str] = [op_id]
        claimants = self._claimants.get(resource, {})
        if kind == "busy":
            blocked.extend(claimants)
        elif kind == "mode":
            held = self.tracker.mode(resource)
            blocked.extend(other for other, mode in claimants.items() if mode != held)
        waiting = self._parked_on.setdefault(resource, {})
        for other in blocked:
            if other not in self._parked:
                self._parked[other] = resource
                waiting[other] = None
        self._startable = None

    def _unpark(self, op_id: str) -> None:
        resource = self._parked.pop(op_id, None)
        if resource is not None:
            waiting = self._parked_on.get(resource)
            if waiting is not None:
                waiting.pop(op_id, None)
                if not waiting:
                    del self._parked_on[resource]
            self._startable = None

    def _released(self, resources: Iterable[str]) -> None:
        """Show again the ops parked on ``resources``, which were just released."""
        for resource in resources:
            waiting = self._parked_on.pop(resource, None)
            if waiting is not None:
                for op_id in waiting:
                    self._parked.pop(op_id, None)
                self._startable = None

    @property
    def in_flight(self) -> int:
        return len(self._flying)

    @property
    def hardware_in_flight(self) -> int:
        return len(self._running)

    @property
    def is_done(self) -> bool:
        return all(s.status in TERMINAL for s in self._ops.values())

    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for state in self._ops.values():
            found[state.status] = found.get(state.status, 0) + 1
        return found

    def relevant_reads(self, op: TaskRun, present: Callable[[ParamKey], bool]) -> list[ParamKey]:
        """The reads that decide ``op``'s inputs, given which keys ``present`` says hold a
        value: every plain read, and in each alternatives group the keys up to and
        including the first present one. Lower-priority alternatives are shadowed, as the
        SDK's input lookup ignores them."""
        grouped = {key for group in op.alternatives for key in group}
        relevant = {key for key in op.reads if key not in grouped}
        for group in op.alternatives:
            for key in group:
                relevant.add(key)
                if present(key):
                    break
        return sorted(relevant)

    def _present(self, key: ParamKey) -> bool:
        return self.store.value(key) is not None

    def input_window(self, op: TaskRun) -> tuple[float, float]:
        """``(latest valid_from, earliest expires_at)`` of the op's recorded inputs.

        An invalidated input makes the window end at ``-inf``; a missing input (never
        written) is an external value and does not narrow it; a shadowed lower-priority
        alternative does not count.
        """
        start, until = float("-inf"), float("inf")
        for key in self.relevant_reads(op, self._present):
            record = self.store.current(key)
            if record is None:
                continue
            if record.invalidated_by is not None:
                return start, float("-inf")
            start = max(start, record.valid_from)
            if record.expires_at is not None:
                until = min(until, record.expires_at)
        return start, until

    def _bound_relevant(self, state: _OpState) -> list[ParamKey]:
        """The reads that decided ``state``'s inputs when it was bound at admission."""
        bound = state.bound_values
        return self.relevant_reads(state.op, lambda key: bound.get(key) is not None)

    def batch_inputs_changed(self, batch_id: str) -> bool:
        """Whether an input a running batch was bound to has a newer version or was
        invalidated since admission."""
        batch = self._running[batch_id].batch
        return any(self._stale_inputs(self._ops[op.op_id]) for op in batch.every_op)

    def batch_bound_inputs_valid(self, batch_id: str, now: float) -> bool:
        """Whether a running batch may still be measured at ``now`` with what it was bound to.

        Every bound input must still be the current, non-invalidated version and must stay
        valid from ``now`` through the end of the fused batch's acquisition, the same horizon
        admission checks, so a caller that rechecks right after admitting never cancels.
        """
        if self.batch_inputs_changed(batch_id):
            return False
        batch = self._running[batch_id].batch
        infos = [self._ops[op.op_id].info for op in batch.ops]
        horizon = now + self.profile.acquire_end_s(
            sum(info.targets for info in infos), max(info.acquire_s for info in infos)
        )
        for op in batch.every_op:
            for key in self._bound_relevant(self._ops[op.op_id]):
                record = self.store.current(key)
                if record is None:
                    continue
                if record.valid_from > now:
                    return False
                if record.expires_at is not None and record.expires_at <= horizon:
                    return False
        return True

    def batch_relevant_reads(self, batch_id: str) -> tuple[ParamKey, ...]:
        """The reads that decided a running batch's inputs when it was bound (shadowed
        alternatives excluded)."""
        batch = self._running[batch_id].batch
        return tuple(
            dict.fromkeys(
                key for op in batch.every_op for key in self._bound_relevant(self._ops[op.op_id])
            )
        )

    def batch_latest_start(self, batch_id: str) -> float | None:
        """The time from which a running batch may no longer start measuring: at or after
        it, :meth:`batch_bound_inputs_valid` fails, since a bound input expires before the
        batch's acquisition would end. ``None`` when no bound input expires."""
        batch = self._running[batch_id].batch
        infos = [self._ops[op.op_id].info for op in batch.ops]
        acquisition = self.profile.acquire_end_s(
            sum(info.targets for info in infos), max(info.acquire_s for info in infos)
        )
        ends = [
            record.expires_at
            for key in self.batch_relevant_reads(batch_id)
            if (record := self.store.current(key)) is not None and record.expires_at is not None
        ]
        return min(ends) - acquisition if ends else None

    def new_batch_id(self) -> str:
        """A batch ID no admitted batch has used."""
        while True:
            self._batch_seq += 1
            batch_id = f"b{self._batch_seq}"
            if batch_id not in self._used_batch_ids:
                return batch_id

    def _place(self, candidate: _Candidate, op: TaskRun, now: float) -> str | None:
        """Add ``op`` to ``candidate`` if every check passes, or return why not. Nothing of
        the scheduler changes: the candidate only records what the batch would claim."""
        state = self._ops.get(op.op_id)
        if state is None or state.status != "ready":
            return "not_ready"
        if state.op is not op and state.op != op:
            return "mismatch"
        op, info = state.op, state.info
        if op.mode != candidate.mode:
            return "mode_mismatch"
        if op.op_id in candidate.ids:
            return "duplicate"
        if self._at_cap(candidate):
            return "in_flight_cap"
        if candidate.ops:
            if len(candidate.ops) >= min(candidate.limit or 1, info.batch_limit):
                return "batch_full"
            if info.key != candidate.key:
                return "incompatible"
            if not _may_fuse(candidate.ops[0], op):
                return "not_fusable"
            if not candidate.qubits.isdisjoint(self.group_qubits(op)):
                return "same_qubit"
            shares = not candidate.exclusive.isdisjoint(info.exclusive)
            if (candidate.disjoint and shares) or (
                op.disjoint_resources and (shares or candidate.overlapping)
            ):
                return "shared_resource"
        elif self.serial_modes and any(m != op.mode for m in self._running_modes):
            return "serial_mode"
        reason = self.tracker.check(
            _NEW_HOLDER, info.claims, pending=candidate.amounts, pending_modes=candidate.modes
        )
        if reason is not None:
            return reason
        valid_from, input_until = self.input_window(op)
        if valid_from > now:
            return "future_input"
        targets = candidate.targets + info.targets
        acquire_s = max(candidate.acquire_s, info.acquire_s)
        horizon = now + self.profile.acquire_end_s(targets, acquire_s)
        delegated: list[TaskRun] = []
        for member in self._had_turn(state):
            member_from, member_until = self.input_window(member.op)
            if member_from > now:
                return "future_input"
            # One whose input cannot be used is not measured for; the others still are.
            if member_until > horizon:
                delegated.append(member.op)
                input_until = min(input_until, member_until)
        expires_at = min(candidate.expires_at, input_until)
        if expires_at <= horizon:
            return "stale_input"
        if not self._crosstalk_admits((op, *delegated), now):
            return "crosstalk"
        candidate.key = info.key
        # Every op bounds the batch: the tightest one of them holds.
        candidate.limit = (
            info.batch_limit if candidate.limit is None else min(candidate.limit, info.batch_limit)
        )
        candidate.disjoint = candidate.disjoint or op.disjoint_resources
        candidate.overlapping = candidate.overlapping or not candidate.exclusive.isdisjoint(
            info.exclusive
        )
        candidate.exclusive.update(info.exclusive)
        candidate.ops.append(op)
        candidate.delegated.extend(delegated)
        candidate.ids.add(op.op_id)
        candidate.qubits.update(self.group_qubits(op))
        candidate.claims.extend(info.claims)
        for claim in info.claims:
            kind = self.tracker.spec(claim.resource).kind
            if kind == "mode":
                candidate.modes[claim.resource] = claim.mode or ""
            elif kind != "exclusive":
                amounts = candidate.amounts
                amounts[claim.resource] = amounts.get(claim.resource, 0.0) + claim.amount
        candidate.targets, candidate.acquire_s, candidate.expires_at = (
            targets,
            acquire_s,
            expires_at,
        )
        return None

    def _crosstalk_admits(self, ops: Sequence[TaskRun], now: float) -> bool:
        """Whether the crosstalk rule lets ``ops``, which one call measures together, start
        next to what runs and next to each other: each is checked with those before it
        active, and nothing stays active after the check."""
        view = self.store.view(now)
        added: list[TaskRun] = []
        try:
            for op in ops:
                if not self.crosstalk.admissible(op, self.active, view):
                    return False
                if len(ops) > 1:
                    self.active.add(op)
                    added.append(op)
            return True
        finally:
            for op in added:
                self.active.remove(op.op_id)

    def group_qubits(self, op: TaskRun) -> tuple[str, ...]:
        """The qubits of submitted ``op`` and of the ops it measures for."""
        others = self._delegates.get(op.op_id, ())
        return (*op.qubits, *(q for other in others for q in self._ops[other].op.qubits))

    def _at_cap(self, candidate: _Candidate) -> bool:
        """Whether one more op in ``candidate`` would run more than ``max_in_flight_ops``."""
        cap = self.max_in_flight_ops
        return cap is not None and len(self._flying) + len(candidate.ops) >= cap

    def _check(
        self, ops: Iterable[TaskRun], batch_id: str, mode: str, now: float, *, strict: bool
    ) -> tuple[_Candidate, str | None]:
        """Check ``ops`` as one batch, in order. ``strict`` stops at the first op that
        cannot join, with why; otherwise that op is left out (and noted as ``refused`` when
        no other batch would take it either), until the batch is full. Ops placed earlier
        count as active for the crosstalk check of later ones, and are removed again
        whatever happens, so the scheduler is as before."""
        candidate = _Candidate(batch_id, mode)
        try:
            for op in ops:
                full = len(candidate.ops) >= (candidate.limit or self.profile.max_batch_size)
                if not strict and (full or self._at_cap(candidate)):
                    break
                if not strict and not self.may_start(op):
                    # What is held refuses it in any batch: no need to try it in this one.
                    candidate.refused.add(op.op_id)
                    continue
                reason = self._place(candidate, op, now)
                if reason is None:
                    self.active.add(op)
                    for member in candidate.delegated:
                        self.active.add(member)
                elif strict:
                    return candidate, f"{op.op_id}: {reason}"
                elif reason not in _BATCH_BOUND:
                    candidate.refused.add(op.op_id)
            return candidate, None
        finally:
            for op in (*candidate.ops, *candidate.delegated):
                self.active.remove(op.op_id)

    def _refusal(self, batch: Batch, modes: frozenset[str] | None) -> str | None:
        if modes is not None and batch.mode not in modes:
            return "mode_not_offered"
        if not batch.batch_id:
            return "empty_batch_id"
        if batch.batch_id in self._used_batch_ids:
            return "duplicate_batch"
        return None if batch.ops else "empty"

    def can_admit(
        self, batch: Batch, now: float, *, modes: frozenset[str] | None = None
    ) -> Admission:
        """Whether ``batch`` could start now, without changing any state. ``modes``, when
        given, refuses a batch of any other mode (``mode_not_offered``)."""
        reason = self._refusal(batch, modes)
        if reason is None:
            _candidate, reason = self._check(
                batch.ops, batch.batch_id, batch.mode, now, strict=True
            )
        return Admission(reason is None, reason or "")

    def fit_batch(
        self, ops: Sequence[TaskRun], now: float, *, modes: frozenset[str] | None = None
    ) -> Batch | None:
        """The batch ``ops`` would start as now, read only: in their order, each that may join
        the ones before it, up to the profile's batch size, as :meth:`dispatch` takes a
        proposal; ``None`` when none may, or the first op's mode is not one of ``modes``.

        One pass over ``ops``, so a policy can learn what fits one call without probing each
        op against the ones before it.
        """
        if not ops or (modes is not None and ops[0].mode not in modes):
            return None
        batch_id, mode = self.new_batch_id(), ops[0].mode
        candidate, _ = self._check(list(ops), batch_id, mode, now, strict=False)
        if not candidate.ops:
            return None
        return Batch(batch_id, tuple(candidate.ops), mode)

    def admit(self, batch: Batch, now: float) -> float:
        """Start the hardware phase of ``batch``; returns its estimated duration.

        Raises:
            AdmissionError: Some op of it cannot start now; nothing changed.
        """
        reason = self._refusal(batch, None)
        candidate = None
        if reason is None:
            candidate, reason = self._check(batch.ops, batch.batch_id, batch.mode, now, strict=True)
        if reason is not None or candidate is None:
            self.events.append(now, "reject", batch.op_ids, batch.batch_id or None, reason or "")
            raise AdmissionError(reason)
        estimate = self._start(candidate, now)
        self._end_unusable([self._running[batch.batch_id].batch], now)
        return estimate

    def _start(self, candidate: _Candidate, now: float) -> float:
        """Hold ``candidate``'s claims and start its ops. What can fail (the profile's
        estimate, binding the inputs) runs first, so a failure changes nothing. :meth:`cancel`
        takes all of it back: what it does not (see :meth:`_end_unusable`) is the caller's to
        do once the batch stays."""
        batch = Batch(
            candidate.batch_id,
            tuple(candidate.ops),
            candidate.mode,
            delegated=tuple(candidate.delegated),
        )
        estimate = float(self.profile.estimate_hardware_duration(batch))
        bindings = {
            op.op_id: (
                {key: self.store.version(key) for key in sorted(op.reads)},
                {key: self.store.value(key) for key in sorted(op.reads)},
            )
            for op in batch.every_op
        }
        self._holder_seq += 1
        holder = f"#h{self._holder_seq}"
        self.tracker.hold(holder, candidate.claims)
        self.tracker.note_peak(holder)
        self._used_batch_ids.add(batch.batch_id)
        self._running[batch.batch_id] = _Running(batch, now, holder)
        self._note_running(batch.mode, 1)
        self.last_mode = batch.mode
        for op in batch.every_op:
            self.active.add(op)
            state = self._ops[op.op_id]
            _count(self._started_groups, state.info.group, 1)
            self._set(state, "running")
            state.batch_id = batch.batch_id
            state.attempts += 1
            state.bound, state.bound_values = bindings[op.op_id]
            state.bound_ancestry = {key: self.store.ancestry(key) for key in state.bound}
        self.events.append(now, "admit", batch.op_ids, batch.batch_id, f"{estimate:.6f}")
        self.revision += 1
        return estimate

    def _end_unusable(self, batches: Iterable[Batch], now: float) -> None:
        """Fail the delegated ops the started ``batches`` go without, as an input of theirs
        cannot be used, with everything that follows from it. There is no way back."""
        unusable: list[_Ending] = [
            (state.op.op_id, "failed", "not measured: an input parameter is no longer valid")
            for batch in batches
            for op in batch.ops
            for state in self._had_turn(self._ops[op.op_id])
        ]
        if unusable:
            self._end(unusable, now)

    def has_admissible(self, now: float) -> bool:
        """Whether some ready op could start alone right now."""
        for op in self.ready_ops():
            probe = Batch(self.new_batch_id(), (op,), op.mode)
            if self.can_admit(probe, now):
                return True
        return False

    def dispatch(
        self, policy: Policy, now: float, *, max_batches: int | None = None
    ) -> list[Batch]:
        """Ask ``policy`` for batches, admit what can start, and detect stalls.

        Each proposed batch is admitted as far as it can start now, in its order: an op
        that cannot join is left for later, and what a batch's size or claims leave over
        starts as a further batch. ``max_batches`` stops after that many batches were
        admitted, for a caller that executes a few at a time.

        Raises:
            PolicyStallError: Nothing was admitted, nothing is running, and some ready op
                could have started alone.
        """
        if max_batches is not None and max_batches < 1:
            raise ValueError("max_batches must be at least 1")
        admitted: list[Batch] = []
        last_mode = self.last_mode
        try:
            for modes in self._mode_phases():
                view = Context(self, now, max_batches=max_batches, modes=modes)
                for proposal in policy.select(view):
                    if modes is None or proposal.mode in modes:
                        self._admit_proposal(proposal, now, max_batches, admitted)
                    # Before asking for another: a lazy policy builds nothing it need not.
                    if max_batches is not None and len(admitted) >= max_batches:
                        break
                if admitted:
                    break
            # Only now that the policy is done: a failure of it takes every batch back.
            self._end_unusable(admitted, now)
        except BaseException:
            # The caller never learns of what this dispatch admitted (an interrupt included):
            # undo all of it.
            for batch in reversed(admitted):
                self.cancel(batch.batch_id, now)
                self._used_batch_ids.discard(batch.batch_id)
            self.last_mode = last_mode
            raise
        if not admitted and self.in_flight == 0 and self._ready and self.has_admissible(now):
            named = (
                policy.policy.name if isinstance(policy, PluginPolicy) else type(policy).__name__
            )
            raise PolicyStallError(
                f"policy {named} chose nothing at t={now} while "
                f"{len(self._ready)} ops were ready and nothing was running"
            )
        return admitted

    def _admit_proposal(
        self, proposal: Batch, now: float, max_batches: int | None, admitted: list[Batch]
    ) -> None:
        """Admit as much of ``proposal`` as can start now, in batches, onto ``admitted``."""
        batch_id, pending = proposal.batch_id, list(proposal.ops)
        while pending and (max_batches is None or len(admitted) < max_batches):
            if not batch_id or batch_id in self._used_batch_ids:
                batch_id = self.new_batch_id()
            candidate, _ = self._check(pending, batch_id, proposal.mode, now, strict=False)
            if not candidate.ops:
                return
            self._start(candidate, now)
            admitted.append(self._running[batch_id].batch)
            done = candidate.ids | candidate.refused
            pending, batch_id = [op for op in pending if op.op_id not in done], ""

    def running_modes(self) -> frozenset[str]:
        """Modes of the batches in their hardware phase."""
        return frozenset(self._running_modes)

    def _note_running(self, mode: str, delta: int) -> None:
        _count(self._running_modes, mode, delta)

    def batch_key(self, op: TaskRun) -> str:
        """``op``'s batch compatibility key under the profile, as computed when it was
        submitted (see ``HardwareProfile.batch_compatibility_key``)."""
        state = self._ops.get(op.op_id)
        return state.info.key if state is not None else self.profile.batch_compatibility_key(op)

    def may_start(self, op: TaskRun) -> bool:
        """Whether what runs now leaves ``op`` room to start, judged on its own claims
        against what is held, cheaply. ``False`` is final until something is released: no
        batch could hold it (see :meth:`_held_refusal`), so a ready op a held resource
        blocks is parked on that resource, out of :meth:`startable_ops`, until it is.
        ``True`` is no promise."""
        if op.op_id in self._parked:
            return False
        state = self._ops.get(op.op_id)
        if state is None or state.status != "ready":
            return True
        reason = self._held_refusal(state)
        if reason is None:
            return True
        self._park(op.op_id, reason)
        return False

    def _held_refusal(self, state: _OpState) -> str | None:
        """Why ``state``'s op cannot start in any batch now, from what is held alone: the
        in-flight cap, another running mode on a serial-mode backend, a claim held or
        quarantined. Each makes :meth:`_place` refuse it whatever else the batch holds."""
        cap = self.max_in_flight_ops
        if cap is not None and len(self._flying) >= cap:
            return "in_flight_cap"
        mode = state.op.mode
        if self.serial_modes and any(m != mode for m in self._running_modes):
            return "serial_mode"
        return self.tracker.check(_NEW_HOLDER, state.info.claims)

    def _mode_phases(self) -> list[frozenset[str] | None]:
        """The modes a dispatch offers the policy, in turn, until one admits a batch
        (``None``: every mode). Without ``serial_modes``, every mode at once.

        With ``serial_modes`` each phase offers one mode: the running one while a batch
        runs (another would wait for it anyway, holding capacity it could use); else the
        last mode, then every other mode with ready ops in plan order. A mode is left
        only when none of its ops can start, so a chain of modes never waits on a mode with
        nothing left to run.
        """
        if not self.serial_modes:
            return [None]
        running = self.running_modes()
        if running:
            # One mode at most: admission refuses a second next to a running one.
            return [frozenset({mode}) for mode in sorted(running)]
        modes: list[str] = []
        wanted = len(self._ready_modes)
        # Each mode in the order of its first ready op, reading only as far as needed.
        for op in self.iter_ready():
            if len(modes) >= wanted:
                break
            if op.mode not in modes:
                modes.append(op.mode)
        if self.last_mode in modes:
            modes.remove(self.last_mode)
            modes.insert(0, self.last_mode)
        return [frozenset({mode}) for mode in modes] or [None]

    def _release(self, holder: str, started: float, now: float) -> None:
        released = self.tracker.release(holder)
        self._released(released)
        for name, amount in released.items():
            spec = self.tracker.spec(name)
            if spec.kind == "mode":
                continue
            share = 1.0 if spec.kind == "exclusive" else amount / spec.capacity
            self.busy_s[name] = self.busy_s.get(name, 0.0) + share * (now - started)

    def complete_batch(
        self,
        batch_id: str,
        outcomes: Mapping[str, OpOutcome],
        now: float,
        *,
        ambiguous: bool = False,
    ) -> None:
        """End a running batch and every op in it, in one step.

        The batch's claims are released or, when ``ambiguous`` (the device state is
        unknown), its physical resources are quarantined and every op ends ``ambiguous``.
        Otherwise each op ends as ``outcomes`` reports; an op without an outcome failed. So
        do the batch's delegated ops: one without an outcome failed as the op measuring it did.

        A ``succeeded`` op must publish its declared writes (``optional_writes`` may be
        left out) and nothing else: an op that only measures publishes nothing. One that
        does not ends ``failed``. Its published values are committed to the store as
        computed from the inputs it was bound to; values the store refuses leave it
        ``ambiguous`` (a value it cannot freeze too), with its dependents skipped whatever
        its ``on_failure``; the other ops of the batch settle all the same. Nothing
        but a succeeded op's published values ever reaches the store.

        Completion never returns an op to ``ready``: what was measured and persisted
        stands, even when an input it was bound to changed during the measurement (a
        ``stale_inputs`` event notes it). When one was invalidated, the op ends ``failed``
        (see :meth:`revoked`): its values are committed as invalid, so no op reads them, and
        no gate passes on them. Only :meth:`cancel`, before anything touched the hardware,
        re-queues ops.

        Raises:
            ValueError: ``batch_id`` is not running, or an outcome names an op outside it.
                Nothing changed.
        """
        running = self._running.get(batch_id)
        if running is None:
            raise ValueError(f"batch {batch_id!r} is not running")
        batch = running.batch
        unknown = sorted(set(outcomes) - {op.op_id for op in batch.every_op})
        if unknown:
            raise ValueError(f"batch {batch_id!r} has no ops {unknown}")
        del self._running[batch_id]
        self._note_running(batch.mode, -1)
        for op in batch.every_op:
            self.active.remove(op.op_id)
        self._release(running.holder, running.started, now)
        if ambiguous:
            physical = sorted(
                {
                    claim.resource
                    for op in batch.ops
                    for claim in self._ops[op.op_id].info.device_claims
                    if not (claim.resource == CHIP_SCOPE and claim.mode == SHARED_SCOPE)
                }
            )
            self.tracker.quarantined.update(physical)
            self.events.append(now, "quarantine", batch.op_ids, batch_id, ",".join(physical))
            for op in batch.every_op:
                self._finish(op.op_id, "ambiguous", now)
            self.revision += 1
            return
        self.events.append(now, "complete", batch.op_ids, batch_id)
        # Read before any op ends, which lets go of its own: a delegated op settles after the
        # op that measured it.
        inputs = {op.op_id: self._bound_inputs(self._ops[op.op_id]) for op in batch.every_op}
        for op in batch.ops:
            outcome = outcomes.get(op.op_id) or OpOutcome("failed", error="no outcome reported")
            self._settle(self._ops[op.op_id], outcome, [inputs[op.op_id]], now)
        for op in batch.delegated:
            outcome = outcomes.get(op.op_id)
            if outcome is None:
                measuring = self._ops[op.measured_by or ""]
                why = f"measured by {measuring.op.op_id}, which {measuring.status}"
                outcome = OpOutcome("failed", error=f"{why}: {measuring.reason or 'no outcome'}")
            # The call ran on the measuring op's inputs: what they void, they void here too.
            deciding = [inputs[op.measured_by or ""], inputs[op.op_id]]
            self._settle(self._ops[op.op_id], outcome, deciding, now)
        self.revision += 1

    def _bound_inputs(self, state: _OpState) -> _Inputs:
        """What a running op was bound to: only the inputs that decide its result, as it never
        read a shadowed alias."""
        versions = {key: state.bound.get(key, 0) for key in self._bound_relevant(state)}
        return versions, dict(state.bound_ancestry)

    def _settle(
        self, state: _OpState, outcome: OpOutcome, inputs: Sequence[_Inputs], now: float
    ) -> None:
        """End a measured op as ``outcome`` reports, its values computed from ``inputs``."""
        op = state.op
        op_id = op.op_id
        if outcome.status == "delegated" and op.measured_by is not None:
            state.unmeasured = True
            self._finish(op_id, "succeeded", now, "no result of its own")
            return
        state.measured = outcome.outputs
        if outcome.status != "succeeded":
            self._finish(op_id, "failed", now, outcome.error or "failed")
            return
        published = dict(outcome.published)
        undeclared = sorted(set(published) - op.writes)
        missing = sorted(op.writes - op.optional_writes - set(published))
        if undeclared or missing:
            note = f"outputs do not match the plan: undeclared {undeclared}, missing {missing}"
            self._finish(op_id, "failed", now, note)
            return
        stale = self._stale_inputs(state)
        if stale:
            self.events.append(now, "stale_inputs", (op_id,), state.batch_id, repr(sorted(stale)))
        dependencies = {key: version for each, _ in inputs for key, version in each.items()}
        ancestry = {key: found for _, each in inputs for key, found in each.items()}
        if published:
            try:
                records = self.store.commit_many(
                    published,
                    at=now,
                    ttl_s=op.validity_ttl_s,
                    dependency_versions=dependencies,
                    input_ancestry=ancestry,
                )
            except (TypeError, ValueError) as err:
                state.unstored = True
                self._finish(op_id, "ambiguous", now, f"published but not stored: {err}")
                return
            state.outputs = {key: record.value for key, record in records.items()}
            # One commit, one ancestry: its records are all valid or all invalid.
            revoked_by = next(iter(records.values())).invalidated_by
        else:
            revoked_by = self.store.revoked_by(dependencies, ancestry)
        if revoked_by is not None:
            state.revoked = True
            note = f"input parameter invalidated during measurement (by {revoked_by})"
            self._finish(op_id, "failed", now, note)
            return
        self._finish(op_id, "succeeded", now)

    def _stale_inputs(self, state: _OpState) -> list[ParamKey]:
        stale: list[ParamKey] = []
        for key in self._bound_relevant(state):
            version = state.bound.get(key, 0)
            record = self.store.current(key)
            current = record.version if record is not None else 0
            if current != version or (record is not None and record.invalidated_by is not None):
                stale.append(key)
        return stale

    def revoked(self, op_id: str) -> bool:
        """Whether ``op_id`` failed only because an input was invalidated while it was
        measured with: whatever it published is void."""
        return self._ops[op_id].revoked

    def unstored(self, op_id: str) -> bool:
        """Whether ``op_id`` ended ambiguous because the store refused what it published: its
        dependents never run, whatever its ``on_failure``."""
        return self._ops[op_id].unstored

    def unmeasured(self, op_id: str) -> bool:
        """Whether ``op_id`` is a delegated op that succeeded with no result, as the op that
        should have measured it is not in the plan or was excluded: it published nothing."""
        return self._ops[op_id].unmeasured

    def failure_reason(self, op_id: str) -> str:
        """Why ``op_id`` failed, was skipped, or became ambiguous; empty otherwise."""
        return self._ops[op_id].reason

    def unfinished_reason(self, op_id: str) -> str:
        """What keeps ``op_id`` from ending, should the run stop now; empty once it ended.

        Everything that holds an op not yet started is named: an input parameter that was
        invalidated, a quarantined resource, an undecided gate, an unfinished predecessor.
        """
        state = self._ops[op_id]
        if state.status in TERMINAL:
            return ""
        found: list[str] = []
        if state.status not in IN_FLIGHT:
            stale = [
                f"{name}@{site} (by {record.invalidated_by})"
                for site, name in self.relevant_reads(state.op, self._present)
                if (record := self.store.current((site, name))) is not None
                and record.invalidated_by is not None
            ]
            if stale:
                found.append(f"input parameter invalidated: {', '.join(stale)}")
            quarantined = self.tracker.quarantined_by(state.info.claims)
            if quarantined:
                found.append(f"resource quarantined: {', '.join(quarantined)}")
            gates = [g for g in state.op.gate_ids if self._gates[g].decision.state == "pending"]
            if gates:
                found.append(f"filter undecided: {', '.join(gates)}")
            waiting = sorted(
                {p for p in state.preds if self._ops[p].status not in TERMINAL}
                | set(self._awaited(op_id))
                | {p for p in (state.op.measured_by,) if p is not None and p in self._ops}
            )
            if waiting:
                found.append(f"waiting for unfinished: {', '.join(waiting)}")
        return "; ".join(found) or f"left {state.status} when execution stopped"

    def cancel(self, batch_id: str, now: float, *, spend_attempt: bool = False) -> None:
        """Withdraw an admitted batch before anything touched the hardware.

        Its claims are released and its ops return to ``ready`` without spending an
        attempt, so the scheduler re-checks them like any other ready op. With
        ``spend_attempt`` (the inputs changed under the batch), the attempt counts, and an
        op that has used ``max_attempts`` fails instead, so a value that keeps changing
        cannot keep a batch cycling.
        """
        running = self._running.pop(batch_id)
        self._note_running(running.batch.mode, -1)
        for op in running.batch.every_op:
            self.active.remove(op.op_id)
            _count(self._started_groups, self._ops[op.op_id].info.group, -1)
        self._released(self.tracker.release(running.holder))
        self.events.append(now, "cancel", running.batch.op_ids, batch_id)
        for op in running.batch.delegated:
            # Its turn has still come: it waits for the op that measures it alone.
            state = self._ops[op.op_id]
            if not spend_attempt:
                state.attempts -= 1
            self._set(state, "pending")
        for op in running.batch.ops:
            state = self._ops[op.op_id]
            if not spend_attempt:
                state.attempts -= 1
                self._set(state, "ready")
            elif state.attempts >= self.max_attempts:
                self._finish(op.op_id, "failed", now, "inputs kept changing before measuring")
            else:
                self._set(state, "ready")
        self.revision += 1

    def release_quarantine(self, resource: str, now: float) -> None:
        """Operator action: the device behind ``resource`` was checked and may be used again."""
        self.tracker.quarantined.discard(resource)
        self.events.append(now, "release_quarantine", detail=resource)
        self.revision += 1

    def _set(self, state: _OpState, status: OpStatus) -> None:
        state.status = status
        op_id = state.op.op_id
        if status in IN_FLIGHT and state.op.measured_by is None:
            self._flying.add(op_id)
        else:
            self._flying.discard(op_id)
        if status == "ready":
            if op_id not in self._ready:
                self._ready[op_id] = None
                self._ready_ops = self._startable = None
                insort(self._ready_index, state.index)
                op, info = state.op, state.info
                modes, priorities = self._ready_modes, self._ready_priorities
                modes[op.mode] = modes.get(op.mode, 0) + 1
                priorities[op.priority] = priorities.get(op.priority, 0) + 1
                self._ready_fusable += info.fusable
                claimants = self._claimants
                for resource, mode in info.blocking:
                    found = claimants.get(resource)
                    if found is None:
                        claimants[resource] = {op_id: mode}
                    else:
                        found[op_id] = mode
        elif self._ready.pop(op_id, False) is None:
            self._ready_ops = self._startable = None
            del self._ready_index[bisect_left(self._ready_index, state.index)]
            op, info = state.op, state.info
            _count(self._ready_modes, op.mode, -1)
            _count(self._ready_priorities, op.priority, -1)
            self._ready_fusable -= info.fusable
            if self._parked:
                self._unpark(op_id)
            claimants = self._claimants
            for resource, _mode in info.blocking:
                found = claimants.get(resource)
                if found is not None:
                    found.pop(op_id, None)
                    if not found:
                        del claimants[resource]

    def _satisfies(self, pred: _OpState, succ: _OpState) -> bool:
        """Whether ``succ`` may go on after ``pred`` ended."""
        if pred.op.op_id in succ.order_only:
            # It only had to wait: whatever became of ``pred`` changes nothing it reads.
            return True
        if succ.op.is_barrier and succ.op.on_failure == "continue":
            # An ordering barrier: any end of an op will do, but not a barrier that was
            # skipped (a stopping barrier before it saw a failure).
            return not pred.op.is_barrier or pred.status == "succeeded"
        return self._stands(pred) and pred.unwritten.isdisjoint(succ.op.reads)

    @staticmethod
    def _stands(state: _OpState) -> bool:
        """Whether what reads an ended op's writes may go on: it succeeded, or runs on past a
        failure, and the store refused none of its values."""
        if state.unstored:
            return False
        if state.status == "succeeded":
            return True
        return state.status in {"failed", "ambiguous"} and state.op.on_failure == "continue"

    def _still_failed(self, state: _OpState) -> frozenset[ParamKey]:
        """The writes of an unmeasured op that the writer before it failed to produce, or,
        with none since, an earlier plan of the run."""
        found: set[ParamKey] = set()
        for key in state.op.writes:
            writers = self._deps.writers(key)
            place = writers.index(state.op.op_id)
            before = self._ops[writers[place - 1]] if place else None
            if before is None or (key in state.inherits and before.index < state.index):
                failed = key in state.inherits
            else:
                failed = not self._stands(before) or key in before.unwritten
            if failed:
                found.add(key)
        return frozenset(found)

    def _close(self, state: _OpState, status: OpStatus) -> None:
        self._set(state, status)
        state.bound_ancestry = {}
        if status in UNSUCCESSFUL:
            self._unsuccessful.append(state.op.op_id)

    def drain_unsuccessful(self) -> list[str]:
        """Ops that ended failed, skipped, or ambiguous since the last drain, in the order
        they ended: what a caller must report, without scanning every op. The skipped ones of
        :attr:`excluded_ops` were left out on purpose, not by a failure."""
        drained = list(self._unsuccessful)
        self._unsuccessful.clear()
        return drained

    def _finish(self, op_id: str, status: OpStatus, now: float, detail: str = "") -> None:
        self._end([(op_id, status, detail)], now)

    def _end(self, work: list[_Ending], now: float) -> None:
        """End the ops of ``work`` and carry on everything that follows from it: gates
        decided, ops released or skipped, barriers done."""
        while work or self._decided_gates:
            if self._decided_gates:
                work.extend(self._apply_gate(self._decided_gates.popleft(), now))
                continue
            current, outcome, note = work.pop()
            state = self._ops[current]
            if state.status in TERMINAL:
                # Listed twice: several of the ops one op measures had their turn at once.
                continue
            if state.op.measured_by is not None and outcome == "succeeded":
                state.unmeasured = state.unmeasured or state.status != "running"
            self._close(state, outcome)
            if state.unmeasured:
                state.unwritten = self._still_failed(state)
            if outcome != "succeeded":
                state.reason = note or outcome
            self.events.append(now, outcome, (current,), state.batch_id, note)
            self._note_end(current, now)
            work.extend(self._unmeasured(state))
            for succ_id in self._succ.get(current, ()):
                succ = self._ops[succ_id]
                if succ.status != "pending":
                    continue
                if not self._satisfies(state, succ):
                    work.extend(self._block([succ_id], now, cause=current))
                    continue
                work.extend(self._arrived(succ, now))
        self.revision += 1

    def _block(self, op_ids: list[str], now: float, cause: str) -> list[_Ending]:
        """Skip ``op_ids`` and everything waiting on them, except what only had to wait for
        them: an ordering barrier (for a skipped op that is not a barrier) and an op ordered
        after them alone (see ``_OpState.order_only``) just stop waiting for them. Such an op
        that no longer waits at all goes on (see :meth:`_proceed`); what ends with it is
        returned, for the caller to end. The op that measures a skipped delegated one goes on
        without it.

        An op one of its own gates excludes is recorded as excluded, whatever it was skipped
        for: its target was left out on purpose."""
        endings: list[_Ending] = []
        stack = [(op_id, cause) for op_id in reversed(op_ids)]
        while stack:
            op_id, blocked_by = stack.pop()
            state = self._ops[op_id]
            if state.status in TERMINAL:
                continue
            self._close(state, "skipped")
            excluding = self._exclusion(state.op)
            if excluding is None:
                state.reason = f"skipped: {blocked_by} did not succeed"
                self.events.append(now, "skipped", (op_id,), detail=blocked_by)
            else:
                self._exclude(state, excluding, now)
                blocked_by = op_id
            self._note_end(op_id, now)
            endings += self._unmeasured(state)
            measuring = self._ops.get(state.op.measured_by or "")
            if measuring is not None and measuring.status not in TERMINAL:
                endings += self._arrived(measuring, now)
            for succ_id in self._succ.get(op_id, ()):
                succ = self._ops[succ_id]
                if succ.status != "pending":
                    continue
                if not self._satisfies(state, succ):
                    stack.append((succ_id, blocked_by))
                    continue
                endings += self._arrived(succ, now)
        return endings
