"""Backend-neutral contract for writing calibration results to backend params files.

A backend that keeps parameters in files returns a ``ParamsUpdater`` from
``ParameterExportCapability.create_params_updater``; the workflow and the API use only this
contract. An updater that also implements ``VerifiedParamsUpdater`` can apply agent candidates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "ParamsApplyRecord",
    "ParamsFieldUndo",
    "ParamsFileUndo",
    "ParamsRollbackResult",
    "ParamsUpdater",
    "VerifiedParamsUpdater",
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

    ``VerifiedParamsUpdater.apply`` fills the record as each write lands, so a caller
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


@runtime_checkable
class ParamsUpdater(Protocol):
    """Writes accepted calibration outputs to a backend's parameter files.

    This is all a backend needs to export parameters. One that can also verify and undo a
    write implements :class:`VerifiedParamsUpdater`.
    """

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Write the parameters of ``qid`` and return the names of the files written.

        Before a GitHub push limited to configured file names, QDash calls it again with
        the execution's outputs and pushes only the files it returns. Return a file that
        already held the values too, unless the updater reports it from
        :meth:`VerifiedParamsUpdater.target_files`.
        """
        ...


@runtime_checkable
class VerifiedParamsUpdater(ParamsUpdater, Protocol):
    """A :class:`ParamsUpdater` that can verify a write and undo exactly what it changed.

    QDash requires it to apply an agent's committed candidate, and refuses the apply on a
    backend whose updater offers only :meth:`~ParamsUpdater.update`.
    """

    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        """Return the params files the given parameters map to, changed or not."""
        ...

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        """Write the parameters, filling ``record`` as each write lands.

        Returns the names of the files the write changed.
        """
        ...

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult:
        """Undo the writes in ``record`` that no other writer has changed since."""
        ...

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Read the parameters back and return the names of the files that hold them.

        Raises:
            ValueError: A file does not hold the given value.
        """
        ...
