"""Tests for the reads and conditional writes of a calibration session's runs and agents."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.datamodel.agent_session import AgentSessionPolicy
from qdash.datamodel.launch_origin import LaunchSource, ReportedLaunchOrigin
from qdash.datamodel.run import RunDispatchStatus, RunFlowEndState, RunKind
from qdash.dbmodel.agent_session import AgentSessionDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.repository import calibration_session_children as children
from qdash.repository.pipeline_launch import MongoPipelineLaunchRepository, PipelineLaunchRecord
from qdash.repository.run_dispatch import RunRecord, find_run

BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _run(
    run_id: str,
    *,
    minutes: int = 0,
    run_kind: RunKind = RunKind.WORKFLOW,
    status: RunDispatchStatus = RunDispatchStatus.DISPATCHED,
    calibration_session_id: str | None = "cs-1",
    flow_run_id: str | None = None,
    reservation_id: str | None = None,
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        project_id="proj-1",
        calibration_session_id=calibration_session_id,
        chip_id="chip-1",
        run_kind=run_kind,
        idempotency_key=f"key-{run_id}",
        request_hash="hash",
        requested_by="alice",
        requested_at=BASE + timedelta(minutes=minutes),
        status=status,
        dispatch_token=f"token-{run_id}",
        flow_run_id=flow_run_id,
        reservation_id=reservation_id,
    )


def _stored(run_id: str) -> RunRecord:
    run = find_run("proj-1", run_id)
    assert run is not None
    return run


def _agent(session_id: str, *, minutes: int = 0, reservation_id: str | None = None) -> Any:
    return AgentSessionDocument(
        session_id=session_id,
        project_id="proj-1",
        chip_id="chip-1",
        created_by="alice",
        policy=AgentSessionPolicy(qids=["0"], allowed_tasks=["CheckRabi"]),
        created_at=BASE + timedelta(minutes=minutes),
        expires_at=BASE + timedelta(days=1),
        calibration_session_id="cs-1",
        calibration_reservation_id=reservation_id,
    )


def test_session_run_reads_leave_agent_actions_out_where_listed(init_db: Any) -> None:
    for run in [
        _run("run-2", minutes=2),
        _run("run-1", minutes=1),
        _run("run-action", minutes=3, run_kind=RunKind.AGENT_ACTION),
        _run("run-rejected", minutes=4, status=RunDispatchStatus.REJECTED),
        _run("run-other", minutes=5, calibration_session_id="cs-2"),
    ]:
        run.insert()

    every = children.list_session_runs("proj-1", "cs-1")
    unrejected = children.list_unrejected_runs("proj-1", "cs-1")
    recent = children.list_recent_runs("proj-1", "cs-1", limit=2)

    assert [r.run_id for r in every] == ["run-1", "run-2", "run-action", "run-rejected"]
    assert [r.run_id for r in unrejected] == ["run-1", "run-2"]
    assert [r.run_id for r in recent] == ["run-rejected", "run-2"]
    assert children.count_listed_runs("proj-1", "cs-1") == 3


def test_reject_unlaunched_run_matches_only_the_dispatching_attempt_of_the_reservation(
    init_db: Any,
) -> None:
    dispatching = RunDispatchStatus.DISPATCHING
    _run("run-1", status=dispatching, reservation_id="csr-1").insert()
    _run("run-2", status=RunDispatchStatus.DISPATCHED, reservation_id="csr-2").insert()

    children.reject_unlaunched_run("run-1", "csr-other", error="stopped", at=BASE)
    children.reject_unlaunched_run("run-2", "csr-2", error="stopped", at=BASE)
    assert _stored("run-1").status == dispatching
    assert _stored("run-2").status == RunDispatchStatus.DISPATCHED

    children.reject_unlaunched_run("run-1", "csr-1", error="stopped", at=BASE)
    rejected = _stored("run-1")
    assert rejected.status == RunDispatchStatus.REJECTED
    assert rejected.error == "stopped"


def test_record_flow_end_writes_only_for_the_flow_run_the_record_still_names(
    init_db: Any,
) -> None:
    run = _run("run-1", flow_run_id="flow-1")
    run.insert()

    stale = run.model_copy(update={"flow_run_id": "flow-old"})
    children.record_flow_end(stale, RunFlowEndState.FAILED.value, BASE)
    assert _stored("run-1").flow_end_state is None

    children.record_flow_end(run, RunFlowEndState.COMPLETED.value, BASE)
    assert _stored("run-1").flow_end_state == RunFlowEndState.COMPLETED

    children.record_flow_end(run, None, BASE)
    assert _stored("run-1").flow_end_state is None
    assert _stored("run-1").flow_end_observed_at is None


def test_agent_reads_order_count_and_match_the_holding_reservation(init_db: Any) -> None:
    _agent("agent-2", minutes=2, reservation_id="csr-2").insert()
    _agent("agent-1", minutes=1).insert()

    assert [a.session_id for a in children.list_session_agents("proj-1", "cs-1")] == [
        "agent-1",
        "agent-2",
    ]
    assert [a.session_id for a in children.list_recent_agents("proj-1", "cs-1", 1)] == ["agent-2"]
    assert children.count_agents("proj-1", "cs-1") == 2
    assert children.find_agent("proj-1", "agent-1") is not None
    assert children.find_agent("proj-1", "agent-2", reservation_id="csr-other") is None
    assert children.find_agent("proj-1", "agent-2", reservation_id="csr-2") is not None
    assert children.find_agent("proj-2", "agent-1") is None

    rows = children.list_agent_admissions("proj-1", ["agent-1", "agent-x"])
    assert [row["session_id"] for row in rows] == ["agent-1"]
    assert set(rows[0]) <= {
        "session_id",
        "chip_id",
        "calibration_session_id",
        "calibration_admission",
    }


def test_link_reads_project_runs_by_id_or_flow_run_without_agent_actions(init_db: Any) -> None:
    _run("run-1", flow_run_id="flow-1").insert()
    _run("run-action", flow_run_id="flow-1", run_kind=RunKind.AGENT_ACTION).insert()
    _run("run-2", flow_run_id="flow-2", calibration_session_id=None).insert()

    by_id = children.list_run_links("proj-1", ["run-1", "run-action", "run-2"])
    by_flow = children.list_flow_run_links("proj-1", ["flow-1"])

    assert sorted(row["run_id"] for row in by_id) == ["run-1", "run-2"]
    assert [row["run_id"] for row in by_flow] == ["run-1"]
    assert set(by_flow[0]) == {"run_id", "calibration_session_id", "chip_id", "flow_run_id"}


def test_chip_session_runs_and_their_step_executions_are_projected(init_db: Any) -> None:
    _run("run-1", flow_run_id="flow-1").insert()
    _run("run-action", run_kind=RunKind.AGENT_ACTION).insert()
    ExecutionHistoryDocument.get_collection().insert_many(
        [
            {
                "project_id": "proj-1",
                "chip_id": "chip-1",
                "execution_id": "stamped",
                "status": "completed",
                "note": {"calibration_run_id": "run-1", "flow_run_id": "flow-x"},
            },
            {
                "project_id": "proj-1",
                "chip_id": "chip-1",
                "execution_id": "by-flow",
                "status": "running",
                "note": {"flow_run_id": "flow-1"},
            },
            {
                "project_id": "proj-1",
                "chip_id": "chip-1",
                "execution_id": "stamped-elsewhere",
                "note": {"calibration_run_id": "run-9", "flow_run_id": "flow-1"},
            },
        ]
    )

    runs = children.list_chip_session_runs("proj-1", "chip-1", ["cs-1"])
    executions = children.list_chip_run_executions("proj-1", "chip-1", ["run-1"], ["flow-1"])

    assert [run["run_id"] for run in runs] == ["run-1"]
    assert "dispatch_token" not in runs[0]
    assert sorted(e["execution_id"] for e in executions) == ["by-flow", "stamped"]
    assert children.run_execution_clauses(["run-1"], []) == [
        {"note.calibration_run_id": {"$in": ["run-1"]}}
    ]


def test_launch_origins_are_read_for_the_project_flow_runs(init_db: Any) -> None:
    origin = ReportedLaunchOrigin(source=LaunchSource.AGENT_TOOL, tool="qdash_run_pipeline")
    repo = MongoPipelineLaunchRepository()
    repo.insert_once(
        PipelineLaunchRecord(
            project_id="proj-1",
            chip_id="chip-1",
            flow_run_id="flow-1",
            requested_by="alice",
            reported_origin=origin,
        )
    )
    repo.insert_once(
        PipelineLaunchRecord(
            project_id="proj-2",
            chip_id="chip-1",
            flow_run_id="flow-2",
            requested_by="alice",
            reported_origin=origin,
        )
    )

    rows = repo.list_origins("proj-1", ["flow-1", "flow-2"])

    assert [row["flow_run_id"] for row in rows] == ["flow-1"]
    assert set(rows[0]) == {"chip_id", "flow_run_id", "reported_origin"}
