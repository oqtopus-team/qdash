"""Scheduling policies: which ready ops to start now, grouped into proposed batches.

A policy only *proposes*. It sees a read-only :class:`Context` and returns batches; the
scheduler admits each as far as it can start now (every op re-checked against the real
resource, validity and crosstalk checks), so a buggy policy can be slow but never unsafe.
"""

from __future__ import annotations

from itertools import islice
from typing import TYPE_CHECKING, Protocol

from qdash.workflow.core.operation import Batch, TaskRun

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from qdash.workflow.core.operation import HardwareProfile
    from qdash.workflow.core.parameters import ParamStoreView
    from qdash.workflow.core.scheduler import Admission, Scheduler

__all__ = ["BatchPolicy", "Context", "Policy", "SerialPolicy"]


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


class SerialPolicy:
    """One op at a time, alone, in plan order, each after the last finished: the reference."""

    def select(self, view: Context) -> Sequence[Batch]:
        if view.in_flight:
            return ()
        for op in view.ready:
            batch = view.batch((op,))
            if view.can_admit(batch):
                return (batch,)
        return ()
