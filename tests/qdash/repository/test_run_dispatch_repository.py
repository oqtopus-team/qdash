"""Tests for the run ledger's API-side reads and conditional writes of a run's dispatch."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.datamodel.run import RunAdmission, RunDispatchStatus, RunKind
from qdash.repository import run_dispatch
from qdash.repository.run_dispatch import RunAlreadyRecorded, RunRecord

# Dispatch tokens of a run's first and second launch attempts.
FIRST_ATTEMPT = "attempt-1"
SECOND_ATTEMPT = "attempt-2"


def _run(
    run_id: str = "cpr-1",
    *,
    status: RunDispatchStatus = RunDispatchStatus.DISPATCHING,
    admission: RunAdmission = RunAdmission.PENDING,
    scope: str | None = "key:abc",
    calibration_session_id: str | None = "cs-1",
    flow_run_id: str | None = None,
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        project_id="proj-1",
        calibration_session_id=calibration_session_id,
        chip_id="chip-1",
        run_kind=RunKind.WORKFLOW,
        idempotency_key=f"key-{run_id}",
        idempotency_scope=scope,
        request_hash="hash",
        requested_by="alice",
        status=status,
        dispatch_token=FIRST_ATTEMPT,
        admission=admission,
        flow_run_id=flow_run_id,
    )


def _stored(run_id: str = "cpr-1") -> RunRecord:
    run = run_dispatch.find_run("proj-1", run_id)
    assert run is not None
    return run


def test_record_run_refuses_a_second_run_with_the_same_id_or_scope(init_db: Any) -> None:
    run_dispatch.record_run(_run())

    with pytest.raises(RunAlreadyRecorded):
        run_dispatch.record_run(_run())
    with pytest.raises(RunAlreadyRecorded):
        run_dispatch.record_run(_run("cpr-2"))


def test_runs_are_found_by_scope_and_by_their_legacy_key(init_db: Any) -> None:
    run_dispatch.record_run(_run())
    run_dispatch.record_run(_run("cpr-old", scope=None))

    scoped = run_dispatch.find_run_by_scope("proj-1", "key:abc")
    assert scoped is not None
    assert scoped.run_id == "cpr-1"
    legacy = run_dispatch.find_legacy_run("proj-1", "cs-1", "key-cpr-old")
    assert legacy is not None
    assert legacy.run_id == "cpr-old"
    # A run with a scope is never found as a legacy run.
    assert run_dispatch.find_legacy_run("proj-1", "cs-1", "key-cpr-1") is None
    assert run_dispatch.find_run("proj-2", "cpr-1") is None


def test_retry_rejected_needs_the_rejected_attempt_and_counts_it(init_db: Any) -> None:
    run_dispatch.record_run(_run(status=RunDispatchStatus.REJECTED))

    assert not run_dispatch.retry_rejected(
        "cpr-1", "another-attempt", {"dispatch_token": SECOND_ATTEMPT}
    )
    assert run_dispatch.retry_rejected(
        "cpr-1",
        FIRST_ATTEMPT,
        {"status": RunDispatchStatus.DISPATCHING.value, "dispatch_token": SECOND_ATTEMPT},
    )
    retried = _stored()
    assert retried.status == RunDispatchStatus.DISPATCHING
    assert retried.dispatch_token == SECOND_ATTEMPT
    assert retried.attempts == 2
    # The run is no longer rejected, so a concurrent retry of the old attempt changes nothing.
    assert not run_dispatch.retry_rejected("cpr-1", FIRST_ATTEMPT, {"dispatch_token": "attempt-3"})


def test_admit_only_the_pending_attempt_holding_the_run(init_db: Any) -> None:
    run_dispatch.record_run(_run())

    assert not run_dispatch.admit("cpr-1", "another-attempt")
    assert run_dispatch.admit("cpr-1", FIRST_ATTEMPT)
    assert _stored().admission == RunAdmission.ADMITTED
    assert not run_dispatch.admit("cpr-1", FIRST_ATTEMPT)


def test_settle_records_the_outcome_of_the_attempt_holding_the_run(init_db: Any) -> None:
    run_dispatch.record_run(_run())

    assert not run_dispatch.settle(
        "cpr-1", FIRST_ATTEMPT, RunDispatchStatus.DISPATCHED, {"flow_run_id": "fr-1"}
    )

    settled = _stored()
    assert settled.status == RunDispatchStatus.DISPATCHED
    assert settled.flow_run_id == "fr-1"


def test_settle_never_replaces_another_bound_flow_run(init_db: Any) -> None:
    run_dispatch.record_run(_run(flow_run_id="fr-bound"))

    conflict = run_dispatch.settle(
        "cpr-1", FIRST_ATTEMPT, RunDispatchStatus.DISPATCHED, {"flow_run_id": "fr-other"}
    )

    assert conflict
    settled = _stored()
    assert settled.status == RunDispatchStatus.UNKNOWN
    assert settled.flow_run_id == "fr-bound"
    assert "fr-other" in settled.error


def test_settle_without_a_flow_run_ignores_another_attempt(init_db: Any) -> None:
    run_dispatch.record_run(_run())

    run_dispatch.settle("cpr-1", "another-attempt", RunDispatchStatus.REJECTED, {"error": "no"})
    assert _stored().status == RunDispatchStatus.DISPATCHING

    run_dispatch.settle("cpr-1", FIRST_ATTEMPT, RunDispatchStatus.REJECTED, {"error": "busy"})
    rejected = _stored()
    assert rejected.status == RunDispatchStatus.REJECTED
    assert rejected.error == "busy"
