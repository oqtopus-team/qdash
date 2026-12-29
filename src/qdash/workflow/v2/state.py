"""Versioned calibration facts and the read/write dependencies between ops.

The :class:`ParamStore` keeps every committed value of a ``(site, param)`` key with its version,
validity window, and the versions of the inputs it was computed from. Overwriting a value by
more than its tolerance invalidates everything computed from the old one, transitively.

:func:`derive_rw_dependencies` orders ops the way a serial run in submission order would:
read-after-write, write-after-read, and write-after-write, in time linear in the accesses.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

from qdash.workflow.v2.model import ParamKey, TaskRun, check_ttl, content_key, freeze_value

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

__all__ = [
    "DependencyTracker",
    "ParamKey",
    "ParamStore",
    "ParamStoreView",
    "ParamValue",
    "RefreshOrder",
    "SnapshotValidity",
    "derive_rw_dependencies",
]


@dataclass(frozen=True, slots=True)
class ParamValue:
    """One committed version of a key, valid from ``valid_from`` until ``valid_until``."""

    key: ParamKey
    value: Any
    version: int
    valid_from: float
    valid_until: float | None
    dependency_versions: Mapping[ParamKey, int]
    source_op_id: str
    invalidated_by: str | None = None

    def is_valid(self, at_time: float) -> bool:
        if self.invalidated_by is not None or at_time < self.valid_from:
            return False
        return self.valid_until is None or at_time < self.valid_until


@dataclass(frozen=True)
class SnapshotValidity:
    """How many required keys are valid at one instant, and why the others are not."""

    ratio: float
    missing: tuple[ParamKey, ...] = ()
    expired: tuple[ParamKey, ...] = ()
    invalidated: tuple[ParamKey, ...] = ()

    @property
    def valid(self) -> bool:
        return not (self.missing or self.expired or self.invalidated)

    @property
    def invalid_keys(self) -> tuple[ParamKey, ...]:
        return self.missing + self.expired + self.invalidated


def _within(old: Any, new: Any, tolerance: float | None) -> bool:
    if tolerance is None:
        return False
    if isinstance(old, bool) or isinstance(new, bool):
        return content_key(old) == content_key(new)
    if isinstance(old, int | float) and isinstance(new, int | float):
        return bool(math.isfinite(old) and math.isfinite(new) and abs(new - old) <= tolerance)
    return content_key(old) == content_key(new)


class ParamStore:
    """In-memory versioned store of calibration facts."""

    def __init__(self) -> None:
        self._history: dict[ParamKey, list[ParamValue]] = {}
        self._dependents: dict[ParamKey, set[ParamKey]] = {}

    def current(self, key: ParamKey) -> ParamValue | None:
        history = self._history.get(key)
        return None if history is None else history[-1]

    def history(self, key: ParamKey) -> tuple[ParamValue, ...]:
        return tuple(self._history.get(key, ()))

    def version(self, key: ParamKey) -> int:
        record = self.current(key)
        return record.version if record is not None else 0

    def value(self, key: ParamKey) -> Any:
        record = self.current(key)
        return record.value if record is not None else None

    def keys(self) -> tuple[ParamKey, ...]:
        return tuple(self._history)

    def values(self) -> dict[ParamKey, Any]:
        return {key: history[-1].value for key, history in self._history.items()}

    def commit(
        self,
        key: ParamKey,
        value: Any,
        *,
        at: float,
        source_op_id: str,
        ttl_s: float | None = None,
        dependency_versions: Mapping[ParamKey, int] | None = None,
        tolerance: float | None = None,
    ) -> tuple[ParamValue, tuple[ParamKey, ...]]:
        """Write a new version; returns it and the keys this overwrite invalidated.

        Dependents of the old version stay valid only when the change is within
        ``tolerance``; ``None`` invalidates them on any overwrite. ``value`` is stored deeply
        frozen (:func:`~qdash.workflow.v2.model.freeze_value`), so no reader can change a
        committed fact in place without a new version.
        """
        check_ttl(ttl_s, f"commit of {key!r}")
        value = freeze_value(value)
        previous = self.current(key)
        deps = MappingProxyType(dict(dependency_versions or {}))
        record = ParamValue(
            key=key,
            value=value,
            version=(previous.version if previous else 0) + 1,
            valid_from=at,
            valid_until=None if ttl_s is None else at + ttl_s,
            dependency_versions=deps,
            source_op_id=source_op_id,
        )
        if previous is not None:
            for dep in previous.dependency_versions:
                self._dependents.get(dep, set()).discard(key)
        self._history.setdefault(key, []).append(record)
        for dep in deps:
            if dep != key:
                self._dependents.setdefault(dep, set()).add(key)
        invalidated: tuple[ParamKey, ...] = ()
        if previous is not None and not _within(previous.value, value, tolerance):
            invalidated = self._invalidate_dependents(key, record.version, source_op_id)
        return record, invalidated

    def invalidate(self, key: ParamKey, by: str) -> tuple[ParamKey, ...]:
        """Invalidate ``key`` and everything computed from it; returns the keys hit."""
        record = self.current(key)
        if record is None or record.invalidated_by is not None:
            return ()
        self._history[key][-1] = replace(record, invalidated_by=by)
        return (key, *self._invalidate_dependents(key, record.version + 1, by))

    def _invalidate_dependents(
        self, key: ParamKey, below_version: int, by: str
    ) -> tuple[ParamKey, ...]:
        hit: list[ParamKey] = []
        stack = [(key, below_version)]
        while stack:
            source, version = stack.pop()
            for dependent in sorted(self._dependents.get(source, ())):
                record = self.current(dependent)
                if record is None or record.invalidated_by is not None:
                    continue
                if record.dependency_versions.get(source, version) >= version:
                    continue
                self._history[dependent][-1] = replace(record, invalidated_by=by)
                hit.append(dependent)
                stack.append((dependent, record.version + 1))
        return tuple(hit)

    def view(self, at: float) -> ParamStoreView:
        """A read-only view of this store at time ``at``."""
        return ParamStoreView(self, at)

    def is_valid(self, key: ParamKey, at_time: float) -> bool:
        record = self.current(key)
        return record is not None and record.is_valid(at_time)

    def validate_snapshot(
        self, required_keys: Iterable[ParamKey], at_time: float
    ) -> SnapshotValidity:
        """Validity of ``required_keys`` at one instant."""
        missing: list[ParamKey] = []
        expired: list[ParamKey] = []
        invalidated: list[ParamKey] = []
        total = 0
        for key in dict.fromkeys(required_keys):
            total += 1
            record = self.current(key)
            if record is None:
                missing.append(key)
            elif record.invalidated_by is not None:
                invalidated.append(key)
            elif not record.is_valid(at_time):
                expired.append(key)
        bad = len(missing) + len(expired) + len(invalidated)
        return SnapshotValidity(
            ratio=1.0 if total == 0 else (total - bad) / total,
            missing=tuple(missing),
            expired=tuple(expired),
            invalidated=tuple(invalidated),
        )


class ParamStoreView:
    """Read-only view of a :class:`ParamStore` at one instant ``at``.

    Policies and crosstalk rules receive this instead of the store, so they can read
    facts but never commit or invalidate them, and ``valid_record`` answers for the time of
    the decision, not for whenever the record was written.
    """

    def __init__(self, store: ParamStore, at: float) -> None:
        self._store = store
        self.at = at

    def current(self, key: ParamKey) -> ParamValue | None:
        return self._store.current(key)

    def valid_record(self, key: ParamKey) -> ParamValue | None:
        """The current record of ``key`` if it is valid at :attr:`at`, else ``None``."""
        record = self._store.current(key)
        return record if record is not None and record.is_valid(self.at) else None

    def version(self, key: ParamKey) -> int:
        return self._store.version(key)

    def value(self, key: ParamKey) -> Any:
        return self._store.value(key)

    def keys(self) -> tuple[ParamKey, ...]:
        return self._store.keys()

    def values(self) -> dict[ParamKey, Any]:
        return self._store.values()

    def is_valid(self, key: ParamKey) -> bool:
        return self._store.is_valid(key, self.at)

    def validate_snapshot(self, required_keys: Iterable[ParamKey]) -> SnapshotValidity:
        return self._store.validate_snapshot(required_keys, self.at)


class RefreshOrder(Protocol):
    """What a refresh writer needs to know about submitted ops to slot in safely."""

    def unstarted(self, op_id: str) -> bool:
        """Whether the op has not been admitted yet (it waits on dependencies or is ready)."""
        ...

    def running(self, op_id: str) -> bool:
        """Whether the op was admitted and has not finished (hardware, analysis, commit)."""
        ...

    def ancestors(self, op_id: str) -> set[str]:
        """Every unfinished op the op transitively waits for."""
        ...


@dataclass
class DependencyTracker:
    """Incremental RW/WR/WW dependency derivation in submission order.

    Each :meth:`add` costs time linear in the op's reads and writes plus the edges it gets:
    every read creates at most one write-after-read edge later, so the total stays linear.
    A barrier op depends on every op since the previous barrier; later ops depend on it.
    """

    _last_writer: dict[ParamKey, str] = field(default_factory=dict)
    _readers: dict[ParamKey, list[str]] = field(default_factory=dict)
    _since_barrier: list[str] = field(default_factory=list)
    _barrier: str | None = None
    _reads: dict[str, frozenset[ParamKey]] = field(default_factory=dict)
    _all_readers: dict[ParamKey, list[str]] = field(default_factory=dict)
    _writers: dict[ParamKey, list[str]] = field(default_factory=dict)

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
            preds.update(dict.fromkeys(self._since_barrier))
            if self._barrier is not None:
                preds[self._barrier] = None
            self._barrier = op.op_id
            self._since_barrier = []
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
        preds.pop(op.op_id, None)
        return frozenset(p for p in preds if p not in moved), tuple(moved)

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
