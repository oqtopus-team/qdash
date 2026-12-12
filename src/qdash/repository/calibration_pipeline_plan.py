"""Stored calibration pipeline plans: written once, read by their creator only."""

from __future__ import annotations

from typing import TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.calibration_pipeline_plan import (
    MAX_PLAN_SPEC_BYTES,
    PLAN_RETENTION_AFTER_EXPIRY,
    PLAN_TTL,
    CalibrationPipelinePlanDocument,
)

# The stored plan this repository returns and accepts. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
CalibrationPipelinePlanRecord: TypeAlias = CalibrationPipelinePlanDocument


class PlanAlreadyRecorded(RuntimeError):
    """Another plan already holds this plan's ID or creation scope; nothing was recorded."""


def find_plan(
    project_id: str, created_by: str, plan_id: str
) -> CalibrationPipelinePlanDocument | None:
    """The plan of this project created by this user, or None (also for another user's)."""
    return CalibrationPipelinePlanDocument.find_one(
        {"project_id": project_id, "plan_id": plan_id, "created_by": created_by}
    ).run()


def find_plan_by_scope(
    project_id: str, creation_scope: str
) -> CalibrationPipelinePlanDocument | None:
    """The plan created with this creation scope (creator and idempotency key), or None."""
    return CalibrationPipelinePlanDocument.find_one(
        {"project_id": project_id, "creation_scope": creation_scope}
    ).run()


def insert_plan(doc: CalibrationPipelinePlanDocument) -> None:
    """Insert a new plan; :class:`PlanAlreadyRecorded` when its creation scope is taken."""
    try:
        doc.insert()
    except DuplicateKeyError as exc:
        raise PlanAlreadyRecorded(f"Plan {doc.plan_id} or its creation scope is taken") from exc


__all__ = [
    "MAX_PLAN_SPEC_BYTES",
    "PLAN_RETENTION_AFTER_EXPIRY",
    "PLAN_TTL",
    "CalibrationPipelinePlanRecord",
    "PlanAlreadyRecorded",
    "find_plan",
    "find_plan_by_scope",
    "insert_plan",
]
