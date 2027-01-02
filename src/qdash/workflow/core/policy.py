"""Scheduling policies: which ready ops to start now, grouped into proposed batches.

A policy only *proposes*. It sees a read-only :class:`Context` and returns batches; the
scheduler admits each as far as it can start now (every op re-checked against the real
resource, validity and crosstalk checks), so a buggy policy can be slow but never unsafe.

There is one scheduler and there are several policies:

* :class:`BatchPolicy` (``wavefront``): every target goes on as soon as it can, batched as it is.
* :class:`SerialPolicy` (``serial``): one op at a time, in plan order.
* :class:`MuxFirstPolicy` (``mux_first``): the MUXes already started are finished first.
* :class:`RoundPolicy` (``round``): one call at a time across every target.
* :class:`PluginPolicy` runs any other, a plugin's ``SchedulingPolicy``.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from qdash.plugin_sdk.scheduling_policy import SchedulingOp
from qdash.workflow.core.operation import Batch, TaskRun

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from qdash.plugin_sdk.scheduling_policy import SchedulingPolicy, SchedulingProposal
    from qdash.workflow.core.operation import HardwareProfile
    from qdash.workflow.core.parameters import ParamStoreView
    from qdash.workflow.core.scheduler import Admission, Scheduler

__all__ = [
    "BatchPolicy",
    "Context",
    "MuxFirstPolicy",
    "PluginPolicy",
    "Policy",
    "RoundPolicy",
    "SerialPolicy",
]

_COUNTED = ("count", "budget")
"""The kinds of resource that several ops claim a share of."""


class Context:
    """Read-only view of the scheduler at ``now`` for one policy decision."""

    def __init__(
        self,
        scheduler: Scheduler,
        now: float,
        *,
        max_batches: int | None = None,
        modes: frozenset[str] | None = None,
    ) -> None:
        self.scheduler = scheduler
        """The scheduler, to read from: a policy never changes it."""
        self.now = now
        self.max_batches = max_batches
        """How many batches the caller will take from this decision (``None``: all)."""
        self.modes = modes
        """The modes the scheduler starts ops of in this decision (``None``: any)."""

    @property
    def ready(self) -> tuple[TaskRun, ...]:
        """Ops whose predecessors are done, of the modes on offer, in plan order."""
        ops = self.scheduler.ready_ops()
        return ops if self.modes is None else tuple(op for op in ops if op.mode in self.modes)

    @property
    def startable(self) -> tuple[TaskRun, ...]:
        """:attr:`ready` ops but for those a held resource was found to block (see
        ``Scheduler.startable_ops``): none of those could start before it is released."""
        ops = self.scheduler.startable_ops()
        if self.modes is None or self.scheduler.ready_modes() <= self.modes:
            return ops
        return tuple(op for op in ops if op.mode in self.modes)

    @property
    def profile(self) -> HardwareProfile:
        return self.scheduler.profile

    @property
    def store(self) -> ParamStoreView:
        """Read-only store at :attr:`now`."""
        return self.scheduler.store.view(self.now)

    @property
    def in_flight(self) -> int:
        """Ops admitted and not finished yet (``running``)."""
        return self.scheduler.in_flight

    def batch(self, ops: Iterable[TaskRun]) -> Batch:
        """``ops`` as one proposed batch, under a fresh batch ID."""
        ops = tuple(ops)
        return Batch(self.scheduler.new_batch_id(), ops, ops[0].mode)

    def can_admit(self, batch: Batch) -> Admission:
        """Whether ``batch`` could start now next to what runs, in a mode on offer."""
        return self.scheduler.can_admit(batch, self.now, modes=self.modes)

    def may_start(self, op: TaskRun) -> bool:
        """Whether what runs now leaves ``op`` room to start (see ``Scheduler.may_start``):
        ``False`` means no batch of this decision may hold it."""
        return self.scheduler.may_start(op)

    def fit_batch(self, ops: Sequence[TaskRun]) -> Batch | None:
        """What of ``ops`` would start now as one batch (see ``Scheduler.fit_batch``)."""
        return self.scheduler.fit_batch(ops, self.now, modes=self.modes)


class Policy(Protocol):
    def select(self, view: Context) -> Iterable[Batch]:
        """Proposed batches, in the order to admit them. The scheduler reads them one at a
        time and stops once it took as many as it may, so they may be made lazily."""
        ...


def fused(view: Context, ops: Iterable[TaskRun]) -> list[Batch]:
    """``ops`` grouped by what may share a hardware call (one mode, one compatibility key,
    whatever the profile's key leaves out) and by ``batch_hint``, each group in order: the
    scheduler starts as much of each as fits, in batches of the profile's size. Ops with
    different hints are never proposed together; ops without one group as before."""
    groups: dict[tuple[str, str, str | None], list[TaskRun]] = {}
    for op in ops:
        key = (op.mode, view.profile.batch_compatibility_key(op), op.batch_hint)
        groups.setdefault(key, []).append(op)
    return [view.batch(group) for group in groups.values()]


def _fused_lazily(view: Context, ops: Iterable[TaskRun]) -> Iterator[Batch]:
    """:func:`fused`'s proposals, grouped up front but made only as the scheduler reads them.

    A group of one op a held resource blocks is not made: it would start nothing, and its
    place is its own, so skipping it moves no other group (a larger group keeps the place of
    its first op, blocked or not, and the scheduler leaves its blocked ops out).
    """
    scheduler = view.scheduler
    groups: dict[tuple[str, str, str | None], list[TaskRun]] = {}
    for op in ops:
        groups.setdefault((op.mode, scheduler.batch_key(op), op.batch_hint), []).append(op)
    for group in groups.values():
        if len(group) == 1 and not view.may_start(group[0]):
            continue
        yield view.batch(group)


def by_priority(ops: Iterable[TaskRun]) -> list[TaskRun]:
    """``ops`` with the highest ``priority`` first, ties in their given (plan) order."""
    return sorted(ops, key=lambda op: -op.priority)


class BatchPolicy:
    """Fuse every compatible ready op, highest ``priority`` first and then in plan order,
    and stay in one mode while it can.

    While a mode runs (or was started last), ready ops of that mode go first, and other
    modes are proposed only once no op of it can start: a chip that switches between
    one-qubit and cross-resonance work per batch would set its session up again each time.
    No op waits forever on that: a mode with nothing that can start never holds back another.

    Priorities never hold a free op back behind a busy one, as the scheduler starts whatever
    fits of each proposal in turn. With one op per hardware call, each op is proposed alone,
    highest first. When ops of different priorities may share a call, batches are made one
    at a time, each led by the highest-priority op that can start after the scheduler admitted
    the batches before it (see :func:`_ranked_groups`), so a busy op never gives its batch
    hint's group a place ahead of an op of higher priority that can start. With one
    priority, the ops are grouped as they are, in plan order, without probing each. Lazy
    proposals cost nothing past the batches a dispatch takes.
    """

    def select(self, view: Context) -> Iterable[Batch]:
        scheduler = view.scheduler
        # One op per call: the profile says so, or no ready op may share one.
        single = view.profile.max_batch_size <= 1 or not scheduler.ready_fusable()
        current = scheduler.running_modes() or {scheduler.last_mode}
        if single and scheduler.ready_priorities_uniform() and scheduler.ready_modes() <= current:
            # Every ready op, in plan order, is what is chosen below: read lazily, only as
            # far as the scheduler admits, skipping what a held resource blocks.
            return (
                view.batch((op,))
                for op in scheduler.iter_startable(view.modes)
                if view.may_start(op)
            )
        # Proposed alone, an op a held resource blocks is skipped (it could start in no
        # batch now). Fused, every ready op counts, as a group's place follows its first
        # ready op; the scheduler still leaves blocked ones out of each proposal.
        found = view.startable if single else view.ready
        ready = found if scheduler.ready_priorities_uniform() else by_priority(found)
        if scheduler.ready_modes() <= current:
            # Every op is of the current mode: staying in it changes nothing.
            chosen: Sequence[TaskRun] = ready
        else:
            staying = [op for op in ready if op.mode in current]
            stays = len(staying) < len(ready) and any(
                view.can_admit(view.batch((op,))) for op in staying
            )
            chosen = staying if stays else ready
        if single:
            # Made one at a time: a dispatch that takes one batch builds no other, and none
            # for an op what runs already blocks.
            return (view.batch((op,)) for op in chosen if view.may_start(op))
        if len({op.priority for op in chosen}) <= 1:
            return _fused_lazily(view, chosen)
        return _ranked_groups(view, chosen)


def _ranked_groups(view: Context, ops: Sequence[TaskRun]) -> Iterator[Batch]:
    """``ops``, in priority order, as batches made one at a time: each is the
    highest-priority op that can start now, with as many later ready ops of its group (as
    :func:`fused` groups them) as start with it in one hardware call. Made lazily, each is
    judged after the scheduler admitted the ones before it, so whatever those claim (an
    exclusive line, a count or budget, a mode, a crosstalk neighborhood), an op they leave
    no room for is never proposed ahead of a lower-priority op that can start. An op its
    group's call has no room for keeps its own place: it is never carried, in a second
    call of that group, ahead of a higher-priority op of another group.

    Each op is proposed, or found unable to start, at most once: nothing is released while
    a dispatch runs, so an op that cannot start now cannot start later in it either.
    """
    scheduler, profile = view.scheduler, view.profile
    seen: set[str] = set()
    keys: dict[str, str] = {}

    def key(op: TaskRun) -> str:
        found = keys.get(op.op_id)
        if found is None:
            found = keys[op.op_id] = profile.batch_compatibility_key(op)
        return found

    def ready(op: TaskRun) -> bool:
        state = scheduler.state(op.op_id)
        return state is not None and state.status == "ready"

    size = profile.max_batch_size
    for index, op in enumerate(ops):
        if op.op_id in seen or not ready(op):
            continue
        seen.add(op.op_id)
        if not view.can_admit(view.batch((op,))):
            continue
        batch: Batch | None = view.batch((op,))
        # An op that is not fusable shares no call: nothing to gather or fit.
        if op.fusable and size > 1:
            others = [
                other
                for other in islice(ops, index + 1, None)
                if other.op_id not in seen
                and other.fusable
                and other.mode == op.mode
                and other.batch_hint == op.batch_hint
                and key(other) == key(op)
                and ready(other)
            ]
            if others:
                # One pass, as the scheduler takes a proposal: op first, then each that fits.
                batch = view.fit_batch([op, *others])
        if batch is None:
            continue
        # Only what the batch holds: the rest keep their own place in priority order.
        seen.update(member.op_id for member in batch.ops)
        yield batch


def _proposed(view: Context, ops: Sequence[TaskRun]) -> Iterable[Batch]:
    """``ops``, in the order given, as batches made one at a time, each of the ops that share
    a hardware call with the first one that can start."""
    if view.profile.max_batch_size <= 1 or not any(op.fusable for op in ops):
        return (view.batch((op,)) for op in ops if view.may_start(op))
    return _ranked_groups(view, ops)


class SerialPolicy:
    """One op at a time, alone, in plan order, each after the last finished: the reference.

    An op that cannot start yet (its resource is quarantined, say) is passed over.
    """

    def select(self, view: Context) -> Sequence[Batch]:
        if view.in_flight:
            return ()
        scheduler = view.scheduler
        # Every mode's ops, whichever is on offer: a later one of this mode waits its turn.
        for op in scheduler.iter_startable():
            batch = view.batch((op,))
            if scheduler.can_admit(batch, view.now):
                return (batch,) if view.modes is None or op.mode in view.modes else ()
        return ()


class MuxFirstPolicy:
    """Finish the MUXes already started before starting new ones, deepest call first.

    Independent MUXes still run at once, as long as workers are free: a cold MUX starts when
    nothing of a started one can. With fewer workers than MUXes, a MUX thus ends early, with
    its results, instead of every MUX ending late; the price is that calls of the same kind
    meet less often, so fewer of them share a hardware call. A target in no MUX counts as a
    MUX of its own. Among cold MUXes, the one of highest ``priority`` starts first.
    """

    def select(self, view: Context) -> Iterable[Batch]:
        scheduler = view.scheduler

        def rank(op: TaskRun) -> tuple[bool, int, int]:
            return (not scheduler.started(op.op_id), -scheduler.wave(op.op_id), -op.priority)

        # Sorting is stable, so ties keep their plan order.
        return _proposed(view, sorted(view.startable, key=rank))


class RoundPolicy:
    """One wave of calls at a time: a call starts once the calls before it ended on every target.

    The wave of an op is its depth in the plan (``Scheduler.wave``). Holding the targets that
    are ahead back lets a whole wave meet, so it shares as few hardware calls as its batch
    bounds allow, which pays when a call costs much to set up and durations differ. It costs
    the time the fastest targets wait for the slowest. A wave whose ops cannot start at all
    (a quarantined resource) never holds back the next one.
    """

    def select(self, view: Context) -> Iterable[Batch]:
        scheduler, now = view.scheduler, view.now
        running = scheduler.running_wave()
        waves: dict[int, list[TaskRun]] = {}
        # Every mode's ops, whichever is on offer: a deeper call never runs first to keep a mode.
        for op in scheduler.startable_ops():
            waves.setdefault(scheduler.wave(op.op_id), []).append(op)
        for wave in sorted(waves):
            if running is not None and wave > running:
                return ()
            ops = waves[wave]
            if any(
                view.may_start(op) and scheduler.can_admit(view.batch((op,)), now) for op in ops
            ):
                offered = [op for op in ops if view.modes is None or op.mode in view.modes]
                return _proposed(view, by_priority(offered))
        return ()


@dataclass(frozen=True, slots=True)
class _CallFacts:
    """What decides whether an op that may start fits one call with others: constants of it."""

    key: str
    fusable: bool
    limit: int
    qubits: tuple[str, ...]
    exclusive: frozenset[str]
    disjoint: bool
    amounts: tuple[tuple[str, float], ...]
    """``(resource, amount)`` of its claims on count and budget resources."""
    modes: tuple[tuple[str, str], ...]
    """``(resource, mode)`` of its claims on mode resources."""


@dataclass(frozen=True, slots=True)
class _PluginContext:
    """The ``SchedulingContext`` a plugin's policy sees: one decision's state, copied.

    It holds plain immutable values and nothing of the scheduler, so no policy reaches a live
    op, claim or crosstalk rule through it. What the scheduler starts while the policy still
    proposes does not show in it; admission counts that.
    """

    now: float
    in_flight: int
    max_batches: int | None
    max_batch_size: int
    running_modes: frozenset[str]
    last_mode: str | None
    may_start_ids: frozenset[str]
    """The offered ops that could each start alone."""
    _calls: Mapping[str, _CallFacts]
    """Of each op in :attr:`may_start_ids`."""
    _room: Mapping[str, float]
    """What is left of each count and budget resource those ops claim."""
    _op_room: int | None
    """How many more ops may run at once; ``None`` is no limit."""

    def may_start(self, op_id: str) -> bool:
        return op_id in self.may_start_ids

    def can_admit(self, op_ids: Sequence[str]) -> bool:
        ids = tuple(op_ids)
        if not ids or len(set(ids)) < len(ids) or not self.may_start_ids.issuperset(ids):
            return False
        # Each may start alone, so only what they ask for together is left to check.
        return len(ids) == 1 or self._fit_together([self._calls[op_id] for op_id in ids])

    def _fit_together(self, calls: Sequence[_CallFacts]) -> bool:
        if len(calls) > min(self.max_batch_size, *(call.limit for call in calls)):
            return False
        if self._op_room is not None and len(calls) > self._op_room:
            return False
        if not all(call.fusable and call.key == calls[0].key for call in calls):
            return False
        qubits = [qid for call in calls for qid in call.qubits]
        if len(set(qubits)) < len(qubits):
            return False
        lines = [name for call in calls for name in call.exclusive]
        if len(set(lines)) < len(lines) and any(call.disjoint for call in calls):
            return False
        modes: dict[str, str] = {}
        if any(modes.setdefault(name, mode) != mode for call in calls for name, mode in call.modes):
            return False
        wanted: dict[str, float] = {}
        for call in calls:
            for name, amount in call.amounts:
                wanted[name] = wanted.get(name, 0.0) + amount
        return all(amount <= self._room[name] for name, amount in wanted.items())


class PluginPolicy:
    """A plugin's ``SchedulingPolicy`` as a :class:`Policy` of the scheduler.

    The plugin sees :class:`~qdash.plugin_sdk.SchedulingOp` projections, never the scheduler,
    and its proposals become batches the scheduler checks like any other policy's. A proposed
    op that is no longer ready is dropped; one the plan does not have, or a proposal that
    names no op at all, is an error of the plugin.
    """

    def __init__(self, policy: SchedulingPolicy) -> None:
        self.policy = policy
        self._seen: dict[str, tuple[TaskRun, SchedulingOp, _CallFacts]] = {}

    def select(self, view: Context) -> Iterator[Batch]:
        ops = view.ready
        if not ops:
            # A policy is only asked to choose among something.
            return
        ready = tuple(self._project(view, op)[0] for op in ops)
        for proposal in self.policy.select(ready, self._context(view, ops)):
            by_mode: dict[str, list[TaskRun]] = {}
            for op in self._ops(view, proposal):
                by_mode.setdefault(op.mode, []).append(op)
            for ops in by_mode.values():
                yield view.batch(ops)

    def _context(self, view: Context, ops: Sequence[TaskRun]) -> _PluginContext:
        """The state of this decision on ``ops``, detached from the scheduler. Each op is
        checked as the scheduler would admit it alone; one it refuses fits no batch either."""
        scheduler = view.scheduler
        calls = {
            op.op_id: self._project(view, op)[1]
            for op in ops
            if view.may_start(op) and view.can_admit(view.batch((op,)))
        }
        claimed = {name for call in calls.values() for name, _ in call.amounts}
        cap = scheduler.max_in_flight_ops
        return _PluginContext(
            now=view.now,
            in_flight=view.in_flight,
            max_batches=view.max_batches,
            max_batch_size=view.profile.max_batch_size,
            running_modes=scheduler.running_modes(),
            last_mode=scheduler.last_mode,
            may_start_ids=frozenset(calls),
            _calls=MappingProxyType(calls),
            _room=MappingProxyType({name: scheduler.tracker.room(name) for name in claimed}),
            _op_room=None if cap is None else cap - view.in_flight,
        )

    def _project(self, view: Context, op: TaskRun) -> tuple[SchedulingOp, _CallFacts]:
        """``op`` as the plugin sees it and as its context judges it, made once: nothing in
        either changes during a run."""
        known = self._seen.get(op.op_id)
        if known is not None and known[0] is op:
            return known[1], known[2]
        scheduler = view.scheduler
        claims, exclusive = scheduler.claims_of(op.op_id)
        found = SchedulingOp(
            op_id=op.op_id,
            step_id=op.step_id,
            call_id=op.call_id,
            task=op.task_name,
            target=op.sites[0],
            sites=op.sites,
            mode=op.mode,
            priority=op.priority,
            fusable=op.fusable,
            batch_hint=op.batch_hint,
            measured_by=op.measured_by,
            max_batch_size=scheduler.batch_limit(op.op_id),
            group_key=scheduler.batch_key(op),
            mux=scheduler.device.mux_of(op),
        )
        kinds = [(claim, scheduler.tracker.spec(claim.resource).kind) for claim in claims]
        facts = _CallFacts(
            key=found.group_key,
            fusable=op.fusable,
            limit=scheduler.batch_limit(op.op_id),
            qubits=scheduler.group_qubits(op),
            exclusive=exclusive,
            disjoint=op.disjoint_resources,
            amounts=tuple((c.resource, c.amount) for c, kind in kinds if kind in _COUNTED),
            modes=tuple((c.resource, c.mode or "") for c, kind in kinds if kind == "mode"),
        )
        self._seen[op.op_id] = (op, found, facts)
        return found, facts

    def _ops(self, view: Context, proposal: SchedulingProposal) -> list[TaskRun]:
        """The ready ops ``proposal`` names, each once.

        Raises:
            TypeError: It is not an op, an op ID, or a sequence of them.
            ValueError: It names an op the plan does not have.
        """
        members = (proposal,) if isinstance(proposal, SchedulingOp | str) else proposal
        found: dict[str, TaskRun] = {}
        for member in members:
            op_id = member.op_id if isinstance(member, SchedulingOp) else member
            if not isinstance(op_id, str):
                raise TypeError(f"{self._label} proposed {member!r}, not an op or an op ID")
            state = view.scheduler.state(op_id)
            if state is None:
                raise ValueError(f"{self._label} proposed {op_id!r}, which is not in the plan")
            if state.status == "ready":
                found[op_id] = state.op
        return list(found.values())

    @property
    def _label(self) -> str:
        return f"scheduling policy {self.policy.name!r}"
