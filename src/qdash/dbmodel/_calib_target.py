"""Shared calibration-data helpers for the qubit and coupling documents.

Both documents store a target's current calibration parameters in ``data`` and
record a history snapshot after each change; these helpers keep the two in step.
"""

from typing import Any, Protocol

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.lookups import user_id_for_username


class CalibTargetDocument(Protocol):
    """The fields a qubit or coupling document shares for calibration updates."""

    project_id: str
    user_id: str | None
    username: str
    status: str
    data: dict[str, Any]
    system_info: SystemInfoModel

    def save(self) -> object:
        """Persist the document."""
        ...


def merge_calib_data(existing: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Merge calibration data recursively into ``existing`` and return it."""
    for key, value in new.items():
        if key in existing and isinstance(existing[key], dict) and isinstance(value, dict):
            existing[key] = merge_calib_data(existing[key], value)
        else:
            existing[key] = value
    return existing


def calib_target_query(
    *, project_id: str | None, username: str, qid: str, chip_id: str
) -> dict[str, str]:
    """Select one target in a project, or by its creator for legacy unscoped callers."""
    if project_id is not None:
        return {"project_id": project_id, "qid": qid, "chip_id": chip_id}
    return {"username": username, "qid": qid, "chip_id": chip_id}


def save_calib_edit(doc: CalibTargetDocument, username: str) -> None:
    """Attribute an edited document to ``username``, stamp its update time, and save it."""
    doc.user_id = user_id_for_username(username)
    doc.username = username
    doc.system_info.update_time()
    doc.save()


def save_status(doc: CalibTargetDocument, status: str) -> None:
    """Set the target's status, stamp its update time, and save it."""
    doc.status = status
    doc.system_info.update_time()
    doc.save()
