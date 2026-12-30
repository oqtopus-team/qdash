"""The write algorithm shared by every calibration state store.

QDash runs on standalone MongoDB without multi-document transactions, so a write is one
conditional single-document update: it pins each parameter it touches (and each expected
one) to the value and revision it read, sets only those ``data.<name>`` fields and the editor
metadata, and returns the document as it was just before the update. A concurrent writer of
another parameter is never overwritten; a concurrent writer of a touched parameter makes the
update miss, and the write is computed again from the new state.

Revisions order what values alone cannot. Every change of ``data`` increments the target's
``data_revision``, and a write increments ``data_revisions.<name>`` of each parameter it sets
or removes. The daily history snapshot carries its source, the target document and its
``data_revision``; an older snapshot never replaces a newer one, nor does one from a document
deleted and recreated since.

A write whose failed history snapshot is rolled back is *unsettled* until its snapshot is
recorded or rolled back. While a parameter has unsettled writes, ``data_unsettled.<name>``
holds the parameter's last settled state (the *base*) and each pending write's revision and
stored value, in revision order; the entry is written in the same update as the value and
removed once nothing is pending. The stored value is always the latest of the base and the
pending writes, and every transition keeps it so:

- A settled write becomes the base unless the base is newer, and every pending write older
  than it is dropped: a later settled value supersedes them, whatever their outcome.
- A rolled-back write leaves the pending writes. When it is the stored value, the parameter is
  restored to the latest remaining pending write, or to the base when none remains. Otherwise
  it touches no value, so a value another writer stored afterwards, even an identical one, is
  never undone. Overlapping writes therefore end at the latest settled value, or at the value
  before them all, in whichever order they settle or fail.
- A rollback of a write no longer pending (dropped by a later settled write) changes nothing.
- A write that is not rolled back (no history, or rollback disabled) settles at once and is the
  latest value, so it removes the entry in the same update.

After a rollback the history snapshot is taken again from the rolled-back state. A store
supplies the storage primitives below; this module owns validation, merging, compare-and-set,
history, and the compensating rollback.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from qdash.dbmodel.odm import encode_bson
from qdash.repository.calibration_state.types import (
    CalibrationRollbackResult,
    CalibrationSettleResult,
    CalibrationTarget,
    CalibrationWriteOptions,
    CalibrationWriteResult,
    PendingWrite,
    StoredParameter,
    parameter_matches,
)
from qdash.repository.calibration_state.validation import (
    check_parameter_name,
    check_parameters,
    check_target,
)
from qdash.repository.daily_history import SnapshotSource

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)

# A write recomputed this many times in a row lost every race on its parameters.
_MAX_ATTEMPTS = 16


@dataclass(frozen=True)
class Attribution:
    """The editor a write records on the target."""

    username: str
    user_id: str | None


@dataclass(frozen=True)
class TargetState:
    """A target's ``data``, revisions, rollback bookkeeping, and last editor.

    ``unsettled`` holds the raw ``data_unsettled`` records exactly as stored, so an update
    can pin them.
    """

    data: dict[str, Any]
    revision: int = 0
    revisions: dict[str, int] = field(default_factory=dict)
    unsettled: dict[str, Any] = field(default_factory=dict)
    username: str | None = None
    user_id: str | None = None


@dataclass(frozen=True)
class StoredTarget:
    """A target as found: its storage key, owning project, identity, and current state.

    ``document_id`` and ``created_at`` identify the stored document, so the history of a
    target deleted and recreated the same day is ordered by document.
    """

    key: Hashable
    project_id: str | None
    document_id: str
    created_at: datetime
    state: TargetState

    def snapshot_source(self, revision: int) -> SnapshotSource:
        """The source of a history snapshot of this document at ``revision``."""
        return SnapshotSource(
            document_id=self.document_id, created_at=self.created_at, revision=revision
        )


@dataclass(frozen=True)
class Revisioned:
    """A parameter's stored form at one ``data_revisions`` entry (0 for none).

    ``write_id`` names the write that stored it, unique per write: revisions alone repeat
    once a rollback restores an earlier one, so pending writes are matched by it.
    """

    revision: int
    parameter: StoredParameter
    write_id: str = ""


@dataclass(frozen=True)
class Unsettled:
    """A parameter's last settled state and its unsettled writes, in revision order."""

    base: Revisioned
    pending: tuple[Revisioned, ...]

    def without(self, write_id: str) -> tuple[Revisioned, ...]:
        """The pending writes other than ``write_id``."""
        return tuple(item for item in self.pending if item.write_id != write_id)

    def is_pending(self, write_id: str) -> bool:
        """Whether the write ``write_id`` is still pending."""
        return bool(write_id) and any(item.write_id == write_id for item in self.pending)

    def as_record(self) -> dict[str, Any]:
        """The stored ``data_unsettled.<name>`` record."""
        return {
            "base_present": self.base.parameter.present,
            "base_value": _stored_value(self.base.parameter),
            "base_revision": self.base.revision,
            "base_write_id": self.base.write_id,
            "pending": [
                {
                    "revision": item.revision,
                    "present": item.parameter.present,
                    "value": _stored_value(item.parameter),
                    "write_id": item.write_id,
                }
                for item in self.pending
            ],
        }

    @classmethod
    def from_record(cls, record: Any) -> Unsettled | None:
        """A stored record read back, or None when there is none (or it is malformed)."""
        if not isinstance(record, Mapping):
            return None
        base = _revisioned(
            record.get("base_revision"),
            record.get("base_present"),
            record.get("base_value"),
            record.get("base_write_id"),
        )
        items = record.get("pending")
        if base is None or not isinstance(items, list):
            return None
        pending = [
            _revisioned(
                item.get("revision"), item.get("present"), item.get("value"), item.get("write_id")
            )
            if isinstance(item, Mapping)
            else None
            for item in items
        ]
        if any(item is None for item in pending):
            return None
        return cls(base=base, pending=tuple(item for item in pending if item is not None))


@dataclass(frozen=True)
class _Written:
    """A parameter one write changed: how it left it, and how it found it."""

    parameter: StoredParameter
    revision: int
    previous: StoredParameter
    previous_revision: int
    write_id: str = ""


@dataclass(frozen=True)
class _Resolution:
    """How a rollback or settle changes one parameter.

    ``restore`` (with ``restore_revision``) is the stored state to put back, or None to
    leave the value alone. ``unsettled`` is the new bookkeeping record, None to remove it;
    with ``keep_unsettled`` the record is left as it is.
    """

    restore: StoredParameter | None
    restore_revision: int
    unsettled: dict[str, Any] | None
    keep_unsettled: bool = False


class _Unresolved(Enum):
    """Why ``_resolve`` applied nothing although the write may still need it."""

    EXHAUSTED = auto()
    """Every attempt lost a race, so the write's value and bookkeeping were left as they were."""


_Decision = Callable[["Unsettled | None", int, _Written], "_Resolution | None"]


def merge_calib_data(existing: dict[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """Merge calibration data recursively into ``existing`` and return it."""
    for key, value in new.items():
        current = existing.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            existing[key] = merge_calib_data(current, value)
        else:
            existing[key] = value
    return existing


def missing_target_message(target: CalibrationTarget) -> str:
    """The error of a write to a target that does not exist."""
    kind = "Qubit" if target.target_type == "qubit" else "Coupling"
    return f"{kind} {target.qid} not found in chip {target.chip_id}"


class AtomicCalibrationStateStore(ABC):
    """A ``CalibrationStateStore`` built on conditional single-target updates."""

    @abstractmethod
    def _find(self, target: CalibrationTarget, username: str) -> StoredTarget | None:
        """The target as stored, or None; a legacy target is selected by ``username``."""

    @abstractmethod
    def _load(self, key: Hashable) -> TargetState | None:
        """The current state of the target stored under ``key``, or None when it is gone."""

    @abstractmethod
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
        """Atomically update the target while every condition holds.

        ``conditions`` pin parameters to their stored form, ``revisions`` pin parameters to
        their ``data_revisions`` entry (0 for none), and ``unsettled_conditions`` pin
        ``data_unsettled`` records. The update sets ``data.<name>`` for ``set_values`` and
        removes ``data.<name>`` for ``unset_names``; when it changes ``data`` it increments
        ``data_revision``. Each set or removed name's ``data_revisions.<name>`` is
        incremented, or, for a name in ``restored_revisions``, set to that value (removed
        for 0). ``unsettled`` sets each named ``data_unsettled`` record, or removes it for
        None. ``attribution``, when given, is recorded with the update time. Returns the
        target's state immediately before the update, or None when the target is gone or a
        condition no longer held and nothing was written.
        """

    @abstractmethod
    def _insert(
        self,
        target: CalibrationTarget,
        data: dict[str, Any],
        attribution: Attribution,
        unsettled: dict[str, dict[str, Any]],
    ) -> StoredTarget | None:
        """Create the target with ``data`` at revision 1; None when it already exists."""

    @abstractmethod
    def _record_history(
        self,
        target: CalibrationTarget,
        project_id: str | None,
        data: dict[str, Any],
        attribution: Attribution,
        source: SnapshotSource,
    ) -> None:
        """Store today's history snapshot of the target unless a newer one is stored.

        ``source`` is the document and the ``data_revision`` it had with ``data``.
        """

    @abstractmethod
    def _user_id(self, username: str) -> str | None:
        """The user ID recorded with ``username``."""

    @abstractmethod
    def _normalize(self, value: Any) -> Any:
        """``value`` exactly as the store hands it back after storing it."""

    @abstractmethod
    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The stored parameters (only ``names`` when given), or None when the target is absent."""

    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        """Atomically write ``parameters``; see ``CalibrationStateStore.apply_parameters``."""
        check_target(target)
        check_parameters(parameters)
        values = {name: self._normalize(encode_bson(value)) for name, value in parameters.items()}
        merged_names = {name for name, value in parameters.items() if isinstance(value, Mapping)}
        expected = self._checked_expected(options)
        if options.defer_settlement and not _rolls_back(options):
            raise ValueError(
                "a deferred write needs record_history and rollback_on_history_failure"
            )
        attribution = Attribution(options.username, self._user_id(options.username))

        for _ in range(_MAX_ATTEMPTS):
            stored = self._find(target, options.username)
            if stored is None:
                if not options.create_if_missing:
                    raise ValueError(missing_target_message(target))
                if any(parameter.present for parameter in expected.values()):
                    return CalibrationWriteResult(applied=False, created=False)
                result = self._create(target, values, attribution, options)
                if result is not None:
                    return result
                continue
            data = stored.state.data
            if not self._expected_match(data, expected):
                return CalibrationWriteResult(
                    applied=False, created=False, previous_values=_present(data, values)
                )
            written = {
                name: StoredParameter(
                    True,
                    merge_calib_data(deepcopy(data[name]), deepcopy(value))
                    if name in merged_names and isinstance(data.get(name), dict)
                    else deepcopy(value),
                )
                for name, value in values.items()
            }
            write_id = uuid4().hex
            before = self._write(stored, expected, written, attribution, options, write_id)
            if before is None:
                continue
            logger.debug(
                "Calibration %s %s/%s updated by %s (%s): %s",
                target.target_type,
                target.chip_id,
                target.qid,
                options.username,
                options.source,
                sorted(written),
            )
            after = {**before.data, **{name: p.value for name, p in written.items()}}
            changes = self._settle_or_roll_back(
                target, stored, before, after, written, options, attribution, write_id
            )
            return CalibrationWriteResult(
                applied=True,
                created=False,
                previous_values=_present(before.data, written),
                updated_values={name: deepcopy(p.value) for name, p in written.items()},
                pending=_pending(target, stored, changes, options),
            )
        raise RuntimeError(_contended_message(target))

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        """Atomically remove ``name``; see ``CalibrationStateStore.delete_parameter``."""
        check_target(target)
        check_parameter_name(name)
        if options.defer_settlement:
            raise ValueError("delete_parameter does not support defer_settlement")
        expected = self._checked_expected(options)
        attribution = Attribution(options.username, self._user_id(options.username))

        for _ in range(_MAX_ATTEMPTS):
            stored = self._find(target, options.username)
            if stored is None:
                raise ValueError(missing_target_message(target))
            data = stored.state.data
            if name not in data:
                raise ValueError(
                    f"Parameter {name} not found for {target.target_type} {target.qid}"
                )
            if not self._expected_match(data, expected):
                return CalibrationWriteResult(
                    applied=False, created=False, previous_values=_present(data, (name,))
                )
            written = {name: StoredParameter(False)}
            write_id = uuid4().hex
            before = self._write(stored, expected, written, attribution, options, write_id)
            if before is None:
                continue
            after = {key: value for key, value in before.data.items() if key != name}
            self._settle_or_roll_back(
                target, stored, before, after, written, options, attribution, write_id
            )
            return CalibrationWriteResult(
                applied=True, created=False, previous_values=_present(before.data, (name,))
            )
        raise RuntimeError(_contended_message(target))

    def read_settled_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The confirmed parameters (only ``names`` when given), or None when the target is
        absent; see ``DeferrableCalibrationStateStore.read_settled_parameters``."""
        check_target(target)
        if target.project_id is None:
            raise ValueError("Only a calibration target in a project can be read")
        wanted = None if names is None else {check_parameter_name(name) for name in names}
        stored = self._find(target, "")
        if stored is None:
            return None
        state = stored.state
        settled: dict[str, Any] = {}
        for name in {*state.data, *state.unsettled}:
            if wanted is not None and name not in wanted:
                continue
            entry = Unsettled.from_record(state.unsettled.get(name))
            parameter = (
                entry.base.parameter if entry is not None else StoredParameter.of(state.data, name)
            )
            if parameter.present:
                settled[name] = deepcopy(parameter.value)
        return settled

    def settle_write(self, pending: PendingWrite) -> CalibrationSettleResult:
        """Confirm a deferred write; see ``DeferrableCalibrationStateStore.settle_write``."""
        token = _token(pending)
        target = pending.target
        settled: list[str] = []
        superseded: list[str] = []
        failed: list[str] = []
        for name in sorted(token.changes):
            change = token.changes[name]
            try:
                resolution = self._resolve(token.stored.key, name, change, _settled)
                if resolution is _Unresolved.EXHAUSTED:
                    failed.append(name)
                elif resolution is not None or self._holds_settled(token, name, change):
                    settled.append(name)
                else:
                    superseded.append(name)
            except Exception:
                logger.exception(
                    "Calibration %s %s/%s: settling %s failed",
                    target.target_type,
                    target.chip_id,
                    target.qid,
                    name,
                )
                failed.append(name)
        return CalibrationSettleResult(tuple(settled), tuple(superseded), tuple(failed))

    def _holds_settled(self, token: _PendingToken, name: str, change: _Written) -> bool:
        """Whether a write no longer pending is still what the store holds as confirmed:
        the base of later pending writes, or, with none, the stored value at its revision."""
        state = self._load(token.stored.key)
        if state is None:
            return False
        entry = Unsettled.from_record(state.unsettled.get(name))
        if entry is not None and entry.base.write_id:
            return bool(change.write_id) and entry.base.write_id == change.write_id
        if entry is not None:
            # A base taken from a write settled before this entry existed has no write ID:
            # it is this write when it holds this write's revision and value.
            base = entry.base
            return base.revision == change.revision and parameter_matches(
                base.parameter, change.parameter
            )
        return state.revisions.get(name, 0) == change.revision and parameter_matches(
            StoredParameter.of(state.data, name), change.parameter
        )

    def roll_back_write(self, pending: PendingWrite) -> CalibrationRollbackResult:
        """Undo a deferred write; see ``DeferrableCalibrationStateStore.roll_back_write``."""
        token = _token(pending)
        target = pending.target
        restored: list[str] = []
        superseded: list[str] = []
        failed: list[str] = []
        for name in sorted(token.changes):
            try:
                resolution = self._roll_back_one(token, name)
            except Exception:
                logger.exception(
                    "Calibration %s %s/%s: rollback of %s failed",
                    target.target_type,
                    target.chip_id,
                    target.qid,
                    name,
                )
                failed.append(name)
                continue
            if resolution is _Unresolved.EXHAUSTED:
                failed.append(name)
            elif resolution is None or resolution.restore is None:
                superseded.append(name)
            else:
                restored.append(name)
        if restored:
            self._reconcile_history(target, token.stored)
        return CalibrationRollbackResult(tuple(restored), tuple(superseded), tuple(failed))

    def _roll_back_one(self, token: _PendingToken, name: str) -> _Resolution | _Unresolved | None:
        return self._resolve(token.stored.key, name, token.changes[name], _rolled_back)

    def _write(
        self,
        stored: StoredTarget,
        expected: Mapping[str, StoredParameter],
        written: Mapping[str, StoredParameter],
        attribution: Attribution,
        options: CalibrationWriteOptions,
        write_id: str,
    ) -> TargetState | None:
        """Store ``written`` while the target is as read; its state before, or None on a miss.

        A write that is rolled back on a failed snapshot joins each parameter's pending
        writes; one that is not becomes the base of any pending entry right away.
        """
        state = stored.state
        tracked = _rolls_back(options)
        bookkeeping: dict[str, dict[str, Any] | None] = {}
        for name, parameter in written.items():
            previous = state.revisions.get(name, 0)
            this = Revisioned(previous + 1, parameter, write_id)
            if not tracked:
                # Settled at once and the latest value: every pending write is superseded.
                bookkeeping[name] = None
                continue
            entry = Unsettled.from_record(state.unsettled.get(name))
            bookkeeping[name] = (
                Unsettled(entry.base, (*entry.pending, this))
                if entry is not None
                else Unsettled(Revisioned(previous, StoredParameter.of(state.data, name)), (this,))
            ).as_record()
        return self._update(
            stored.key,
            conditions={
                name: StoredParameter.of(state.data, name) for name in {*written, *expected}
            },
            revisions={name: state.revisions.get(name, 0) for name in written},
            set_values={name: p.value for name, p in written.items() if p.present},
            unset_names=[name for name, p in written.items() if not p.present],
            attribution=attribution,
            unsettled_conditions={
                name: StoredParameter.of(state.unsettled, name) for name in written
            },
            unsettled=bookkeeping,
        )

    def _checked_expected(self, options: CalibrationWriteOptions) -> dict[str, StoredParameter]:
        expected: dict[str, StoredParameter] = dict(options.expected_parameters or {})
        for name in expected:
            check_parameter_name(name)
        return expected

    @staticmethod
    def _expected_match(data: Mapping[str, Any], expected: Mapping[str, StoredParameter]) -> bool:
        return all(
            parameter_matches(StoredParameter.of(data, name), parameter)
            for name, parameter in expected.items()
        )

    def _create(
        self,
        target: CalibrationTarget,
        values: dict[str, Any],
        attribution: Attribution,
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult | None:
        """Create the missing target; None when a concurrent writer created it first."""
        if target.project_id is None:
            raise ValueError("Only a calibration target in a project can be created")
        write_id = uuid4().hex
        bookkeeping = (
            {
                name: Unsettled(
                    Revisioned(0, StoredParameter(False)),
                    (Revisioned(1, StoredParameter(True, value), write_id),),
                ).as_record()
                for name, value in values.items()
            }
            if _rolls_back(options)
            else {}
        )
        created = self._insert(target, deepcopy(values), attribution, bookkeeping)
        if created is None:
            return None
        changes = self._settle_or_roll_back(
            target,
            created,
            TargetState(data={}),
            deepcopy(values),
            {name: StoredParameter(True, value) for name, value in values.items()},
            options,
            attribution,
            write_id,
        )
        return CalibrationWriteResult(
            applied=True,
            created=True,
            updated_values=deepcopy(values),
            pending=_pending(target, created, changes, options),
        )

    def _settle_or_roll_back(
        self,
        target: CalibrationTarget,
        stored: StoredTarget,
        before: TargetState,
        after: dict[str, Any],
        written: Mapping[str, StoredParameter],
        options: CalibrationWriteOptions,
        attribution: Attribution,
        write_id: str,
    ) -> dict[str, _Written]:
        """Record the history snapshot, then settle the write (unless its settlement is
        deferred), or roll it back and re-raise, an interrupt included. Returns the changes,
        which a deferred write settles or rolls back later."""
        if not options.record_history:
            return {}
        changes = {
            name: _Written(
                parameter,
                before.revisions.get(name, 0) + 1,
                StoredParameter.of(before.data, name),
                before.revisions.get(name, 0),
                write_id,
            )
            for name, parameter in written.items()
        }
        try:
            self._record_history(
                target,
                stored.project_id,
                after,
                attribution,
                stored.snapshot_source(before.revision + 1),
            )
        except BaseException:
            # Interrupted or failed after the update: the write must not outlive its missing
            # snapshot, so it is reverted before the error propagates.
            if options.rollback_on_history_failure:
                self._roll_back(target, stored, changes)
            raise
        if options.rollback_on_history_failure and not options.defer_settlement:
            self._settle(target, stored, changes)
        return changes

    def _settle(
        self, target: CalibrationTarget, stored: StoredTarget, changes: Mapping[str, _Written]
    ) -> None:
        """Mark this write's parameters settled now that its snapshot is recorded.

        The write already succeeded, so a failure here is logged, never raised; a stale
        entry only makes a later rollback revert to a pre-image instead of the base.
        """
        for name, change in changes.items():
            try:
                resolution = self._resolve(stored.key, name, change, _settled)
            except Exception:
                logger.warning(
                    "Calibration %s %s/%s: could not settle %s after its history snapshot",
                    target.target_type,
                    target.chip_id,
                    target.qid,
                    name,
                    exc_info=True,
                )
            else:
                if resolution is _Unresolved.EXHAUSTED:
                    logger.warning(
                        "Calibration %s %s/%s: could not settle %s after its history snapshot: "
                        "all %d attempts lost a race; its unsettled entry was left in place",
                        target.target_type,
                        target.chip_id,
                        target.qid,
                        name,
                        _MAX_ATTEMPTS,
                    )

    def _roll_back(
        self, target: CalibrationTarget, stored: StoredTarget, changes: Mapping[str, _Written]
    ) -> None:
        """Revert this write's parameters, then snapshot the reverted state (best effort)."""
        kept: list[str] = []
        unfinished: list[str] = []
        restored = False
        for name, change in changes.items():
            resolution = self._resolve(stored.key, name, change, _rolled_back)
            if resolution is _Unresolved.EXHAUSTED:
                unfinished.append(name)
            elif resolution is None or resolution.restore is None:
                kept.append(name)
            else:
                restored = True
        if kept:
            logger.warning(
                "Calibration %s %s/%s: kept %s after a failed history snapshot because "
                "another writer changed them since",
                target.target_type,
                target.chip_id,
                target.qid,
                sorted(kept),
            )
        if unfinished:
            logger.warning(
                "Calibration %s %s/%s: rollback of %s after a failed history snapshot is "
                "unfinished: all %d attempts lost a race; the written values may still be "
                "stored and their unsettled entries were left in place",
                target.target_type,
                target.chip_id,
                target.qid,
                sorted(unfinished),
                _MAX_ATTEMPTS,
            )
        if restored:
            self._reconcile_history(target, stored)

    def _resolve(
        self,
        key: Hashable,
        name: str,
        change: _Written,
        decide: _Decision,
    ) -> _Resolution | _Unresolved | None:
        """Apply ``decide`` to one parameter with a compare-and-set, retried on a miss.

        Returns the resolution applied, None when the target is gone or the write is not
        pending and needs nothing, or ``_Unresolved.EXHAUSTED`` when every attempt lost a race.
        """
        for _ in range(_MAX_ATTEMPTS):
            state = self._load(key)
            if state is None:
                return None
            raw = StoredParameter.of(state.unsettled, name)
            current = state.revisions.get(name, 0)
            resolution = decide(Unsettled.from_record(raw.value), current, change)
            if resolution is None:
                return None
            restore = resolution.restore
            keep = resolution.keep_unsettled or not raw.present
            if restore is None and keep:
                return resolution
            applied = self._update(
                key,
                conditions={name: change.parameter} if restore is not None else {},
                revisions={name: current},
                set_values={name: restore.value} if restore is not None and restore.present else {},
                unset_names=[name] if restore is not None and not restore.present else [],
                attribution=None,
                restored_revisions={name: resolution.restore_revision},
                unsettled_conditions={name: raw},
                unsettled={} if keep else {name: resolution.unsettled},
            )
            if applied is not None:
                return resolution
        return _Unresolved.EXHAUSTED

    def _reconcile_history(self, target: CalibrationTarget, stored: StoredTarget) -> None:
        """Snapshot the rolled-back state, keeping the target's recorded editor."""
        try:
            state = self._load(stored.key)
            if state is not None and state.username is not None:
                self._record_history(
                    target,
                    stored.project_id,
                    state.data,
                    Attribution(state.username, state.user_id),
                    stored.snapshot_source(state.revision),
                )
        except Exception:
            logger.warning(
                "Calibration %s %s/%s: the history snapshot of the rolled-back state could not "
                "be recorded",
                target.target_type,
                target.chip_id,
                target.qid,
                exc_info=True,
            )


def _settled(entry: Unsettled | None, current: int, change: _Written) -> _Resolution | None:
    """Settle ``change``: it becomes the base, superseding every older pending write."""
    del current
    if entry is None or not entry.is_pending(change.write_id):
        return None
    base = (
        Revisioned(change.revision, change.parameter, change.write_id)
        if change.revision > entry.base.revision
        else entry.base
    )
    position = next(i for i, item in enumerate(entry.pending) if item.write_id == change.write_id)
    later = entry.pending[position + 1 :]
    return _Resolution(None, 0, Unsettled(base, later).as_record() if later else None)


def _rolled_back(entry: Unsettled | None, current: int, change: _Written) -> _Resolution | None:
    """Roll back ``change`` to the latest write still standing, never undoing a later one.

    A write no longer pending (settled, rolled back, or superseded by a later settled write)
    has nothing left to undo: its value, if still stored, is confirmed.
    """
    if entry is None or not entry.is_pending(change.write_id):
        return None
    remaining = entry.without(change.write_id)
    left = Unsettled(entry.base, remaining).as_record() if remaining else None
    if current != change.revision:
        return _Resolution(None, 0, left)
    standing = remaining[-1] if remaining else entry.base
    return _Resolution(standing.parameter, standing.revision, left)


@dataclass(frozen=True)
class _PendingToken:
    """What a deferred write needs to be settled or rolled back later."""

    stored: StoredTarget
    changes: Mapping[str, _Written]


def _pending(
    target: CalibrationTarget,
    stored: StoredTarget,
    changes: Mapping[str, _Written],
    options: CalibrationWriteOptions,
) -> PendingWrite | None:
    if not options.defer_settlement or not changes:
        return None
    return PendingWrite(target, tuple(sorted(changes)), _PendingToken(stored, dict(changes)))


def _token(pending: PendingWrite) -> _PendingToken:
    if not isinstance(pending.token, _PendingToken):
        raise TypeError(f"{pending!r} was not written by this store")
    return pending.token


def _rolls_back(options: CalibrationWriteOptions) -> bool:
    """Whether a write stays unsettled until its history snapshot is recorded."""
    return options.record_history and options.rollback_on_history_failure


def _stored_value(parameter: StoredParameter) -> Any:
    return deepcopy(parameter.value) if parameter.present else None


def _revisioned(revision: Any, present: Any, value: Any, write_id: Any = "") -> Revisioned | None:
    """A ``Revisioned`` read back from a record, or None when its fields are malformed.

    A pending write recorded before write IDs existed has none, so no token matches it.
    """
    if not isinstance(revision, int) or isinstance(revision, bool) or not isinstance(present, bool):
        return None
    return Revisioned(
        revision,
        StoredParameter(present, value if present else None),
        write_id if isinstance(write_id, str) else "",
    )


def _present(data: Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    return {name: deepcopy(data[name]) for name in names if name in data}


def _contended_message(target: CalibrationTarget) -> str:
    return (
        f"Calibration {target.target_type} {target.qid} of chip {target.chip_id} kept "
        "changing concurrently; nothing was written"
    )
