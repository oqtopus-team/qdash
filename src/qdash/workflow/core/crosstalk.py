"""Which ops may share the chip at the same time without spoiling each other's results.

Resources say who may *use* a line; a crosstalk rule says who may *run nearby*. A rule must
be downward-closed (an op admissible next to some active ops stays admissible when any of
them finishes), local (it looks at the candidate's neighborhood through
:meth:`ActiveSet.ops_on`), and pure: a deterministic function of the candidate, the active
ops, and a read-only :class:`~qdash.workflow.core.parameters.ParamStoreView` at the decision time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from qdash.workflow.core.operation import TaskRun
    from qdash.workflow.core.parameters import ParamStoreView

__all__ = ["ActiveSet", "CrosstalkRule", "NoCrosstalk"]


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
