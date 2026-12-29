"""Which ops may share the chip at the same time without spoiling each other's results.

Resources say who may *use* a line; a crosstalk rule says who may *run nearby*. Every
model obeys three laws, which the engine relies on and the tests check:

1. **Downward-closed**: if ``candidate`` is admissible next to a set of active ops, it stays
   admissible after any of them finishes. Finishing work never makes the chip less safe.
2. **Local**: a model looks only at a sparse neighborhood of the candidate's qubits
   (:meth:`ActiveSet.ops_on`), never at the whole chip, so admission stays cheap at 2048Q.
3. **Pure**: the answer is a deterministic function of ``(candidate, active ops, store
   snapshot)``; no clocks, randomness, or hidden state. The snapshot is a read-only
   :class:`~qdash.workflow.v2.state.ParamStoreView` at the decision time, so a model can ask
   which measurements are valid *now* but can never write the store.

Qubit pairs listed in an op's ``intentional_couplings`` are exempt, so a crosstalk
characterization task can deliberately drive its neighbor.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Protocol

from qdash.workflow.v2.model import Device, TaskRun

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from qdash.workflow.v2.state import ParamStoreView

__all__ = [
    "ActiveSet",
    "CrosstalkBudget",
    "CrosstalkRule",
    "DistanceRule",
    "NoCrosstalk",
]


class ActiveSet:
    """Ops currently on the hardware, indexed by qubit for local lookups."""

    def __init__(self, ops: Iterable[TaskRun] = ()) -> None:
        self._ops: dict[str, TaskRun] = {}
        self._by_qubit: dict[str, dict[str, TaskRun]] = {}
        for op in ops:
            self.add(op)

    def add(self, op: TaskRun) -> None:
        self._ops[op.op_id] = op
        for qid in op.qubits:
            self._by_qubit.setdefault(qid, {})[op.op_id] = op

    def remove(self, op_id: str) -> None:
        op = self._ops.pop(op_id, None)
        if op is None:
            return
        for qid in op.qubits:
            bucket = self._by_qubit.get(qid)
            if bucket is not None:
                bucket.pop(op_id, None)
                if not bucket:
                    del self._by_qubit[qid]

    def ops_on(self, qid: str) -> Iterable[TaskRun]:
        bucket = self._by_qubit.get(qid)
        return bucket.values() if bucket is not None else ()

    def __iter__(self) -> Iterator[TaskRun]:
        return iter(tuple(self._ops.values()))

    def __len__(self) -> int:
        return len(self._ops)

    def __contains__(self, op_id: object) -> bool:
        return op_id in self._ops


class CrosstalkRule(Protocol):
    """Decides whether ``candidate`` may start next to ``active``.

    ``provenance`` names where the model's safety claim comes from (``"none"`` when nobody
    declared one), so a report never presents an undeclared model as verified.
    """

    provenance: str

    def admissible(self, candidate: TaskRun, active: ActiveSet, store: ParamStoreView) -> bool: ...


class NoCrosstalk:
    """No crosstalk constraint beyond resources; its provenance says so explicitly."""

    provenance = "none"

    def admissible(self, candidate: TaskRun, active: ActiveSet, store: ParamStoreView) -> bool:
        return True


def _nonnegative_finite(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value) and value >= 0


def _intentional(a_op: TaskRun, b_op: TaskRun, a: str, b: str) -> bool:
    return a_op.is_intentional(a, b) or b_op.is_intentional(a, b)


class DistanceRule:
    """Two ops may run together only when their qubits are far enough apart.

    ``min_distance_by_task[name]`` is the hop distance an op of that task needs from every
    other running op; a pair needs the larger of their two distances. Distance 1 only
    separates distinct qubits; 3 or 4 is typical around cross-resonance drives.
    """

    provenance = "distance"

    def __init__(
        self,
        min_distance_by_task: Mapping[str, int],
        topology: Device | Mapping[str, Iterable[str]],
        *,
        default_distance: int = 1,
    ) -> None:
        if isinstance(topology, Device):
            self._topology = topology
        else:
            adjacency = {q: frozenset(n) for q, n in topology.items()}
            self._topology = Device("topology", {}, {}, adjacency)
        self._distance = dict(min_distance_by_task)
        self._default = default_distance
        if any(d < 1 for d in (default_distance, *self._distance.values())):
            raise ValueError("minimum distances must be at least 1")
        self._max = max([default_distance, *self._distance.values()])

    def required(self, op: TaskRun) -> int:
        return self._distance.get(op.task_name, self._default)

    def admissible(self, candidate: TaskRun, active: ActiveSet, store: ParamStoreView) -> bool:
        need_c = self.required(candidate)
        reach = max(need_c, self._max) - 1
        for qid in candidate.qubits:
            for near in self._topology.ball(qid, reach):
                for other in active.ops_on(near):
                    need = max(need_c, self.required(other)) - 1
                    if near not in self._topology.ball(qid, need):
                        continue
                    if not _intentional(candidate, other, qid, near):
                        return False
        return True


class CrosstalkBudget:
    """Each victim qubit tolerates a bounded sum of crosstalk from running aggressors.

    ``coupling_matrix[(aggressor, victim)]`` is the static crosstalk strength. A store value
    at ``(f"{aggressor}-{victim}", store_param)`` that is valid at the decision time and is a
    finite number ``>= 0`` overrides it, so measured crosstalk replaces the prior once it is
    committed; an expired, invalidated, future, negative or non-numeric measurement falls back
    to the static prior. ``uncertainty_margin`` is added to every nonzero term. Pairs absent
    from the matrix count as zero; the store refines the declared pairs. An op's own qubits
    never count against each other.

    Static strengths and the margin must be finite and ``>= 0`` and tolerances ``>= 0``: with
    only non-negative terms, finishing an op can only lower a victim's load, which keeps the
    model downward-closed.
    """

    provenance = "additive"

    def __init__(
        self,
        coupling_matrix: Mapping[tuple[str, str], float],
        tolerance_by_task: Mapping[str, float],
        *,
        default_tolerance: float = math.inf,
        uncertainty_margin: float = 0.0,
        store_param: str = "crosstalk",
    ) -> None:
        self._tolerance = dict(tolerance_by_task)
        self._default = default_tolerance
        self._margin = uncertainty_margin
        if not _nonnegative_finite(uncertainty_margin):
            raise ValueError("uncertainty_margin must be finite and >= 0")
        bad = [pair for pair, value in coupling_matrix.items() if not _nonnegative_finite(value)]
        if bad:
            raise ValueError(f"coupling strengths must be finite and >= 0: {sorted(bad)}")
        if any(math.isnan(t) or t < 0 for t in (default_tolerance, *self._tolerance.values())):
            raise ValueError("tolerances must be >= 0 and not NaN")
        self._param = store_param
        self._base = dict(coupling_matrix)
        self._aggressors: dict[str, list[str]] = {}
        self._victims: dict[str, list[str]] = {}
        for aggressor, victim in sorted(self._base):
            self._aggressors.setdefault(victim, []).append(aggressor)
            self._victims.setdefault(aggressor, []).append(victim)

    def tolerance(self, op: TaskRun) -> float:
        return self._tolerance.get(op.task_name, self._default)

    def strength(self, aggressor: str, victim: str, store: ParamStoreView) -> float:
        value = self._base.get((aggressor, victim), 0.0)
        record = store.valid_record((f"{aggressor}-{victim}", self._param))
        if record is not None and _nonnegative_finite(record.value):
            value = float(record.value)
        return value + self._margin if value > 0.0 else value

    def _load(self, victim: str, owner: TaskRun, active: ActiveSet, store: ParamStoreView) -> float:
        total = 0.0
        for aggressor in self._aggressors.get(victim, ()):
            for other in active.ops_on(aggressor):
                if other.op_id == owner.op_id or _intentional(owner, other, victim, aggressor):
                    continue
                total += self.strength(aggressor, victim, store)
        return total

    def admissible(self, candidate: TaskRun, active: ActiveSet, store: ParamStoreView) -> bool:
        own = set(candidate.qubits)
        for victim in candidate.qubits:
            if self._load(victim, candidate, active, store) > self.tolerance(candidate):
                return False
        for aggressor in candidate.qubits:
            for victim in self._victims.get(aggressor, ()):
                if victim in own:
                    continue
                for other in active.ops_on(victim):
                    if _intentional(candidate, other, aggressor, victim):
                        continue
                    added = sum(
                        self.strength(a, victim, store)
                        for a in candidate.qubits
                        if (a, victim) in self._base
                        and not _intentional(candidate, other, a, victim)
                    )
                    load = self._load(victim, other, active, store) + added
                    if load > self.tolerance(other):
                        return False
        return True
