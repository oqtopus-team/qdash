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
class TargetRevision:
    """One state of a target's parameters: the stored document and its ``data_revision``.

    ``number`` grows with every change of the parameters, including a rollback, and is never
    reused by the same document. ``document_id`` tells apart a target deleted and recreated,
    whose numbers start over.
    """

    document_id: str
    number: int


@dataclass(frozen=True)
class CalibrationState:
    """A target's parameters and their revision, read atomically together.

    Attributes
    ----------
    parameters
        Every parameter as stored, unsettled ones included.
    revision
        Changes whenever a parameter does, a rollback included.
    unsettled
        The parameters whose latest write has not recorded its history snapshot yet. It is
        rolled back when that fails, so such a value must not be published. A writer that died
        in between leaves its parameter unsettled until the next write of it settles.

    """

    parameters: dict[str, Any]
    revision: TargetRevision
    unsettled: frozenset[str] = frozenset()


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
    revision
        The target's revision as of this write. When nothing was applied, the revision as
        found, or None when the target does not exist.

    """

    applied: bool
    created: bool
    previous_values: dict[str, Any] = field(default_factory=dict)
    updated_values: dict[str, Any] = field(default_factory=dict)
    revision: TargetRevision | None = None


class CalibrationStateStore(Protocol):
    """Reads and atomically writes the current calibration parameters of a target."""

    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The stored parameters (only ``names`` when given), or None when the target is absent."""
        ...

    def read_state(self, target: CalibrationTarget) -> CalibrationState | None:
        """The stored parameters with their revision, or None when the target is absent."""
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
