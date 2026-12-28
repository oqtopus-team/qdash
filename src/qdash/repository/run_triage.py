"""Claims and conditional writes of a run's post-run triage (``RunDocument.triage``).

A process claims a pending triage with one conditional update that names its attempt
(``triage.attempt_id``); every later write of the attempt requires that ID and the status the
attempt expects, so an attempt overtaken by a newer one changes nothing. A claim returns the
run exactly as its update wrote it, never a later read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pymongo import ReturnDocument

from qdash.datamodel.run import RunDispatchStatus
from qdash.datamodel.run_triage import RunTriageStatus
from qdash.dbmodel.calibration.run import RunDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import datetime


def find_run(run_id: str) -> RunDocument | None:
    """The run with this ID, in any project."""
    return RunDocument.find_one({"run_id": run_id}).run()


def find_session_run(
    project_id: str, calibration_session_id: str, run_id: str
) -> RunDocument | None:
    """The project's run with this ID in a calibration session, or None."""
    return RunDocument.find_one(
        {
            "project_id": project_id,
            "calibration_session_id": calibration_session_id,
            "run_id": run_id,
        }
    ).run()


def claim_pending(run_id: str, *, attempt_id: str, started_at: datetime) -> RunDocument | None:
    """Take a pending triage for an attempt: ``pending`` -> ``evaluating_gate``.

    Returns the run as the update wrote it, or None when no pending triage of the run was left.
    """
    return _run_of(
        RunDocument.get_collection().find_one_and_update(
            {"run_id": run_id, "triage.status": RunTriageStatus.PENDING.value},
            {
                "$set": {
                    "triage.status": RunTriageStatus.EVALUATING_GATE.value,
                    "triage.attempt_id": attempt_id,
                    "triage.started_at": started_at,
                    "triage.error": None,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
    )


def claim_settled(
    run_id: str, triage: dict[str, Any], *, settled: Collection[RunTriageStatus]
) -> RunDocument | None:
    """Store a new, already claimed triage unless one of the run is active.

    The run must have no triage or one in a ``settled`` status. Returns the run as the update
    wrote it, or None when a triage of the run is active.
    """
    return _run_of(
        RunDocument.get_collection().find_one_and_update(
            {
                "run_id": run_id,
                "$or": [
                    {"triage": None},
                    {"triage.status": {"$in": [status.value for status in settled]}},
                ],
            },
            {"$set": {"triage": triage}},
            return_document=ReturnDocument.AFTER,
        )
    )


def skip_pending(run_id: str, *, summary: str, at: datetime) -> bool:
    """Close a pending triage without evaluating it; False when none was pending."""
    result = RunDocument.get_collection().update_one(
        {"run_id": run_id, "triage.status": RunTriageStatus.PENDING.value},
        {
            "$set": {
                "triage.status": RunTriageStatus.SKIPPED_CLEAN.value,
                "triage.summary": summary,
                "triage.started_at": at,
                "triage.completed_at": at,
            }
        },
    )
    return int(result.modified_count) == 1


def list_pending(*, after: tuple[datetime, str] | None, limit: int) -> list[RunDocument]:
    """Dispatched runs with a flow run and a pending triage, oldest first.

    Ordered by ``(requested_at, run_id)``; ``after`` starts past that position of an earlier
    page.
    """
    query: dict[str, Any] = {
        "triage.status": RunTriageStatus.PENDING.value,
        "status": RunDispatchStatus.DISPATCHED.value,
        "flow_run_id": {"$nin": [None, ""]},
    }
    if after is not None:
        requested_at, run_id = after
        query["$or"] = [
            {"requested_at": {"$gt": requested_at}},
            {"requested_at": requested_at, "run_id": {"$gt": run_id}},
        ]
    return (
        RunDocument.find(query)
        .sort([("requested_at", SortDirection.ASCENDING), ("run_id", SortDirection.ASCENDING)])
        .limit(limit)
        .run()
    )


def fail_stale(
    *, statuses: Collection[str], started_before: datetime, error: str, at: datetime
) -> int:
    """Record ``failed`` for triages in ``statuses`` claimed before ``started_before``."""
    result = RunDocument.get_collection().update_many(
        {
            "triage.status": {"$in": list(statuses)},
            "triage.started_at": {"$lt": started_before},
        },
        {
            "$set": {
                "triage.status": RunTriageStatus.FAILED.value,
                "triage.error": error,
                "triage.completed_at": at,
            }
        },
    )
    return int(result.modified_count)


def write_attempt(
    run_id: str, attempt_id: str, *, statuses: Collection[str], fields: Mapping[str, Any]
) -> bool:
    """Set triage ``fields`` only while the attempt holds the run in one of ``statuses``.

    ``fields`` are named as in the triage (``status``, not ``triage.status``). Returns whether
    the attempt still held the run.
    """
    result = RunDocument.get_collection().update_one(
        {
            "run_id": run_id,
            "triage.attempt_id": attempt_id,
            "triage.status": {"$in": list(statuses)},
        },
        {"$set": {f"triage.{name}": value for name, value in fields.items()}},
    )
    return int(result.matched_count) == 1


def _run_of(raw: Mapping[str, Any] | None) -> RunDocument | None:
    if raw is None:
        return None
    return cast("RunDocument", RunDocument.model_validate(raw))


__all__ = [
    "claim_pending",
    "claim_settled",
    "fail_stale",
    "find_run",
    "find_session_run",
    "list_pending",
    "skip_pending",
    "write_attempt",
]
