"""Current calibration facts: the versioned parameter store the scheduler reads.

The :class:`ParamStore` keeps the current value of each ``(site, param)`` key with its
version, the authority's revision of it, its runtime validity window, and the versions of
the inputs it was computed from. Overwriting a value by more than its tolerance invalidates
everything whose validity depends on the old one, transitively. :class:`RefreshOrder` is
what a writer that refreshes a value needs to know of the submitted ops (see
:mod:`~qdash.workflow.core.dependencies`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

from qdash.workflow.core.operation import (
    ParamKey,
    check_measurement,
    check_ttl,
    content_key,
    freeze_value,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

__all__ = [
    "ParamKey",
    "ParamStore",
    "ParamStoreView",
    "ParamValue",
    "RefreshOrder",
    "SnapshotValidity",
]


@dataclass(frozen=True, slots=True)
class ParamValue:
    """The current version of a key, usable from ``valid_from`` until ``expires_at``.

    ``version`` counts the store's own versions of the key, which dependencies refer to.
    ``revision`` is the authority's (the database's) revision of the value, ``None`` when
    it has none. ``calibrated_at`` is when the value was measured, on the scheduler's
    clock, and ``None`` when unknown (a value read from the database), which is not the
    time it was read: ``valid_from`` is when the scheduler learned it.

    ``expires_at`` is the runtime calibration TTL the scheduler enforces (``None`` never
    expires). It is not QDash provenance's ``valid_until``, which records a publication
    window.

    ``dependency_versions`` is the provenance: every input the value was computed from, except
    the keys the same atomic commit replaced (see :meth:`ParamStore.commit_many`).
    ``validity_dependencies`` are the ones among them whose change voids it; ``None``: all.

    ``unverified`` marks an invalidated value that was never established as a measurement: a
    write that did not succeed stored it, or the stored value cannot be read. Unlike one
    voided by a later change, not even the op that calibrates it again may start from it. Its
    ``value`` is ``None`` when the key had no record before.
    """

    key: ParamKey
    value: Any
    version: int
    valid_from: float
    expires_at: float | None
    dependency_versions: Mapping[ParamKey, int]
    source_op_id: str
    invalidated_by: str | None = None
    revision: int | None = None
    calibrated_at: float | None = None
    validity_dependencies: frozenset[ParamKey] | None = None
    unverified: bool = False

    @property
    def voided_by(self) -> Collection[ParamKey]:
        """The inputs whose change invalidates this value."""
        if self.validity_dependencies is None:
            return self.dependency_versions.keys()
        return self.validity_dependencies

    def is_valid(self, at_time: float) -> bool:
        if self.invalidated_by is not None or at_time < self.valid_from:
            return False
        return self.expires_at is None or at_time < self.expires_at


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


def _accepts_any(tolerance: float | None) -> bool:
    """Whether ``tolerance`` accepts every change, a first value included."""
    return tolerance is not None and math.isinf(tolerance)


class ParamStore:
    """In-memory store of the current calibration facts, one record per key.

    Validity, tolerance, and invalidation only ever need the current record of a key, so
    no older version is kept: memory grows with the keys, not with the commits.
    """

    def __init__(self) -> None:
        self._current: dict[ParamKey, ParamValue] = {}
        self._dependents: dict[ParamKey, set[ParamKey]] = {}

    def current(self, key: ParamKey) -> ParamValue | None:
        return self._current.get(key)

    def version(self, key: ParamKey) -> int:
        record = self.current(key)
        return record.version if record is not None else 0

    def value(self, key: ParamKey) -> Any:
        record = self.current(key)
        return record.value if record is not None else None

    def keys(self) -> tuple[ParamKey, ...]:
        return tuple(self._current)

    def values(self) -> dict[ParamKey, Any]:
        return {key: record.value for key, record in self._current.items()}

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
        revision: int | None = None,
        calibrated_at: float | None = None,
    ) -> tuple[ParamValue, tuple[ParamKey, ...]]:
        """Write a new version; returns it and the keys this overwrite invalidated.

        Dependents of the old version stay valid only when the change is within
        ``tolerance``; ``None`` invalidates them on any overwrite. ``value`` is stored deeply
        frozen (:func:`~qdash.workflow.core.operation.freeze_value`), so no reader can change a
        committed fact in place without a new version.
        """
        records, invalidated = self.commit_many(
            {key: value},
            at=at,
            source_op_id=source_op_id,
            ttl_s=ttl_s,
            dependency_versions=dependency_versions,
            tolerance=tolerance,
            revisions=None if revision is None else {key: revision},
            calibrated_at=calibrated_at,
        )
        return records[key], invalidated

    def commit_many(
        self,
        values: Mapping[ParamKey, Any],
        *,
        at: float,
        source_op_id: str,
        ttl_s: float | None = None,
        dependency_versions: Mapping[ParamKey, int] | None = None,
        tolerance: float | None = None,
        revisions: Mapping[ParamKey, int] | None = None,
        calibrated_at: float | None = None,
        relabeled: Collection[ParamKey] = (),
        validity_dependencies: Collection[ParamKey] | None = None,
    ) -> tuple[dict[ParamKey, ParamValue], tuple[ParamKey, ...]]:
        """Write several values produced together by one op, as one atomic step.

        Every value is frozen and checked first (a bool, a non-finite or non-real number, or
        a string parsing to one is refused at any depth), and every tolerance decision is
        made, before anything changes: a failure (``ValueError``) leaves the store exactly
        as it was. ``revisions`` gives the authority's revision of each value that has one.

        The new records depend on ``dependency_versions`` minus the keys written here: an
        op's outputs come from its inputs as they were before it ran, never from the old
        versions this very commit replaces. Invalidation runs only after every record is
        in place and never reaches the commit's own records, even through a chain (a new
        frequency invalidates the Rabi fit it was refined from, which the new frequency
        depends on). Only a change of one of ``validity_dependencies`` (``None``: of any
        dependency) invalidates the new records later; the others are provenance alone.

        Tolerance is judged per key. A key replaced *within* ``tolerance`` is confirmed
        unchanged, so its dependents stay valid, even when an ancestor of its old version is
        invalidated by another key of the same commit; a key replaced beyond it invalidates
        its dependents, transitively, as :meth:`commit` does. A key written for the first
        time with a value is a change too, beyond any finite tolerance: what was computed
        while it was absent (from version 0) did not see it. So is a ``relabeled`` key, whose
        value is now in another unit, whatever its number and the tolerance. Returns the
        new records and the keys invalidated.
        """
        check_ttl(ttl_s, f"commit of {sorted(values)!r}")
        frozen = {key: freeze_value(values[key]) for key in sorted(values)}
        for key, value in frozen.items():
            check_measurement(value, f"value of {key!r}")
        deps = MappingProxyType(
            {k: v for k, v in (dependency_versions or {}).items() if k not in frozen}
        )
        validity = None if validity_dependencies is None else deps.keys() & validity_dependencies
        found = revisions or {}
        previous = {key: self.current(key) for key in frozen}
        changed = {
            key: (
                frozen[key] is not None and not _accepts_any(tolerance)
                if before is None
                else key in relabeled or not _within(before.value, frozen[key], tolerance)
            )
            for key, before in previous.items()
        }
        records = {
            key: ParamValue(
                key=key,
                value=value,
                version=(before.version if before is not None else 0) + 1,
                valid_from=at,
                expires_at=None if ttl_s is None else at + ttl_s,
                dependency_versions=deps,
                source_op_id=source_op_id,
                revision=found.get(key),
                calibrated_at=calibrated_at,
                validity_dependencies=None if validity is None else frozenset(validity),
            )
            for (key, value), before in zip(frozen.items(), previous.values(), strict=True)
        }
        for key, record in records.items():
            before = previous[key]
            if before is not None:
                for dep in before.voided_by:
                    self._dependents.get(dep, set()).discard(key)
            self._current[key] = record
            for dep in record.voided_by:
                self._dependents.setdefault(dep, set()).add(key)
        protected = frozenset(records)
        invalidated: list[ParamKey] = []
        for key, record in records.items():
            if changed[key]:
                invalidated.extend(
                    self._invalidate_dependents(key, record.version, source_op_id, protected)
                )
        return records, tuple(dict.fromkeys(invalidated))

    def invalidate(
        self, key: ParamKey, by: str, *, unverified: bool = False
    ) -> tuple[ParamKey, ...]:
        """Invalidate ``key`` and everything whose validity depends on it; returns the keys
        hit. ``unverified`` says that the value of ``key`` itself cannot be trusted (see
        :class:`ParamValue`), which also holds for one already invalidated, and for one never
        recorded: a key without a record would pass for one that has no stored value. Its
        dependents are only out of date."""
        record = self.current(key)
        if record is None:
            if not unverified:
                return ()
            self._current[key] = ParamValue(
                key=key,
                value=None,
                version=1,
                valid_from=float("-inf"),
                expires_at=None,
                dependency_versions=MappingProxyType({}),
                source_op_id=by,
                invalidated_by=by,
                unverified=True,
            )
            return (key, *self._invalidate_dependents(key, 1, by))
        if record.invalidated_by is not None:
            if unverified and not record.unverified:
                self._current[key] = replace(record, invalidated_by=by, unverified=True)
            return ()
        self._current[key] = replace(record, invalidated_by=by, unverified=unverified)
        return (key, *self._invalidate_dependents(key, record.version + 1, by))

    def _invalidate_dependents(
        self,
        key: ParamKey,
        below_version: int,
        by: str,
        protected: frozenset[ParamKey] = frozenset(),
    ) -> tuple[ParamKey, ...]:
        """Invalidate, transitively, whatever depends on a version of ``key`` older than
        ``below_version``. ``protected`` keys (the fresh records of the commit causing this)
        are neither invalidated nor passed through: an op's new outputs were computed from
        inputs that were valid when it ran, and its own commit cannot revoke them."""
        hit: list[ParamKey] = []
        stack = [(key, below_version)]
        while stack:
            source, version = stack.pop()
            for dependent in sorted(self._dependents.get(source, ())):
                if dependent in protected:
                    continue
                record = self.current(dependent)
                if record is None or record.invalidated_by is not None:
                    continue
                if record.dependency_versions.get(source, version) >= version:
                    continue
                self._current[dependent] = replace(record, invalidated_by=by)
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
        """Whether the op was admitted and has not finished."""
        ...

    def ancestors(self, op_id: str) -> set[str]:
        """Every unfinished op the op transitively waits for."""
        ...
