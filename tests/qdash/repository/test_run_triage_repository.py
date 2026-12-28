"""Tests for the claims and attempt-guarded writes of a run's post-run triage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.datamodel.run import RunAdmission, RunDispatchStatus, RunKind
from qdash.datamodel.run_triage import (
    SETTLED_TRIAGE_STATUSES,
    RunTriageConfig,
    RunTriageState,
    RunTriageStatus,
)
from qdash.dbmodel.calibration.run import RunDocument
from qdash.repository import run_triage

BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _run(
    run_id: str = "cpr-1",
    *,
    triage_status: RunTriageStatus | None = RunTriageStatus.PENDING,
    attempt_id: str | None = None,
    minutes: int = 0,
    status: RunDispatchStatus = RunDispatchStatus.DISPATCHED,
    flow_run_id: str | None = "fr-1",
) -> None:
    RunDocument(
        run_id=run_id,
        project_id="proj-1",
        calibration_session_id="cs-1",
        chip_id="chip-1",
        run_kind=RunKind.WORKFLOW,
        idempotency_key=f"key-{run_id}",
        request_hash="hash",
        requested_by="alice",
        status=status,
        dispatch_token="token",
        admission=RunAdmission.ADMITTED,
        flow_run_id=flow_run_id,
        requested_at=BASE + timedelta(minutes=minutes),
        triage=(
            RunTriageState(
                config=RunTriageConfig(enabled=True),
                status=triage_status,
                attempt_id=attempt_id,
                triggered_by="alice",
            )
            if triage_status is not None
            else None
        ),
    ).insert()


def _triage_status(run_id: str = "cpr-1") -> RunTriageStatus | None:
    run = run_triage.find_run(run_id)
    assert run is not None
    return run.triage.status if run.triage is not None else None


def test_claim_pending_returns_its_own_write_once(init_db: Any) -> None:
    _run()

    claimed = run_triage.claim_pending("cpr-1", attempt_id="a-1", started_at=BASE)

    assert claimed is not None
    assert claimed.triage is not None
    assert claimed.triage.status == RunTriageStatus.EVALUATING_GATE
    assert claimed.triage.attempt_id == "a-1"
    assert run_triage.claim_pending("cpr-1", attempt_id="a-2", started_at=BASE) is None


def test_claim_settled_refuses_an_active_triage(init_db: Any) -> None:
    _run("cpr-none", triage_status=None)
    _run("cpr-done", triage_status=RunTriageStatus.COMPLETED)
    _run("cpr-busy", triage_status=RunTriageStatus.RUNNING)
    triage = RunTriageState(
        config=RunTriageConfig(enabled=True),
        status=RunTriageStatus.EVALUATING_GATE,
        attempt_id="a-1",
        triggered_by="alice",
    ).model_dump(mode="json")

    for run_id in ("cpr-none", "cpr-done"):
        claimed = run_triage.claim_settled(run_id, triage, settled=SETTLED_TRIAGE_STATUSES)
        assert claimed is not None
        assert claimed.triage is not None
        assert claimed.triage.attempt_id == "a-1"
    assert run_triage.claim_settled("cpr-busy", triage, settled=SETTLED_TRIAGE_STATUSES) is None


def test_skip_pending_closes_only_a_pending_triage(init_db: Any) -> None:
    _run()

    assert run_triage.skip_pending("cpr-1", summary="Not triaged", at=BASE)
    assert _triage_status() == RunTriageStatus.SKIPPED_CLEAN
    assert not run_triage.skip_pending("cpr-1", summary="Not triaged", at=BASE)


def test_list_pending_pages_dispatched_runs_oldest_first(init_db: Any) -> None:
    _run("cpr-b", minutes=1)
    _run("cpr-a", minutes=1)
    _run("cpr-c", minutes=2)
    _run("cpr-old", minutes=0)
    _run("cpr-unbound", flow_run_id="")
    _run("cpr-dispatching", status=RunDispatchStatus.DISPATCHING)
    _run("cpr-done", triage_status=RunTriageStatus.COMPLETED)

    first = run_triage.list_pending(after=None, limit=2)
    assert [run.run_id for run in first] == ["cpr-old", "cpr-a"]
    after = (first[-1].requested_at, first[-1].run_id)
    assert [run.run_id for run in run_triage.list_pending(after=after, limit=5)] == [
        "cpr-b",
        "cpr-c",
    ]


def test_fail_stale_fails_only_old_active_triages(init_db: Any) -> None:
    _run("cpr-old", triage_status=RunTriageStatus.RUNNING)
    _run("cpr-new", triage_status=RunTriageStatus.RUNNING)
    _run("cpr-pending")
    collection = RunDocument.get_collection()
    collection.update_one({"run_id": "cpr-old"}, {"$set": {"triage.started_at": BASE}})
    collection.update_one(
        {"run_id": "cpr-new"}, {"$set": {"triage.started_at": BASE + timedelta(hours=2)}}
    )

    failed = run_triage.fail_stale(
        statuses=[RunTriageStatus.RUNNING.value],
        started_before=BASE + timedelta(hours=1),
        error="stopped",
        at=BASE + timedelta(hours=3),
    )

    assert failed == 1
    assert _triage_status("cpr-old") == RunTriageStatus.FAILED
    assert _triage_status("cpr-new") == RunTriageStatus.RUNNING
    assert _triage_status("cpr-pending") == RunTriageStatus.PENDING


def test_write_attempt_needs_the_attempt_and_an_expected_status(init_db: Any) -> None:
    _run(triage_status=RunTriageStatus.EVALUATING_GATE, attempt_id="a-1")
    running = {"status": RunTriageStatus.RUNNING.value}

    assert not run_triage.write_attempt(
        "cpr-1", "a-2", statuses=[RunTriageStatus.EVALUATING_GATE.value], fields=running
    )
    assert not run_triage.write_attempt(
        "cpr-1", "a-1", statuses=[RunTriageStatus.RUNNING.value], fields=running
    )
    assert run_triage.write_attempt(
        "cpr-1", "a-1", statuses=[RunTriageStatus.EVALUATING_GATE.value], fields=running
    )
    assert _triage_status() == RunTriageStatus.RUNNING


def test_find_session_run_needs_the_session(init_db: Any) -> None:
    _run()

    assert run_triage.find_session_run("proj-1", "cs-1", "cpr-1") is not None
    assert run_triage.find_session_run("proj-1", "cs-2", "cpr-1") is None
