"""The read/write dependencies between ops, derived in submission order.

:func:`derive_rw_dependencies` orders ops the way a serial run in submission order would:
read-after-write, write-after-read, and write-after-write, in time linear in the accesses.
:class:`DependencyTracker` derives them one op at a time, as the scheduler submits them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from qdash.workflow.core.operation import ParamKey, TaskRun
    from qdash.workflow.core.parameters import RefreshOrder

__all__ = ["DependencyTracker", "derive_rw_dependencies"]


@dataclass
class DependencyTracker:
    """Incremental RW/WR/WW dependency derivation in submission order.

    Each :meth:`add` costs time linear in the op's reads and writes plus the edges it gets:
    every read creates at most one write-after-read edge later, so the total stays linear.
    A barrier op depends on the previous barrier and every op since it; later ops depend on
    it. A stopping barrier (``on_failure="stop"``) depends on every op since the previous
    stopping one, across ordering barriers (``"continue"``), so a failure before an ordering
    barrier still stops it; an ordering barrier depends on the last stopping one too.

    Predecessors are of two kinds (see :meth:`order_only`). The writer of a key the op
    reads (a true data dependency), the earlier calls of its step (``after``) and barriers
    may stop it when they do not succeed. A reader of a key the op overwrites
    (write-after-read) and the previous writer of a key it overwrites without reading it
    (write-after-write) only order it: it waits until they ended, however they ended.
    """

    _last_writer: dict[ParamKey, str] = field(default_factory=dict)
    _readers: dict[ParamKey, list[str]] = field(default_factory=dict)
    _since_barrier: list[str] = field(default_factory=list)
    _barrier: str | None = None
    _since_stop_barrier: list[str] = field(default_factory=list)
    _stop_barrier: str | None = None
    _reads: dict[str, frozenset[ParamKey]] = field(default_factory=dict)
    _all_readers: dict[ParamKey, list[str]] = field(default_factory=dict)
    _writers: dict[ParamKey, list[str]] = field(default_factory=dict)
    _order_only: dict[str, frozenset[str]] = field(default_factory=dict)

    def order_only(self, op_id: str) -> frozenset[str]:
        """The predecessors of ``op_id`` that only order it (write-after-read and
        write-after-write): one that failed or was skipped never stops it."""
        return self._order_only.get(op_id, frozenset())

    def add(self, op: TaskRun) -> frozenset[str]:
        """Predecessors of ``op`` appended in submission order."""
        preds, _deferred = self._add(op, None)
        return preds

    def add_refresh(
        self, op: TaskRun, order: RefreshOrder
    ) -> tuple[frozenset[str], tuple[str, ...]]:
        """Add a refresh writer that slots in *before* the work still waiting to start.

        A plain append would make the new writer wait for ops that themselves wait for its
        fresh value: readers of a key it writes, a read-modify-write op that reads and
        rewrites that key (the whole trailing chain of such unstarted rewriters, deferred
        together or not at all), or a barrier that waits on them. Such an op is deferred
        (returned instead of becoming a predecessor; the caller makes it depend on ``op``)
        only while it is unstarted and ``op`` reads nothing it wrote. Everything else stays
        before ``op``: a blind overwrite, a reader still running (of any version of the
        key), and every ancestor of an op that stays, decided consistently over all the
        keys ``op`` writes. A deferred read-modify-write op stays the key's last writer, and
        deferred readers stay registered as readers, so later work still orders after them.
        """
        return self._add(op, order)

    def _add(
        self, op: TaskRun, order: RefreshOrder | None
    ) -> tuple[frozenset[str], tuple[str, ...]]:
        preds: dict[str, None] = {}
        if op.is_barrier:
            stops = op.on_failure == "stop"
            preds.update(dict.fromkeys(self._since_stop_barrier if stops else self._since_barrier))
            for barrier in (self._barrier, self._stop_barrier):
                if barrier is not None:
                    preds[barrier] = None
            self._barrier = op.op_id
            self._since_barrier = []
            if stops:
                self._stop_barrier = op.op_id
                self._since_stop_barrier = []
            self._reads[op.op_id] = frozenset()
            return frozenset(preds), ()
        sources = {w for key in op.reads if (w := self._last_writer.get(key)) is not None}
        sources |= op.after
        unstarted = order.unstarted if order is not None else None

        def deferrable(other: str) -> bool:
            return (
                unstarted is not None
                and other != op.op_id
                and other not in sources
                and unstarted(other)
            )

        def with_ancestors(ops: Iterable[str]) -> set[str]:
            found = set(ops)
            if order is not None:
                for other in tuple(found):
                    found |= order.ancestors(other)
            return found

        # Decide deferral for every key at once: an op that must stay before the refresh
        # writer on one key (a blind overwrite, an input of the writer, a running reader, a
        # reader of an undeferred version), and every ancestor of it, stays before it on
        # every key, so repeat until stable.
        pinned = with_ancestors(sources)
        while True:
            preds = {}
            preds.update(dict.fromkeys(sorted(sources)))
            moved: dict[str, None] = {}
            deferred: dict[ParamKey, list[str]] = {}
            kept_writer: set[ParamKey] = set()
            stays: set[str] = set()
            free = _Free(pinned, deferrable)

            barrier = self._barrier
            if barrier is not None:
                if free(barrier):
                    moved[barrier] = None
                else:
                    preds[barrier] = None
                    stays.add(barrier)
            for key in sorted(op.writes):
                readers = self._live_readers(key, order)
                # Only readers of the chain's own (latest) version must follow the chain; a
                # reader of an earlier version, running or not, merely precedes ``op``.
                latest = set(self._readers.get(key, ()))
                writer = self._last_writer.get(key)
                if writer is not None:
                    chain = self._unstarted_rewriters(key, unstarted)
                    if (
                        chain
                        and all(key in self._reads[w] and free(w) for w in chain)
                        and all(free(r) for r in readers if r in latest)
                    ):
                        moved.update(dict.fromkeys(chain))
                        kept_writer.add(key)
                        # ``op`` slots in right after the writer before the chain, which may
                        # still be running: it must finish first.
                        before = self._writer_before(key, chain)
                        if before is not None:
                            preds[before] = None
                            stays.add(before)
                    else:
                        preds[writer] = None
                        stays.update((writer, *chain))
                for reader in readers:
                    if free(reader):
                        deferred.setdefault(key, []).append(reader)
                        moved[reader] = None
                    else:
                        preds[reader] = None
                        stays.add(reader)
            staying = with_ancestors(stays)
            if staying.isdisjoint(moved):
                break
            pinned |= staying
        self._reads[op.op_id] = op.reads
        for key in op.reads:
            if key not in op.writes:
                self._readers.setdefault(key, []).append(op.op_id)
                self._all_readers.setdefault(key, []).append(op.op_id)
        for key in op.writes:
            history = self._writers.setdefault(key, [])
            if key in kept_writer:
                start = len(history) - len(self._unstarted_rewriters(key, unstarted))
                history.insert(start, op.op_id)
                continue
            history.append(op.op_id)
            self._last_writer[key] = op.op_id
            self._readers[key] = deferred.get(key, [])
        self._since_barrier.append(op.op_id)
        self._since_stop_barrier.append(op.op_id)
        preds.pop(op.op_id, None)
        kept = frozenset(p for p in preds if p not in moved)
        # Data sources, earlier calls of its step and barriers may stop it; the rest (readers
        # of what it overwrites, the previous writer of what it overwrites blindly) order it.
        hard = set(sources)
        if self._barrier is not None:
            hard.add(self._barrier)
        self._order_only[op.op_id] = frozenset(p for p in kept if p not in hard)
        return kept, tuple(moved)

    def _writer_before(self, key: ParamKey, chain: list[str]) -> str | None:
        history = self._writers.get(key, [])
        start = len(history) - len(chain)
        return history[start - 1] if start > 0 else None

    def _live_readers(self, key: ParamKey, order: RefreshOrder | None) -> list[str]:
        """Readers of any version of ``key`` that are unstarted or still running.

        A plain append only needs the readers of the current version; a refresh writer may
        slot in before an unstarted rewriter, so readers of older versions matter too.
        """
        current = self._readers.get(key, [])
        if order is None:
            return list(current)
        everyone = dict.fromkeys([*self._all_readers.get(key, ()), *current])
        return [r for r in everyone if order.unstarted(r) or order.running(r)]

    def _unstarted_rewriters(
        self, key: ParamKey, unstarted: Callable[[str], bool] | None
    ) -> list[str]:
        """The trailing run of writers of ``key``, in logical order, not started yet."""
        if unstarted is None:
            return []
        history = self._writers.get(key, [])
        start = len(history)
        while start > 0 and unstarted(history[start - 1]):
            start -= 1
        return history[start:]

    def writers(self, key: ParamKey) -> tuple[str, ...]:
        """Every writer of ``key`` in logical order, refresh writers where they run."""
        return tuple(self._writers.get(key, ()))

    def writer_of(self, key: ParamKey) -> str | None:
        return self._last_writer.get(key)


@dataclass(frozen=True)
class _Free:
    """Whether an op may move behind a refresh writer, given the ops pinned before it."""

    pinned: frozenset[str] | set[str]
    deferrable: Callable[[str], bool]

    def __call__(self, other: str) -> bool:
        return other not in self.pinned and self.deferrable(other)


def derive_rw_dependencies(ops: Iterable[TaskRun]) -> dict[str, frozenset[str]]:
    """``op_id -> predecessor op_ids`` that a serial run in this order implies."""
    tracker = DependencyTracker()
    return {op.op_id: tracker.add(op) for op in ops}
