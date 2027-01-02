"""Policies the simulator compares the production ones with: V1's step barrier, and a
critical-path wavefront. They read the scheduler's public state only."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.workflow.core.policy import fused
from qdash.workflow.core.scheduler import TERMINAL

from ._sim_model import SimProfile

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.workflow.core.operation import Batch, TaskRun
    from qdash.workflow.core.policy import Context
    from qdash.workflow.core.scheduler import Scheduler


def estimate_s(engine: Scheduler, op: TaskRun) -> float:
    """Estimated hardware plus analysis seconds of ``op`` run alone."""
    if op.is_barrier:
        return 0.0
    profile = engine.profile
    analyze = profile.estimate_analyze_duration(op) if isinstance(profile, SimProfile) else 0.0
    return profile.estimate_hardware_duration((op,)) + analyze


class PriorityPolicy:
    """Greedy policy: candidates in ``rank`` order, fused when ``fuse`` is set."""

    fuse: bool = True

    def candidates(self, view: Context) -> Iterable[TaskRun]:
        return view.ready

    def rank(self, op: TaskRun, view: Context) -> tuple[Any, ...]:
        return (view.scheduler.index(op.op_id),)

    def select(self, view: Context) -> Sequence[Batch]:
        ops = sorted(self.candidates(view), key=lambda o: self.rank(o, view))
        return fused(view, ops) if self.fuse else [view.batch((op,)) for op in ops]


class StepPolicy(PriorityPolicy):
    """V1 behavior: a step starts on any target only after it finished on all targets.

    Within the open step every admissible op starts in parallel, one hardware call each.
    """

    fuse = False

    @override
    def candidates(self, view: Context) -> Iterable[TaskRun]:
        engine = view.scheduler
        ranks: dict[str, int] = {}
        for op in engine.ops():
            ranks.setdefault(op.step_id, len(ranks))
        open_steps = [
            ranks[op.step_id] for op in engine.ops() if engine.status(op.op_id) not in TERMINAL
        ]
        step = min(open_steps, default=None)
        return [op for op in view.ready if ranks[op.step_id] == step]


class WavefrontPolicy(PriorityPolicy):
    """Critical path first, then inputs closest to expiry; no global barrier.

    Each target advances as soon as its own inputs are ready, so slow targets and two-qubit
    work in one region do not hold back the rest of the chip.
    """

    def __init__(self) -> None:
        self._chains: dict[str, float] = {}
        self._successors: dict[str, list[str]] = {}
        self._known = -1

    @override
    def select(self, view: Context) -> Sequence[Batch]:
        # Chains change only when ops are submitted: recompute them then, once per decision.
        ops = view.scheduler.ops()
        if len(ops) != self._known:
            self._successors = {}
            for op in ops:
                state = view.scheduler.state(op.op_id)
                assert state is not None
                for pred in state.preds:
                    self._successors.setdefault(pred, []).append(op.op_id)
            self._chains, self._known = {}, len(ops)
        return super().select(view)

    def _chain_s(self, engine: Scheduler, op_id: str) -> float:
        """Estimated seconds from starting ``op_id`` to the end of its longest descendant
        chain."""
        # Edges to ops that already finished may close a cycle (a refresh writer and its
        # stale reader): an op on the current path counts as no further chain.
        chains, stack, on_path = self._chains, [op_id], {op_id}
        while stack:
            current = stack[-1]
            successors = [s for s in self._successors.get(current, ()) if s not in on_path]
            pending = [s for s in successors if s not in chains]
            if pending:
                stack.append(pending[0])
                on_path.add(pending[0])
                continue
            tail = max((chains[s] for s in successors), default=0.0)
            state = engine.state(current)
            assert state is not None
            chains[current] = estimate_s(engine, state.op) + tail
            on_path.discard(stack.pop())
        return chains[op_id]

    @override
    def rank(self, op: TaskRun, view: Context) -> tuple[Any, ...]:
        engine = view.scheduler
        slack = engine.input_window(op)[1] - view.now
        return (-self._chain_s(engine, op.op_id), slack, engine.index(op.op_id))
