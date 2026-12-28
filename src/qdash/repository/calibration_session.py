"""Calibration sessions and their admission control, as the API services read and change them.

A calibration session groups the runs and agent sessions of one calibration objective; its
decisions record what was concluded from them. Every state change of a session is one
conditional update of its document (Mongo runs standalone): a child is reserved, its
reservation removed, and the session closed only while the session still matches what the
caller read. Services name the stored session through this module so they depend on the
repository's contract, not on the persistence models.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 - TypedDict fields are resolved at runtime
from typing import TYPE_CHECKING, Any, NotRequired, TypeAlias, TypedDict, cast

from qdash.datamodel.calibration_session import (
    CalibrationChildReservation,
    CalibrationSessionCloseOrigin,
    CalibrationSessionOrigin,
    CalibrationSessionStatus,
)
from qdash.dbmodel.calibration.calibration_session import (
    CalibrationConclusion,
    CalibrationDecisionDocument,
    CalibrationExperimentPlan,
    CalibrationSessionDocument,
)
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

# The stored calibration session and decision this repository returns. Services name them
# through these aliases so they depend on the repository's contract, not on the persistence
# models.
CalibrationSessionRecord: TypeAlias = CalibrationSessionDocument
CalibrationDecisionRecord: TypeAlias = CalibrationDecisionDocument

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


class CalibrationSessionProjection(TypedDict):
    """A calibration session projected to the fields its Execution list row shows."""

    calibration_session_id: str
    chip_id: str
    objective: NotRequired[str | None]
    status: NotRequired[str | None]
    origin: NotRequired[str | None]
    created_by: NotRequired[str | None]
    created_at: NotRequired[datetime | None]
    closed_at: NotRequired[datetime | None]


class CalibrationSessionRefRow(TypedDict):
    """A calibration session projected to the fields a reference to it shows."""

    calibration_session_id: str
    chip_id: str
    status: str
    objective: NotRequired[str | None]


@dataclass(frozen=True)
class SessionListFilter:
    """Which of a project's calibration sessions a list page shows; empty matches all."""

    chip_id: str | None = None
    created_by: str | None = None
    statuses: Collection[CalibrationSessionStatus] = ()
    origins: Collection[CalibrationSessionOrigin] = ()


@dataclass(frozen=True)
class ManualClose:
    """A person's close, applied only while the session's children are as they were read."""

    closed_at: datetime
    closed_by: str
    closing_note: str
    # The child count and number of pending reservations the caller's check read.
    child_count: int
    pending_count: int
    unknown_runs: Sequence[str] = ()
    unknown_starts: Sequence[CalibrationChildReservation] = ()


@dataclass(frozen=True)
class AutomaticClose:
    """QDash's close of an automatic session whose work ended, on its children as read."""

    closed_at: datetime
    closed_by: str
    closing_note: str
    child_count: int


def _reservation_bson(reservation: CalibrationChildReservation) -> dict[str, Any]:
    return {
        "reservation_id": reservation.reservation_id,
        "kind": reservation.kind.value,
        "child_id": reservation.child_id,
        "reserved_by": reservation.reserved_by,
        "reserved_at": reservation.reserved_at,
    }


def _scope(project_id: str, calibration_session_id: str) -> dict[str, Any]:
    return {"calibration_session_id": calibration_session_id, "project_id": project_id}


def _list_query(project_id: str, where: SessionListFilter) -> dict[str, Any]:
    query: dict[str, Any] = {"project_id": project_id}
    if where.chip_id is not None and where.chip_id != "":
        query["chip_id"] = where.chip_id
    if where.created_by is not None and where.created_by != "":
        query["created_by"] = where.created_by
    if len(where.statuses) > 0:
        query["status"] = {"$in": sorted({value.value for value in where.statuses})}
    if len(where.origins) > 0:
        wanted = sorted({value.value for value in where.origins})
        if CalibrationSessionOrigin.MANUAL in where.origins:
            # Sessions recorded before ``origin`` existed were all created by a person.
            query["$or"] = [{"origin": {"$in": wanted}}, {"origin": {"$exists": False}}]
        else:
            query["origin"] = {"$in": wanted}
    return query


class MongoCalibrationSessionRepository:
    """Read, create, and conditionally update calibration sessions and read their decisions."""

    # -- Reads -----------------------------------------------------------------------------

    def find(
        self, project_id: str, calibration_session_id: str
    ) -> CalibrationSessionDocument | None:
        """The project's calibration session with this ID, or None."""
        return CalibrationSessionDocument.find_one(
            {"project_id": project_id, "calibration_session_id": calibration_session_id}
        ).run()

    def list_page(
        self, project_id: str, where: SessionListFilter, *, skip: int, limit: int
    ) -> list[CalibrationSessionDocument]:
        """The project's matching sessions, newest first, ``limit`` after ``skip``."""
        return list(
            CalibrationSessionDocument.find(_list_query(project_id, where))
            .sort(
                [
                    ("created_at", SortDirection.DESCENDING),
                    ("calibration_session_id", SortDirection.DESCENDING),
                ]
            )
            .skip(skip)
            .limit(limit)
            .run()
        )

    def list_open_automatic(self, limit: int) -> list[CalibrationSessionDocument]:
        """Open automatic sessions of every project, least recently checked first."""
        return (
            CalibrationSessionDocument.find(
                {
                    "status": CalibrationSessionStatus.OPEN.value,
                    "origin": CalibrationSessionOrigin.AUTOMATIC.value,
                }
            )
            .sort(
                [
                    ("lifecycle_checked_at", SortDirection.ASCENDING),
                    ("created_at", SortDirection.ASCENDING),
                ]
            )
            .limit(limit)
            .run()
        )

    def list_chip_rows(self, project_id: str, chip_id: str) -> list[CalibrationSessionProjection]:
        """Every calibration session of the chip, as its list row shows it, in one query."""
        return list(
            cast(
                "Iterable[CalibrationSessionProjection]",
                CalibrationSessionDocument.get_collection().find(
                    {"project_id": project_id, "chip_id": chip_id},
                    {
                        "_id": 0,
                        "calibration_session_id": 1,
                        "chip_id": 1,
                        "objective": 1,
                        "status": 1,
                        "origin": 1,
                        "created_by": 1,
                        "created_at": 1,
                        "closed_at": 1,
                    },
                ),
            )
        )

    def list_refs(
        self, project_id: str, calibration_session_ids: Sequence[str]
    ) -> list[CalibrationSessionRefRow]:
        """The project's sessions with these IDs, projected for a reference, in one query."""
        return list(
            cast(
                "Iterable[CalibrationSessionRefRow]",
                CalibrationSessionDocument.get_collection().find(
                    {
                        "project_id": project_id,
                        "calibration_session_id": {"$in": list(calibration_session_ids)},
                    },
                    {
                        "_id": 0,
                        "calibration_session_id": 1,
                        "chip_id": 1,
                        "objective": 1,
                        "status": 1,
                    },
                ),
            )
        )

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

    # -- Writes ----------------------------------------------------------------------------

    def insert(self, session: CalibrationSessionDocument) -> None:
        """Insert a new calibration session."""
        session.insert()

    def reserve_child(
        self,
        project_id: str,
        calibration_session_id: str,
        reservation: CalibrationChildReservation,
    ) -> bool:
        """Push a reservation and raise the child count; False unless the session is open."""
        result = CalibrationSessionDocument.get_collection().update_one(
            {
                **_scope(project_id, calibration_session_id),
                "status": CalibrationSessionStatus.OPEN.value,
            },
            {
                "$push": {"pending_children": _reservation_bson(reservation)},
                "$inc": {"child_count": 1},
                "$set": {"updated_at": reservation.reserved_at},
            },
        )
        return result.matched_count != 0

    def remove_reservation(
        self,
        project_id: str,
        calibration_session_id: str,
        reservation_id: str,
        *,
        admit: bool,
        at: datetime,
    ) -> bool:
        """Remove a pending reservation; False when it is no longer pending.

        With ``admit``, the same update lists it in ``admitted_reservation_ids``.
        """
        update: dict[str, Any] = {
            "$pull": {"pending_children": {"reservation_id": reservation_id}},
            "$set": {"updated_at": at},
        }
        if admit:
            update["$addToSet"] = {"admitted_reservation_ids": reservation_id}
        result = CalibrationSessionDocument.get_collection().update_one(
            {
                **_scope(project_id, calibration_session_id),
                "pending_children.reservation_id": reservation_id,
            },
            update,
        )
        return result.matched_count == 1

    def close_manual(
        self, project_id: str, calibration_session_id: str, close: ManualClose
    ) -> bool:
        """Close an open session and clear its reservations; False when it changed meanwhile."""
        result = CalibrationSessionDocument.get_collection().update_one(
            {
                **_scope(project_id, calibration_session_id),
                "status": CalibrationSessionStatus.OPEN.value,
                "child_count": close.child_count,
                # No reservation was added (the count) or removed since they were read.
                "pending_children": {"$size": close.pending_count},
            },
            {
                "$set": {
                    "status": CalibrationSessionStatus.CLOSED.value,
                    "closed_at": close.closed_at,
                    "closed_by": close.closed_by,
                    "close_origin": CalibrationSessionCloseOrigin.MANUAL.value,
                    "closing_note": close.closing_note,
                    "closed_with_unknown_runs": list(close.unknown_runs),
                    "closed_with_unknown_starts": [
                        _reservation_bson(r) for r in close.unknown_starts
                    ],
                    "pending_children": [],
                    "updated_at": close.closed_at,
                }
            },
        )
        return result.matched_count != 0

    def close_automatic(
        self, project_id: str, calibration_session_id: str, close: AutomaticClose
    ) -> bool:
        """Close an open automatic session with no child started since its children were read.

        False when a child was reserved, or the session closed, meanwhile.
        """
        result = CalibrationSessionDocument.get_collection().update_one(
            {
                **_scope(project_id, calibration_session_id),
                "status": CalibrationSessionStatus.OPEN.value,
                "origin": CalibrationSessionOrigin.AUTOMATIC.value,
                # No child was reserved, and none started or finished being started, since the
                # children were read.
                "child_count": close.child_count,
                "pending_children": {"$size": 0},
            },
            {
                "$set": {
                    "status": CalibrationSessionStatus.CLOSED.value,
                    "closed_at": close.closed_at,
                    "closed_by": close.closed_by,
                    "close_origin": CalibrationSessionCloseOrigin.AUTOMATIC.value,
                    "closing_note": close.closing_note,
                    "closed_with_unknown_runs": [],
                    "closed_with_unknown_starts": [],
                    "lifecycle_checked_at": close.closed_at,
                    "updated_at": close.closed_at,
                }
            },
        )
        return result.modified_count == 1

    def mark_checked(self, project_id: str, calibration_session_id: str, at: datetime) -> None:
        """Record when QDash last checked whether an automatic session's work ended."""
        CalibrationSessionDocument.get_collection().update_one(
            _scope(project_id, calibration_session_id),
            {"$set": {"lifecycle_checked_at": at}},
        )


__all__ = [
    "AutomaticClose",
    "CalibrationConclusion",
    "CalibrationDecisionRecord",
    "CalibrationExperimentPlan",
    "CalibrationSessionProjection",
    "CalibrationSessionRecord",
    "CalibrationSessionRefRow",
    "ManualClose",
    "MongoCalibrationSessionRepository",
    "SessionListFilter",
]
