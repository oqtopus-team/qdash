"""Shared helpers for the qubit and coupling documents.

The calibration parameters in ``data`` are written only through
``qdash.repository.calibration_state``; the helpers here select a target and change its
other fields with field-level updates, so they never write over ``data``.
"""

from collections.abc import Mapping
from typing import Any, Protocol, Self

from qdash.common.utils.datetime import now


class CalibTargetDocument(Protocol):
    """The field-level update a qubit or coupling document offers."""

    def set(self, expression: Mapping[str, Any]) -> Self:
        """Apply ``{"$set": expression}`` to the stored document and read it back."""
        ...


def calib_target_query(
    *, project_id: str | None, username: str, qid: str, chip_id: str
) -> dict[str, str]:
    """Select one target in a project, or by its creator for legacy unscoped callers."""
    if project_id is not None:
        return {"project_id": project_id, "qid": qid, "chip_id": chip_id}
    return {"username": username, "qid": qid, "chip_id": chip_id}


def save_status(doc: CalibTargetDocument, status: str) -> None:
    """Set the target's status and update time with a field-level update."""
    doc.set({"status": status, "system_info.updated_at": now()})
