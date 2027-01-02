"""Current calibration facts: the versioned parameter store the scheduler reads.

The :class:`ParamStore` keeps the current value of each ``(site, param)`` key with its
version and its runtime validity window, and which versions of other keys it was computed
from. Overwriting a value leaves what was computed from the old one usable. Only an explicit
:meth:`ParamStore.invalidate` makes a value, and everything computed from it, unusable.
Database revisions, task history and scientific provenance are kept elsewhere.
:class:`RefreshOrder` is what a writer that refreshes a value needs to know of the submitted
ops (see :mod:`~qdash.workflow.core.dependencies`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from qdash.workflow.core.operation import (
    ParamKey,
    check_measurement,
    check_ttl,
    freeze_value,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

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

    ``version`` counts the store's own versions of the key, not the database's revisions.
    ``valid_from`` is when the scheduler learned the value, which for one read from the
    database is not when it was measured.

    ``expires_at`` is the runtime calibration TTL the scheduler enforces (``None`` never
    expires). It is not QDash provenance's ``valid_until``, which records a publication
    window. ``invalidated_by`` names what made the value unusable (see
    :meth:`ParamStore.invalidate`).
    """

    value: Any
    version: int
    valid_from: float
    expires_at: float | None
    invalidated_by: str | None = None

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


class ParamStore:
    """In-memory store of the current calibration facts, one record per key.

    Validity and invalidation only ever need the current record of a key, so
    no older version is kept: memory grows with the keys, not with the commits.
    """

    def __init__(self) -> None:
        self._current: dict[ParamKey, ParamValue] = {}
        self._ancestry: dict[ParamKey, dict[ParamKey, int]] = {}
        """Per key, the oldest version of every key its current value was computed from,
        directly or not. Fixed at the commit: replacing a key in between does not change it."""
        self._void: dict[ParamKey, tuple[int, str]] = {}
        """Per key explicitly invalidated, up to which version, and by what. It outlives the
        invalidated record: a measurement under way may still publish what it read of it."""

    def current(self, key: ParamKey) -> ParamValue | None:
        return self._current.get(key)

    def version(self, key: ParamKey) -> int:
        record = self.current(key)
        return record.version if record is not None else 0

    def value(self, key: ParamKey) -> Any:
        record = self.current(key)
        return record.value if record is not None else None

    def ancestry(self, key: ParamKey) -> Mapping[ParamKey, int]:
        """The oldest version of every key the current value of ``key`` was computed from,
        directly or not."""
        return self._ancestry.get(key, {})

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
        ttl_s: float | None = None,
        dependency_versions: Mapping[ParamKey, int] | None = None,
    ) -> ParamValue:
        """Write a new version of one key and return it; see :meth:`commit_many`."""
        records = self.commit_many(
            {key: value}, at=at, ttl_s=ttl_s, dependency_versions=dependency_versions
        )
        return records[key]

    def commit_many(
        self,
        values: Mapping[ParamKey, Any],
        *,
        at: float,
        ttl_s: float | None = None,
        dependency_versions: Mapping[ParamKey, int] | None = None,
        input_ancestry: Mapping[ParamKey, Mapping[ParamKey, int]] | None = None,
    ) -> dict[ParamKey, ParamValue]:
        """Write several values produced together by one op, as one atomic step, and return
        the new records.

        Every value is frozen deeply
        (:func:`~qdash.workflow.core.operation.freeze_value`), so no reader can change a
        committed fact in place, and checked (a bool, a non-finite or non-real number, or a
        string parsing to one is refused at any depth) before anything changes: a failure
        (``ValueError``) leaves the store exactly as it was.

        ``dependency_versions`` are the versions of the inputs the values were computed from,
        and ``input_ancestry`` the :meth:`ancestry` of each when it was read; without it, that
        of a version no longer current is unknown. A key never has itself as an ancestor: the
        new versions are not linked to the ones this very commit replaces.

        What was computed from a replaced value stays valid. Only :meth:`invalidate` stops a
        value from being used, whether it came before or after the commit: values computed
        from one invalidated meanwhile are recorded as invalid too, even when they replace
        that one.
        """
        check_ttl(ttl_s, f"commit of {sorted(values)!r}")
        frozen = {key: freeze_value(values[key]) for key in sorted(values)}
        for key, value in frozen.items():
            check_measurement(value, f"value of {key!r}")
        computed_from = self._computed_from(dependency_versions or {}, input_ancestry or {})
        invalidated_by = self._voided_by(computed_from)
        ancestry = {key: seen for key, seen in computed_from.items() if key not in frozen}
        records = {
            key: ParamValue(
                value=value,
                version=self.version(key) + 1,
                valid_from=at,
                expires_at=None if ttl_s is None else at + ttl_s,
                invalidated_by=invalidated_by,
            )
            for key, value in frozen.items()
        }
        self._current.update(records)
        self._ancestry.update(dict.fromkeys(records, ancestry))
        return records

    def revoked_by(
        self,
        inputs: Mapping[ParamKey, int],
        input_ancestry: Mapping[ParamKey, Mapping[ParamKey, int]],
    ) -> str | None:
        """What invalidated one of the versions ``inputs`` or something they were computed
        from, or ``None``; the arguments are those of :meth:`commit_many`."""
        return self._voided_by(self._computed_from(inputs, input_ancestry)) if self._void else None

    def _computed_from(
        self,
        inputs: Mapping[ParamKey, int],
        input_ancestry: Mapping[ParamKey, Mapping[ParamKey, int]],
    ) -> dict[ParamKey, int]:
        """``inputs`` and everything they were computed from, each at its oldest version."""
        found = dict(inputs)
        for key, version in inputs.items():
            if key in input_ancestry:
                inherited = input_ancestry[key]
            else:
                inherited = self.ancestry(key) if self.version(key) == version else {}
            for ancestor, seen in inherited.items():
                found[ancestor] = min(seen, found.get(ancestor, seen))
        return found

    def _voided_by(self, versions: Mapping[ParamKey, int]) -> str | None:
        """What invalidated one of these ``versions``, or ``None`` when nothing did."""
        if not self._void:
            return None
        for key in sorted(versions):
            through, by = self._void.get(key, (-1, ""))
            if versions[key] <= through:
                return by
        return None

    def invalidate(
        self, key: ParamKey, by: str, *, create_if_missing: bool = False
    ) -> tuple[ParamKey, ...]:
        """Declare the current value of ``key`` unusable, and with it everything computed from
        any version of it so far, directly or not; returns the keys hit. What a measurement
        under way computes from one of those versions is invalid once committed.

        No op reads an invalidated value until a new version of it is committed.
        ``create_if_missing`` holds a key that has no record as invalid too, without a value:
        the authority stores one that cannot be trusted or read, and without a record the key
        would pass for one that has none.
        """
        record = self.current(key)
        if record is None:
            if not create_if_missing:
                return ()
            record = ParamValue(value=None, version=1, valid_from=float("-inf"), expires_at=None)
        self._current[key] = record
        self._void[key] = (record.version, by)
        computed = sorted(k for k, ancestry in self._ancestry.items() if key in ancestry)
        hit: list[ParamKey] = []
        for affected in (key, *computed):
            current = self._current[affected]
            if current.invalidated_by is None:
                self._current[affected] = replace(current, invalidated_by=by)
                hit.append(affected)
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
