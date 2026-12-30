"""Contracts of the authoritative calibration state store.

The current calibration parameters of a qubit or coupling live in its ``data`` mapping, one
entry per parameter name. Every writer that changes them (workflow results, manual edits,
seed imports, agent commits) goes through a ``CalibrationStateStore`` with these types.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

CalibrationTargetType = Literal["qubit", "coupling"]
CalibrationWriteSource = Literal["workflow", "manual", "seed_import", "agent_commit"]


@dataclass(frozen=True)
class CalibrationTarget:
    """One qubit or coupling of a chip whose calibration parameters are read or written.

    ``project_id`` None selects the target by the writer's username, as legacy unscoped
    workflow executions do; such a target can be written but neither read nor created.
    """

    project_id: str | None
    chip_id: str
    qid: str
    target_type: CalibrationTargetType


@dataclass(frozen=True)
class StoredParameter:
    """One parameter of a target as stored; ``present`` is false when it is absent."""

    present: bool
    value: Any = None

    def as_record(self) -> dict[str, Any]:
        """The parameter as a storable baseline record."""
        return {"present": self.present, "value": deepcopy(self.value)}

    @classmethod
    def from_record(cls, record: Any) -> StoredParameter | None:
        """A baseline record read back, or None when it is not one."""
        if not isinstance(record, dict) or not isinstance(record.get("present"), bool):
            return None
        return cls(present=record["present"], value=record.get("value"))

    @classmethod
    def of(cls, data: Mapping[str, Any], name: str) -> StoredParameter:
        """The parameter ``name`` of a target's stored ``data``."""
        if name not in data:
            return cls(present=False)
        return cls(present=True, value=data[name])


def stored_values_equal(left: Any, right: Any) -> bool:
    """Whether two stored values are equal as MongoDB compares them.

    Unlike Python equality, a bool never equals a number (``True`` is not ``1``), at any
    depth of a mapping or a list.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and bool(left == right)
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(
            stored_values_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list | tuple) and isinstance(right, list | tuple):
        return len(left) == len(right) and all(
            stored_values_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, Mapping | list | tuple) or isinstance(right, Mapping | list | tuple):
        return False
    return bool(left == right)


def parameter_matches(stored: StoredParameter | None, expected: StoredParameter) -> bool:
    """Whether a stored parameter is exactly the expected one."""
    return (
        stored is not None
        and stored.present == expected.present
        and (not expected.present or stored_values_equal(stored.value, expected.value))
    )


@dataclass(frozen=True)
class CalibrationWriteOptions:
    """How one write is attributed, recorded, and guarded.

    Attributes
    ----------
    username
        The writer; the target records it (and its user ID) as its last editor. A legacy
        target without a project is also selected by it.
    source
        Which kind of writer this is, for logs.
    record_history
        Whether the write refreshes the target's daily history snapshot.
    create_if_missing
        Whether a missing target is created with the written parameters instead of
        refused. Only a target in a project can be created.
    rollback_on_history_failure
        Whether a failed history snapshot reverts the parameters this write changed, each
        one only while it still holds what this write stored.
    defer_settlement
        Whether the write stays pending after its history snapshot, so the caller can
        settle or roll it back once its own record of the write succeeds or fails (see
        ``DeferrableCalibrationStateStore``). Needs ``record_history`` and
        ``rollback_on_history_failure``.
    expected_parameters
        Compare-and-set guard: the write applies only while each named parameter is still
        stored exactly as given (or still absent), and otherwise writes nothing.

    """

    username: str
    source: CalibrationWriteSource
    record_history: bool = True
    create_if_missing: bool = False
    rollback_on_history_failure: bool = True
    expected_parameters: Mapping[str, StoredParameter] | None = None
    defer_settlement: bool = False


@dataclass(frozen=True)
class CalibrationWriteResult:
    """What one write did.

    Attributes
    ----------
    applied
        False only when ``expected_parameters`` no longer matched, and nothing was written.
    created
        Whether the write created the target.
    previous_values
        The touched parameters as stored immediately before this write, read atomically
        with it; a parameter that was absent is omitted. When nothing was applied, the
        touched parameters as found.
    updated_values
        The touched parameters as this write stored them (after merging); empty for a
        deletion or when nothing was applied.
    pending
        The write to settle or roll back, when it was applied with ``defer_settlement``.

    """

    applied: bool
    created: bool
    previous_values: dict[str, Any] = field(default_factory=dict)
    updated_values: dict[str, Any] = field(default_factory=dict)
    pending: PendingWrite | None = None


@dataclass(frozen=True)
class PendingWrite:
    """A write applied with ``defer_settlement``: stored, and still undone exactly by
    ``roll_back_write`` until ``settle_write`` confirms it. ``token`` is the store's own."""

    target: CalibrationTarget
    names: tuple[str, ...]
    token: object = field(compare=False, repr=False)


@dataclass(frozen=True)
class CalibrationSettleResult:
    """What settling one pending write did, per parameter.

    Attributes
    ----------
    settled
        Parameters now confirmed with this write's value: settled now, or earlier and
        still what the store holds.
    superseded
        Parameters this write no longer holds: another write was confirmed over it, or it
        was rolled back. Its value is not the confirmed one, and there is nothing to retry.
    failed
        Parameters whose settlement raised or lost every race: still pending, so a settled
        read does not show them yet, and settling again may finish them.

    """

    settled: tuple[str, ...] = ()
    superseded: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


@dataclass(frozen=True)
class CalibrationRollbackResult:
    """What rolling back one pending write did, per parameter.

    Attributes
    ----------
    restored
        Parameters put back to the latest write still standing before this one: the last
        settled value, or a still pending earlier write; never a write rolled back already.
    superseded
        Parameters left alone because a later write holds them: a settled write that
        replaced this one, or a later pending write.
    failed
        Parameters whose rollback raised or lost every race; their state is unknown.

    """

    restored: tuple[str, ...] = ()
    superseded: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


class CalibrationStateStore(Protocol):
    """Reads and atomically writes the current calibration parameters of a target."""

    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The stored parameters (only ``names`` when given), or None when the target is absent."""
        ...

    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        """Write ``parameters`` into the target, merging each mapping into its stored one.

        Raises ``ValueError`` for an invalid name or value, and for a missing target unless
        ``options.create_if_missing``.
        """
        ...

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        """Remove one current parameter; history snapshots keep it.

        Raises ``ValueError`` when the target or the parameter does not exist.
        """
        ...


class DeferrableCalibrationStateStore(CalibrationStateStore, Protocol):
    """A calibration state store whose writes can stay pending until their caller's own
    record of them succeeds (``CalibrationWriteOptions.defer_settlement``)."""

    def read_settled_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The confirmed parameters (only ``names`` when given), or None when the target is
        absent: a parameter with a pending write reads as the last settled state before it
        (absent when there was none), so nobody consumes a value that may still be undone."""
        ...

    def settle_write(self, pending: PendingWrite) -> CalibrationSettleResult:
        """Confirm a pending write, parameter by parameter; a later rollback of an
        overlapping write then restores it. One parameter's failure never stops the others.
        Settling a write no longer pending changes nothing, and reports it settled only
        while the store still holds it as confirmed, else superseded."""
        ...

    def roll_back_write(self, pending: PendingWrite) -> CalibrationRollbackResult:
        """Undo a pending write exactly, parameter by parameter.

        Each parameter goes back to the latest write still standing before this one, as
        it was stored, fields and ``None`` included; overlapping pending writes therefore
        end at the last settled value, whatever order they fail in. A parameter a later
        write holds is left alone. One parameter's failure never stops the others.
        """
        ...
