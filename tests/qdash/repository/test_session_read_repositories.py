"""Tests for the batched agent session reads and calibration decision rows of list views."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.dbmodel.calibration.agent_session import (
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)
from qdash.dbmodel.calibration.calibration_session import CalibrationDecisionDocument
from qdash.repository.agent_session import MongoAgentSessionRepository
from qdash.repository.calibration_session import MongoCalibrationSessionRepository

BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _record(
    id_field: str, record_id: str, project_id: str, session_id: str, **fields: Any
) -> dict[str, Any]:
    """A raw record of an agent session, with the unique keys its collection indexes."""
    return {
        id_field: record_id,
        "project_id": project_id,
        "session_id": session_id,
        "idempotency_key": record_id,
        "quota_slot": record_id,
        **fields,
    }


def test_counts_are_per_session_and_stay_in_the_project(init_db: Any) -> None:
    interventions = AgentInterventionDocument.get_collection()
    interventions.insert_many(
        [
            _record("intervention_id", "i-1", "proj-1", "s-1", status="pending"),
            _record("intervention_id", "i-2", "proj-1", "s-1", status="pending"),
            _record("intervention_id", "i-3", "proj-1", "s-1", status="answered"),
            _record("intervention_id", "i-4", "proj-1", "s-2", status="pending"),
            _record("intervention_id", "i-5", "proj-2", "s-1", status="pending"),
        ]
    )
    AgentDecisionDocument.get_collection().insert_many(
        [
            _record("decision_id", "d-1", "proj-1", "s-1"),
            _record("decision_id", "d-2", "proj-1", "s-3"),
            _record("decision_id", "d-3", "proj-2", "s-1"),
        ]
    )
    repo = MongoAgentSessionRepository()

    open_counts = repo.count_interventions("proj-1", ["s-1", "s-2"], statuses={"pending"})
    decisions = repo.count_decisions("proj-1", ["s-1", "s-2"])

    assert dict(open_counts) == {"s-1": 2, "s-2": 1}
    assert dict(decisions) == {"s-1": 1}


def test_policy_qids_reads_each_sessions_targets(init_db: Any) -> None:
    AgentSessionDocument.get_collection().insert_many(
        [
            {"project_id": "proj-1", "session_id": "s-1", "policy": {"qids": ["0", 1]}},
            {"project_id": "proj-1", "session_id": "s-2", "policy": {}},
            {"project_id": "proj-1", "session_id": "s-3"},
            {"project_id": "proj-2", "session_id": "s-4", "policy": {"qids": ["9"]}},
        ]
    )

    qids = MongoAgentSessionRepository().policy_qids("proj-1", ["s-1", "s-2", "s-3", "s-4"])

    assert qids == {"s-1": ["0", "1"], "s-2": [], "s-3": []}


def test_decision_rows_are_oldest_first_with_only_the_row_fields(init_db: Any) -> None:
    CalibrationDecisionDocument.get_collection().insert_many(
        [
            {
                "project_id": "proj-1",
                "calibration_session_id": "cs-1",
                "decision_id": "d-late",
                "idempotency_key": "d-late",
                "recorded_at": BASE + timedelta(minutes=1),
                "quota_slot": 1,
                "experiment": {"target": "0", "plan": "large"},
            },
            {
                "project_id": "proj-1",
                "calibration_session_id": "cs-2",
                "decision_id": "d-slot-1",
                "idempotency_key": "d-slot-1",
                "recorded_at": BASE,
                "quota_slot": 1,
            },
            {
                "project_id": "proj-1",
                "calibration_session_id": "cs-1",
                "decision_id": "d-slot-0",
                "idempotency_key": "d-slot-0",
                "recorded_at": BASE,
                "quota_slot": 0,
            },
            {
                "project_id": "proj-2",
                "calibration_session_id": "cs-1",
                "decision_id": "d-other",
                "idempotency_key": "d-other",
                "recorded_at": BASE,
                "quota_slot": 0,
            },
        ]
    )

    rows = MongoCalibrationSessionRepository().list_decision_rows("proj-1", ["cs-1", "cs-2"])

    assert [row["decision_id"] for row in rows] == ["d-slot-0", "d-slot-1", "d-late"]
    assert rows[-1]["experiment"] == {"target": "0"}
    assert "_id" not in rows[0]
