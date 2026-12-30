"""Scheduling policies: which ready ops to start now, and how to fuse them into batches.

A policy only *proposes*. It sees a read-only :class:`Context` and places ops in a
:class:`BatchBuilder`, which answers ``add(op) -> bool`` against the engine's real resource,
validity and crosstalk checks without changing anything. The engine re-checks every
batch it is given, so a buggy policy can be slow but never unsafe.

Writing a heuristic is usually a :class:`PriorityPolicy` with one method:

```python
class ShortestFirst(PriorityPolicy):
    def rank(self, op, view):
        return (view.estimate_s(op), view.index(op))
```
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from typing_extensions import override

from qdash.workflow.v2.model import Batch, TaskRun

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.workflow.v2.engine import Admission, Engine, _Slot, _Tx
    from qdash.workflow.v2.model import Device, HardwareProfile
    from qdash.workflow.v2.state import ParamStoreView

__all__ = [
    "BatchBuilder",
    "BatchPolicy",
    "Context",
    "Policy",
    "PriorityPolicy",
    "SerialPolicy",
    "StepPolicy",
    "WavefrontPolicy",
]


class BatchBuilder:
    """Ops a policy has placed so far, grouped into batches; nothing is admitted yet."""

    def __init__(
        self,
        tx: _Tx,
        profile: HardwareProfile,
        *,
        max_batches: int | None = None,
        modes: frozenset[str] | None = None,
    ) -> None:
        self._tx = tx
        self._profile = profile
        self._max_batches = max_batches
        self._modes = modes
        self._open: dict[str, list[_Slot]] = {}

    def _may_open(self) -> bool:
        return self._max_batches is None or len(self._tx.slots) < self._max_batches

    def add(self, op: TaskRun, *, fuse: bool = True) -> bool:
        """Place ``op``, into a compatible open batch when ``fuse``; ``False`` if it cannot
        start now next to what is running and what was placed before it.

        No new batch is opened once the caller's ``max_batches`` are open, and no op of a
        mode the decision does not offer is placed: the caller would not take either.

        Raises :class:`RuntimeError` once the transaction is closed (a later
        :meth:`Context.begin`, or the end of the policy's turn).
        """
        if self._modes is not None and op.mode not in self._modes:
            return False
        key = self._profile.batch_compatibility_key(op)
        if fuse and self._profile.supports_batching:
            for slot in self._open.get(key, ()):
                if len(slot.ops) >= self._profile.max_batch_size:
                    continue
                reason = self._tx.try_place(op, slot)
                if reason is None:
                    return True
                if self._tx.slot_independent(reason):
                    return False
        if self._may_open() and self._tx.try_place(op, None) is None:
            self._open.setdefault(key, []).append(self._tx.slots[-1])
            return True
        return False

    def is_saturated(self) -> bool:
        """No further op can fit: a host resource every op claims is full."""
        return self._tx.is_saturated()

    def is_full(self, *, fuse: bool = True) -> bool:
        """No further op can be placed: the caller's ``max_batches`` are open and none of
        them can take another op (fusing is off, or each is at the profile's batch size)."""
        if self._may_open():
            return False
        if not fuse or not self._profile.supports_batching:
            return True
        limit = self._profile.max_batch_size
        return all(len(slot.ops) >= limit for slot in self._tx.slots)

    def batches(self) -> tuple[Batch, ...]:
        return tuple(
            Batch(slot.batch_id, tuple(slot.ops), slot.mode) for slot in self._tx.slots if slot.ops
        )

    def __len__(self) -> int:
        return len(self._tx.placed)


class Context:
    """Read-only snapshot of the engine at ``now`` for one policy decision."""

    def __init__(
        self,
        engine: Engine,
        now: float,
        *,
        max_batches: int | None = None,
        modes: frozenset[str] | None = None,
    ) -> None:
        self._engine = engine
        self.now = now
        self.max_batches = max_batches
        """How many batches the caller will take from this decision (``None``: all)."""
        self.modes = modes
        """The modes the engine will start ops of in this decision (``None``: any)."""
        self._ready: tuple[TaskRun, ...] | None = None

    @property
    def ready(self) -> tuple[TaskRun, ...]:
        """Ops whose predecessors are done, of the modes on offer, in canonical
        (submission) order."""
        if self._ready is None:
            ops = self._engine.ready_ops()
            if self.modes is not None:
                ops = tuple(op for op in ops if op.mode in self.modes)
            self._ready = ops
        return self._ready

    @property
    def startable(self) -> tuple[TaskRun, ...]:
        """Ready ops minus those a running batch is known to block, in canonical order.

        A policy loses nothing by considering only these: the engine would reject the others
        until the blocking batch finishes, and ops of a mode it does not start now.
        """
        ops = self._engine.startable_ops()
        if self.modes is None:
            return ops
        return tuple(op for op in ops if op.mode in self.modes)

    @property
    def profile(self) -> HardwareProfile:
        return self._engine.profile

    @property
    def device(self) -> Device:
        return self._engine.device

    @property
    def store(self) -> ParamStoreView:
        """Read-only store at :attr:`now`; policies cannot commit or invalidate facts."""
        return self._engine.store.view(self.now)

    @property
    def in_flight(self) -> int:
        """Ops admitted and not yet committed or failed (hardware, analysis, commit)."""
        return self._engine.in_flight

    @property
    def hardware_in_flight(self) -> int:
        return self._engine.hardware_in_flight

    def index(self, op: TaskRun) -> int:
        return self._engine.index(op.op_id)

    def step_rank(self, op: TaskRun) -> int:
        """Position of the op's step in the plan, by first appearance."""
        return self._engine.step_rank(op.op_id)

    def earliest_open_step(self) -> int | None:
        return self._engine.earliest_open_step()

    def estimate_s(self, op: TaskRun) -> float:
        """Estimated hardware plus analysis seconds of ``op`` run alone."""
        return self._engine.estimate_s(op)

    def remaining_chain_s(self, op: TaskRun) -> float:
        """Estimated seconds of the longest dependency chain starting at ``op``."""
        return self._engine.remaining_chain_s(op.op_id)

    def input_slack_s(self, op: TaskRun) -> float:
        """Seconds until the first of the op's inputs expires (``inf`` if none will)."""
        return self._engine.input_window(op)[1] - self.now

    def can_admit(self, batch: Batch) -> Admission:
        """Whether ``batch`` could start next to the running batches and to what the open
        selection has placed so far, in a mode on offer."""
        return self._engine.can_admit(batch, self.now, modes=self.modes)

    def begin(self) -> BatchBuilder:
        """Start placing ops; a new transaction discards the previous one."""
        return BatchBuilder(
            self._engine.begin(self.now),
            self._engine.profile,
            max_batches=self.max_batches,
            modes=self.modes,
        )


class Policy(Protocol):
    def select(self, view: Context) -> Sequence[Batch]: ...


class PriorityPolicy:
    """Greedy policy: place candidates in ``rank`` order, fusing when ``fuse`` is set."""

    fuse: bool = True

    def candidates(self, view: Context) -> Iterable[TaskRun]:
        return view.startable

    def rank(self, op: TaskRun, view: Context) -> tuple[Any, ...]:
        return (view.index(op),)

    def select(self, view: Context) -> Sequence[Batch]:
        tx = view.begin()
        if tx.is_saturated():
            return ()
        for op in sorted(self.candidates(view), key=lambda o: self.rank(o, view)):
            if tx.add(op, fuse=self.fuse) and (tx.is_saturated() or tx.is_full(fuse=self.fuse)):
                break
        return tx.batches()


class SerialPolicy(PriorityPolicy):
    """One op at a time, through commit, in canonical order: the reference baseline."""

    fuse = False

    @override
    def select(self, view: Context) -> Sequence[Batch]:
        if view.in_flight:
            return ()
        tx = view.begin()
        for op in view.startable:
            if tx.add(op, fuse=False):
                break
        return tx.batches()


class StepPolicy(PriorityPolicy):
    """V1 behavior: a step starts on any target only after it finished on all targets.

    Within the open step every admissible op starts in parallel, one hardware call each.
    """

    fuse = False

    @override
    def candidates(self, view: Context) -> Iterable[TaskRun]:
        step = view.earliest_open_step()
        return [op for op in view.startable if view.step_rank(op) == step]


class BatchPolicy(PriorityPolicy):
    """Fuse every compatible ready op, up to the profile's batch size and memory budget."""

    fuse = True


class WavefrontPolicy(PriorityPolicy):
    """Critical path first, then inputs closest to expiry; no global barrier.

    Each target advances as soon as its own inputs are ready, so slow targets, retries and
    two-qubit work in one region do not hold back the rest of the chip.
    """

    fuse = True

    @override
    def rank(self, op: TaskRun, view: Context) -> tuple[Any, ...]:
        return (-view.remaining_chain_s(op), view.input_slack_s(op), view.index(op))
