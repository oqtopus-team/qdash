"""Scheduling policies: which ready ops to start now, grouped into proposed batches.

A policy only *proposes*. It sees a read-only :class:`Context` and returns batches; the
engine admits each as far as it can start now (every op re-checked against the real
resource, validity and crosstalk checks), so a buggy policy can be slow but never unsafe.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from qdash.workflow.v2.model import Batch, TaskRun

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.workflow.v2.engine import Admission, Engine
    from qdash.workflow.v2.model import HardwareProfile
    from qdash.workflow.v2.state import ParamStoreView

__all__ = ["BatchPolicy", "Context", "Policy", "SerialPolicy"]


class Context:
    """Read-only view of the engine at ``now`` for one policy decision."""

    def __init__(
        self,
        engine: Engine,
        now: float,
        *,
        max_batches: int | None = None,
        modes: frozenset[str] | None = None,
    ) -> None:
        self.engine = engine
        """The engine, to read from: a policy never changes it."""
        self.now = now
        self.max_batches = max_batches
        """How many batches the caller will take from this decision (``None``: all)."""
        self.modes = modes
        """The modes the engine starts ops of in this decision (``None``: any)."""

    @property
    def ready(self) -> tuple[TaskRun, ...]:
        """Ops whose predecessors are done, of the modes on offer, in plan order."""
        ops = self.engine.ready_ops()
        return ops if self.modes is None else tuple(op for op in ops if op.mode in self.modes)

    @property
    def profile(self) -> HardwareProfile:
        return self.engine.profile

    @property
    def store(self) -> ParamStoreView:
        """Read-only store at :attr:`now`."""
        return self.engine.store.view(self.now)

    @property
    def in_flight(self) -> int:
        """Ops admitted and not finished yet (``running``)."""
        return self.engine.in_flight

    def batch(self, ops: Iterable[TaskRun]) -> Batch:
        """``ops`` as one proposed batch, under a fresh batch ID."""
        ops = tuple(ops)
        return Batch(self.engine.new_batch_id(), ops, ops[0].mode)

    def can_admit(self, batch: Batch) -> Admission:
        """Whether ``batch`` could start now next to what runs, in a mode on offer."""
        return self.engine.can_admit(batch, self.now, modes=self.modes)


class Policy(Protocol):
    def select(self, view: Context) -> Sequence[Batch]: ...


def fused(view: Context, ops: Iterable[TaskRun]) -> list[Batch]:
    """``ops`` grouped by what may share a hardware call (one mode, one compatibility key,
    whatever the profile's key leaves out), each group in order: the engine starts as much
    of each as fits, in batches of the profile's size."""
    groups: dict[tuple[str, str], list[TaskRun]] = {}
    for op in ops:
        groups.setdefault((op.mode, view.profile.batch_compatibility_key(op)), []).append(op)
    return [view.batch(group) for group in groups.values()]


class BatchPolicy:
    """Fuse every compatible ready op, in plan order, and stay in one mode while it can.

    While a mode runs (or was started last), ready ops of that mode go first, and other
    modes are proposed only once no op of it can start: a chip that switches between
    one-qubit and cross-resonance work per batch would set its session up again each time.
    No op waits forever on that: a mode with nothing that can start never holds back another.
    """

    def select(self, view: Context) -> Sequence[Batch]:
        ready = view.ready
        current = view.engine.running_modes() or {view.engine.last_mode}
        staying = [op for op in ready if op.mode in current]
        if len(staying) < len(ready) and any(view.can_admit(view.batch((op,))) for op in staying):
            return fused(view, staying)
        return fused(view, ready)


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
