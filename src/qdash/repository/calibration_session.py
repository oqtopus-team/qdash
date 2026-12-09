"""Reads of calibration sessions and their decisions for the API services.

A calibration session groups the runs and agent sessions of one calibration objective; its
decisions record what was concluded from them. Services name the stored session through this
module so they depend on the repository's contract, not on the persistence models.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeAlias

from qdash.dbmodel.calibration_session import (
    CalibrationDecisionDocument,
    CalibrationSessionDocument,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

# The stored calibration session this repository returns.
CalibrationSessionRecord: TypeAlias = CalibrationSessionDocument

# The decision fields a session's list row reads.
_DECISION_ROW_PROJECTION = {
    "_id": 0,
    "decision_id": 1,
    "calibration_session_id": 1,
    "recorded_at": 1,
    "quota_slot": 1,
    "conclusion": 1,
    "supersedes_decision_id": 1,
    "experiment.target": 1,
}


class MongoCalibrationSessionRepository:
    """Read calibration sessions and their decisions."""

    def find(
        self, project_id: str, calibration_session_id: str
    ) -> CalibrationSessionDocument | None:
        """The project's calibration session with this ID, or None."""
        return CalibrationSessionDocument.find_one(
            {"project_id": project_id, "calibration_session_id": calibration_session_id}
        ).run()

    def list_decision_rows(
        self, project_id: str, calibration_session_ids: Sequence[str]
    ) -> list[dict[str, Any]]:
        """The decisions of these sessions as list-row fields, oldest first, in one query."""
        return list(
            CalibrationDecisionDocument.get_collection()
            .find(
                {
                    "project_id": project_id,
                    "calibration_session_id": {"$in": list(calibration_session_ids)},
                },
                _DECISION_ROW_PROJECTION,
            )
            .sort([("recorded_at", 1), ("quota_slot", 1)])
        )


__all__ = ["CalibrationSessionRecord", "MongoCalibrationSessionRepository"]
