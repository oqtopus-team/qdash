"""In-memory calibration state store for tests.

It honors the same ``CalibrationStateStore`` contract as the MongoDB store, because both run
the shared write algorithm; only the storage primitives differ. Each primitive runs under
one lock, as each MongoDB single-document operation is atomic, and the daily history keeps
one snapshot per target that an older ``data_revision`` never replaces.
"""

from __future__ import annotations

import threading
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import encode_bson
from qdash.repository.calibration_state._atomic import (
    AtomicCalibrationStateStore,
    Attribution,
    StoredTarget,
    TargetState,
)
from qdash.repository.calibration_state.types import StoredParameter, parameter_matches
from qdash.repository.calibration_state.validation import check_parameter_name, check_target

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence
    from datetime import datetime

    from qdash.repository.calibration_state.types import CalibrationTarget
    from qdash.repository.daily_history import SnapshotSource


@dataclass
class InMemoryCalibrationRecord:
    """One stored qubit or coupling."""

    project_id: str
    chip_id: str
    qid: str
    target_type: str
    username: str
    user_id: str | None = None
    status: str = "active"
    data: dict[str, Any] = field(default_factory=dict)
    data_revision: int = 0
    data_revisions: dict[str, int] = field(default_factory=dict)
    data_unsettled: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=now)


@dataclass(frozen=True)
class InMemoryHistoryEntry:
    """One daily history snapshot the store recorded."""

    project_id: str | None
    chip_id: str
    qid: str
    target_type: str
    username: str
    data: dict[str, Any]
    source: SnapshotSource


class InMemoryCalibrationStateStore(AtomicCalibrationStateStore):
    """Keeps calibration targets in a dict; ``history`` lists today's snapshot of each."""

    def __init__(self, user_ids: Mapping[str, str] | None = None) -> None:
        """Create an empty store; ``user_ids`` maps a username to its recorded user ID."""
        self._lock = threading.RLock()
        self._records: dict[int, InMemoryCalibrationRecord] = {}
        self._next_key = 0
        self._user_ids: dict[str, str] = dict(user_ids or {})
        self._snapshots: dict[tuple[str | None, str, str, str], InMemoryHistoryEntry] = {}

    @property
    def history(self) -> list[InMemoryHistoryEntry]:
        """The daily snapshot of every target written with history, in first-write order."""
        with self._lock:
            return list(self._snapshots.values())

    def seed(
        self,
        target: CalibrationTarget,
        data: Mapping[str, Any],
        *,
        username: str = "seed",
        status: str = "active",
    ) -> None:
        """Store a target with ``data`` as it is, without validation or history."""
        if target.project_id is None:
            raise ValueError("A seeded calibration target needs a project")
        with self._lock:
            self._records[self._allocate_key()] = InMemoryCalibrationRecord(
                project_id=target.project_id,
                chip_id=target.chip_id,
                qid=target.qid,
                target_type=target.target_type,
                username=username,
                status=status,
                data=deepcopy(dict(data)),
            )

    def remove(self, target: CalibrationTarget) -> None:
        """Delete a stored target, as deleting its chip does; its history is kept."""
        with self._lock:
            found = self._locate(target, username=None)
            if found is not None:
                del self._records[found]

    def record(self, target: CalibrationTarget) -> InMemoryCalibrationRecord | None:
        """A copy of the stored target, metadata included, or None when it is absent."""
        with self._lock:
            found = self._locate(target, username=None)
            return deepcopy(self._records[found]) if found is not None else None

    @override
    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The stored parameters (only ``names`` when given), or None when the target is absent."""
        check_target(target)
        if target.project_id is None:
            raise ValueError("Only a calibration target in a project can be read")
        with self._lock:
            found = self._locate(target, username=None)
            if found is None:
                return None
            data = self._records[found].data
            if names is not None:
                wanted = {check_parameter_name(name) for name in names}
                data = {name: value for name, value in data.items() if name in wanted}
            return deepcopy(data)

    def _allocate_key(self) -> int:
        self._next_key += 1
        return self._next_key

    def _locate(self, target: CalibrationTarget, username: str | None) -> int | None:
        for key, record in self._records.items():
            if (
                record.target_type == target.target_type
                and record.chip_id == target.chip_id
                and record.qid == target.qid
                and (
                    record.project_id == target.project_id
                    if target.project_id is not None
                    else record.username == username
                )
            ):
                return key
        return None

    @override
    def _find(self, target: CalibrationTarget, username: str) -> StoredTarget | None:
        with self._lock:
            found = self._locate(target, username)
            if found is None:
                return None
            return self._stored(found)

    def _stored(self, key: int) -> StoredTarget:
        record = self._records[key]
        return StoredTarget(
            key=key,
            project_id=record.project_id,
            # Zero-padded, so IDs order as the targets were created.
            document_id=f"{key:024d}",
            created_at=record.created_at,
            state=self._state(record),
        )

    @staticmethod
    def _state(record: InMemoryCalibrationRecord) -> TargetState:
        return TargetState(
            data=deepcopy(record.data),
            revision=record.data_revision,
            revisions=dict(record.data_revisions),
            unsettled=deepcopy(record.data_unsettled),
            username=record.username,
            user_id=record.user_id,
        )

    @override
    def _load(self, key: Hashable) -> TargetState | None:
        with self._lock:
            record = self._records.get(key) if isinstance(key, int) else None
            return self._state(record) if record is not None else None

    @override
    def _update(
        self,
        key: Hashable,
        *,
        conditions: Mapping[str, StoredParameter],
        revisions: Mapping[str, int],
        set_values: Mapping[str, Any],
        unset_names: Sequence[str],
        attribution: Attribution | None,
        restored_revisions: Mapping[str, int] | None = None,
        unsettled_conditions: Mapping[str, StoredParameter] | None = None,
        unsettled: Mapping[str, dict[str, Any] | None] | None = None,
    ) -> TargetState | None:
        with self._lock:
            record = self._records.get(key) if isinstance(key, int) else None
            if record is None:
                return None
            if (
                not all(
                    parameter_matches(StoredParameter.of(record.data, name), expected)
                    for name, expected in conditions.items()
                )
                or any(
                    record.data_revisions.get(name, 0) != revision
                    for name, revision in revisions.items()
                )
                or not all(
                    parameter_matches(StoredParameter.of(record.data_unsettled, name), expected)
                    for name, expected in (unsettled_conditions or {}).items()
                )
            ):
                return None
            before = self._state(record)
            for name, value in set_values.items():
                record.data[name] = deepcopy(value)
            for name in unset_names:
                record.data.pop(name, None)
            if set_values or unset_names:
                record.data_revision += 1
            for name, entry in (unsettled or {}).items():
                if entry is None:
                    record.data_unsettled.pop(name, None)
                else:
                    record.data_unsettled[name] = deepcopy(entry)
            restored = restored_revisions or {}
            for name in [*set_values, *unset_names]:
                if name not in restored:
                    record.data_revisions[name] = record.data_revisions.get(name, 0) + 1
                elif restored[name]:
                    record.data_revisions[name] = restored[name]
                else:
                    record.data_revisions.pop(name, None)
            if attribution is not None:
                record.username = attribution.username
                record.user_id = attribution.user_id
            return before

    @override
    def _insert(
        self,
        target: CalibrationTarget,
        data: dict[str, Any],
        attribution: Attribution,
        unsettled: dict[str, dict[str, Any]],
    ) -> StoredTarget | None:
        if target.project_id is None:
            raise ValueError("Only a calibration target in a project can be created")
        with self._lock:
            if self._locate(target, username=None) is not None:
                return None
            key = self._allocate_key()
            self._records[key] = InMemoryCalibrationRecord(
                project_id=target.project_id,
                chip_id=target.chip_id,
                qid=target.qid,
                target_type=target.target_type,
                username=attribution.username,
                user_id=attribution.user_id,
                data=deepcopy(data),
                data_revision=1,
                data_revisions=dict.fromkeys(data, 1),
                data_unsettled=deepcopy(unsettled),
            )
            return self._stored(key)

    @override
    def _record_history(
        self,
        target: CalibrationTarget,
        project_id: str | None,
        data: dict[str, Any],
        attribution: Attribution,
        source: SnapshotSource,
    ) -> None:
        key = (project_id, target.chip_id, target.qid, target.target_type)
        with self._lock:
            stored = self._snapshots.get(key)
            if not source.supersedes(stored.source if stored is not None else None):
                return
            self._snapshots[key] = InMemoryHistoryEntry(
                project_id=project_id,
                chip_id=target.chip_id,
                qid=target.qid,
                target_type=target.target_type,
                username=attribution.username,
                data=deepcopy(data),
                source=source,
            )

    @override
    def _user_id(self, username: str) -> str | None:
        return self._user_ids.get(username)

    @override
    def _normalize(self, value: Any) -> Any:
        return deepcopy(encode_bson(value))
