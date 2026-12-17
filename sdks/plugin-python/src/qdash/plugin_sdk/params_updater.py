"""Backend-neutral contract for writing calibration results to backend params files.

A backend that keeps parameters in files returns a ``ParamsUpdater`` from
``ConfigPersistenceCapability.create_params_updater``; the workflow and the API use only this contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = [
    "ParamsApplyRecord",
    "ParamsFieldUndo",
    "ParamsFileUndo",
    "ParamsRollbackResult",
    "ParamsUpdater",
]


@dataclass
class ParamsFieldUndo:
    """One key an apply wrote, read under the same lock as the write."""

    had_value: bool
    previous: Any
    written: Any


@dataclass
class ParamsFileUndo:
    """What an apply changed in one params file."""

    existed: bool
    previous_data: dict[Any, Any]
    added_unit: str | None = None
    fields: dict[str | int, ParamsFieldUndo] = field(default_factory=dict)


@dataclass
class ParamsApplyRecord:
    """Undo information for the keys one apply wrote, per params file.

    ``ParamsUpdater.apply`` fills the record as each write lands, so a caller
    still holds what was written when the apply fails part way.
    """

    files: dict[str, ParamsFileUndo] = field(default_factory=dict)


@dataclass(frozen=True)
class ParamsRollbackResult:
    """Outcome of a field-aware rollback.

    ``conflicts`` lists the keys and units left in place because another
    writer changed them after the apply wrote them.
    """

    restored: tuple[str, ...] = ()
    removed_files: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()


class ParamsUpdater(Protocol):
    """Protocol for backend-specific parameter updaters."""

    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        """Return the params files the given parameters map to, changed or not."""
        ...

    def snapshot(self, qid: str, output_parameters: dict[str, Any]) -> dict[str, bytes | None]: ...

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]: ...

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]: ...

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult: ...

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]: ...

    def restore(self, snapshot: dict[str, bytes | None]) -> None: ...
