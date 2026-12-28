"""Tests for releasing execution locks whose runs died without releasing them."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

import qdash.api.services.execution.service as execution_service
from qdash.api.adapters.prefect import flow_runs as prefect_flow_runs
from qdash.api.services.calibration_session.lifecycle import CalibrationSessionLifecycle
from qdash.api.services.execution import RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS
from qdash.api.services.execution_reconciliation import (
    MISSING_FLOW_RUN_GRACE_SECONDS,
    ORPHAN_LOCK_GRACE_SECONDS,
)
from qdash.common.execution_resources import MIGRATION_LOCK_LEASE
from qdash.common.utils.datetime import now
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.repository.execution_lock import MongoExecutionLockRepository
from tests.qdash.api.services.test_execution_service import (
    CHIP_ID,
    PROJECT_ID,
    _FakeSyncClient,
    _make_execution,
    _make_get_client,
    _make_run,
    _make_service,
    _make_task,
    _RaisingSyncClient,
    _reload_execution,
    _reload_task,
)


def _stub_prefect(monkeypatch: Any, runs: list[Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        prefect_flow_runs, "get_client", _make_get_client(_FakeSyncClient(runs), calls)
    )
    return calls


def _age_claim(owner: str, seconds: float) -> None:
    """Backdate one owner's claim, as if it had been taken ``seconds`` ago."""
    ExecutionLockDocument.get_collection().update_one(
        {"project_id": PROJECT_ID, "claims.execution_id": owner},
        {"$set": {"claims.$.claimed_at": now() - timedelta(seconds=seconds)}},
    )


def _owners() -> list[str]:
    return MongoExecutionLockRepository().list_owner_execution_ids(PROJECT_ID)


def _claim(owner: str, resources: tuple[str, ...] = ()) -> None:
    assert MongoExecutionLockRepository().try_lock(
        PROJECT_ID, owner, CHIP_ID, resources, exclusive=not resources
    )


def test_a_running_owner_whose_worker_crashed_is_failed_and_unlocked(
    monkeypatch: Any, init_db: Any
) -> None:
    """An OOM-killed worker that Prefect marked crashed no longer holds the chip."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")
    _claim("exec-1")
    _stub_prefect(monkeypatch, [_make_run(flow_run_id, "CRASHED")])

    result = _make_service().get_lock_status(PROJECT_ID)

    assert result.lock is False
    assert result.status == "failed"
    execution = _reload_execution("exec-1")
    assert execution is not None
    assert execution.status == "failed"
    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "failed"


def test_reconcile_project_locks_releases_an_older_running_owner_behind_a_newer_one(
    monkeypatch: Any, init_db: Any
) -> None:
    """Every owner of a claim is reconciled, not only the project's latest execution."""
    crashed_run, live_run = str(uuid4()), str(uuid4())
    older = _make_execution(
        execution_id="older", status="running", note={"flow_run_id": crashed_run}
    )
    older.start_at = now() - timedelta(hours=2)
    older.save()
    newer = _make_execution(execution_id="newer", status="running", note={"flow_run_id": live_run})
    newer.start_at = now() - timedelta(hours=1)
    newer.save()
    _claim("older", ("mux:0",))
    _claim("newer", ("mux:1",))
    _stub_prefect(monkeypatch, [_make_run(crashed_run, "CRASHED"), _make_run(live_run, "RUNNING")])

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert _owners() == ["newer"]


def test_an_unrecorded_claim_is_kept_within_the_grace_window(
    monkeypatch: Any, init_db: Any
) -> None:
    """A dispatch still between claiming and recording its run keeps the chip."""
    _claim("dispatching")
    _age_claim("dispatching", ORPHAN_LOCK_GRACE_SECONDS / 2)
    _stub_prefect(monkeypatch, [])

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert _owners() == ["dispatching"]


def test_an_unrecorded_claim_is_released_after_the_grace_window(
    monkeypatch: Any, init_db: Any
) -> None:
    """The API stopped after claiming and before recording: the claim is an orphan."""
    _claim("orphan", ("mux:0",))
    _claim("recorded", ("mux:1",))
    _make_execution(execution_id="recorded", status="completed")
    _age_claim("orphan", ORPHAN_LOCK_GRACE_SECONDS + 60)
    _age_claim("recorded", ORPHAN_LOCK_GRACE_SECONDS + 60)
    _stub_prefect(monkeypatch, [])

    result = _make_service().get_lock_status(PROJECT_ID)

    # A recorded owner is never an orphan, however old its claim.
    assert result.lock is True
    assert _owners() == ["recorded"]


_MIGRATION_OWNER = "migration:rename-quel3-capture-delay-ns-v1:" + "0" * 32


def test_a_migration_claim_outlives_the_orphan_grace_window(monkeypatch: Any, init_db: Any) -> None:
    """A running database migration records no execution, yet keeps executions out."""
    _claim(_MIGRATION_OWNER)
    _age_claim(_MIGRATION_OWNER, 5 * 60)
    _stub_prefect(monkeypatch, [])

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert ORPHAN_LOCK_GRACE_SECONDS < 5 * 60
    assert _owners() == [_MIGRATION_OWNER]


def test_a_migration_claim_is_released_after_its_lease(monkeypatch: Any, init_db: Any) -> None:
    """A migration that died holding its claim stops blocking executions after the lease."""
    _claim(_MIGRATION_OWNER)
    _age_claim(_MIGRATION_OWNER, MIGRATION_LOCK_LEASE.total_seconds() + 60)
    _stub_prefect(monkeypatch, [])

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert _owners() == []


def test_a_migration_claim_renewed_after_it_was_read_is_kept(
    monkeypatch: Any, init_db: Any
) -> None:
    """The migration renews its lease between the reconciler's read and its release."""
    _claim(_MIGRATION_OWNER)
    _age_claim(_MIGRATION_OWNER, MIGRATION_LOCK_LEASE.total_seconds() + 60)
    _stub_prefect(monkeypatch, [])
    original_list_claims = MongoExecutionLockRepository.list_claims

    def list_then_renew(self: MongoExecutionLockRepository, project_id: str) -> Any:
        claims = original_list_claims(self, project_id)
        _age_claim(_MIGRATION_OWNER, 0)
        return claims

    monkeypatch.setattr(MongoExecutionLockRepository, "list_claims", list_then_renew)

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert _owners() == [_MIGRATION_OWNER]
    assert MongoExecutionLockRepository().is_locked(PROJECT_ID)


def test_a_legacy_claim_without_a_timestamp_ages_from_the_lock_record(
    monkeypatch: Any, init_db: Any
) -> None:
    """Claims written before claimed_at existed fall back to the record's last update."""
    stale = now() - timedelta(seconds=ORPHAN_LOCK_GRACE_SECONDS + 60)
    ExecutionLockDocument.get_collection().insert_one(
        {
            "project_id": PROJECT_ID,
            "locked": True,
            "execution_id": "legacy",
            "claims": [
                {"execution_id": "legacy", "chip_id": CHIP_ID, "resources": [], "exclusive": True}
            ],
            "system_info": {"created_at": stale, "updated_at": stale},
        }
    )
    _stub_prefect(monkeypatch, [])

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert _owners() == []


@pytest.mark.parametrize(
    ("started_ago", "expected"),
    [
        (MISSING_FLOW_RUN_GRACE_SECONDS / 2, "running"),
        (MISSING_FLOW_RUN_GRACE_SECONDS + 60, "failed"),
    ],
)
def test_an_open_execution_whose_flow_run_prefect_lost_is_failed_after_the_grace_window(
    monkeypatch: Any, init_db: Any, started_ago: float, expected: str
) -> None:
    """A purged flow run can never close its execution, but a new one may not be listed yet."""
    execution = _make_execution(
        execution_id="exec-1", status="running", note={"flow_run_id": str(uuid4())}
    )
    execution.start_at = now() - timedelta(seconds=started_ago)
    execution.save()
    _claim("exec-1")
    _stub_prefect(monkeypatch, [])

    _make_service().reconcile_project_locks(PROJECT_ID)

    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == expected
    if expected == "failed":
        assert reloaded.message == "Prefect flow run not found during reconciliation"
        assert _owners() == []
    else:
        assert _owners() == ["exec-1"]


def test_an_open_execution_is_kept_when_prefect_cannot_be_read(
    monkeypatch: Any, init_db: Any
) -> None:
    """A failed Prefect read is not evidence that the flow run is gone."""
    execution = _make_execution(
        execution_id="exec-1", status="running", note={"flow_run_id": str(uuid4())}
    )
    execution.start_at = now() - timedelta(days=1)
    execution.save()
    _claim("exec-1")
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(_RaisingSyncClient(), []))

    _make_service().reconcile_project_locks(PROJECT_ID)

    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "running"
    assert _owners() == ["exec-1"]


@pytest.mark.parametrize(
    ("state", "claim_age", "released"),
    [
        ("CRASHED", 0.0, True),
        ("COMPLETED", 0.0, True),
        ("RUNNING", MISSING_FLOW_RUN_GRACE_SECONDS * 10, False),
        (None, MISSING_FLOW_RUN_GRACE_SECONDS / 2, False),
        (None, MISSING_FLOW_RUN_GRACE_SECONDS + 60, True),
    ],
)
def test_a_pipeline_flow_claim_with_no_recorded_step_follows_its_flow_run(
    monkeypatch: Any, init_db: Any, state: str | None, claim_age: float, released: bool
) -> None:
    """A ``flow:`` reservation taken before any step was recorded ends with its flow run."""
    flow_run_id = str(uuid4())
    owner = f"flow:{flow_run_id}"
    _claim(owner)
    _age_claim(owner, claim_age)
    _stub_prefect(monkeypatch, [_make_run(flow_run_id, state)] if state is not None else [])

    _make_service().reconcile_project_locks(PROJECT_ID)

    assert _owners() == ([] if released else [owner])


def test_the_lifecycle_sweep_reconciles_every_locked_project(
    monkeypatch: Any, init_db: Any
) -> None:
    """The periodic sweep frees a crashed run's lock even when nobody polls the project."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _claim("exec-1")
    _stub_prefect(monkeypatch, [_make_run(flow_run_id, "CRASHED")])

    checks = CalibrationSessionLifecycle(read_flow_states=lambda _ids: {}).sweep()

    assert checks == []
    assert _owners() == []
    assert MongoExecutionLockRepository().list_locked_projects() == []


def test_the_lifecycle_sweep_survives_a_failing_project_and_honours_stop(init_db: Any) -> None:
    """One project's failure never stops the others; a stop request ends the lock sweep."""
    import threading

    reconciled: list[str] = []

    def reconcile(project_id: str) -> None:
        reconciled.append(project_id)
        if project_id == "proj-bad":
            raise RuntimeError("boom")

    lifecycle = CalibrationSessionLifecycle(
        read_flow_states=lambda _ids: {},
        locked_projects=lambda: ["proj-bad", "proj-good"],
        reconcile_locks=reconcile,
    )

    lifecycle.sweep()
    assert reconciled == ["proj-bad", "proj-good"]

    reconciled.clear()
    stop = threading.Event()
    stop.set()
    lifecycle.sweep(stop=stop)
    assert reconciled == []


def test_lock_polls_check_a_running_owner_at_most_once_per_interval(
    monkeypatch: Any, init_db: Any
) -> None:
    """Polling clients do not multiply Prefect reads for a run that keeps running."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _claim("exec-1")
    calls = _stub_prefect(monkeypatch, [_make_run(flow_run_id, "RUNNING")])
    clock = [1000.0]
    monkeypatch.setattr(execution_service, "monotonic", lambda: clock[0])
    service = _make_service()

    service.get_lock_status(PROJECT_ID)
    clock[0] += RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS / 2
    service.get_lock_status(PROJECT_ID)
    assert len(calls) == 1

    # A conflict or the sweep reconciles at once, whatever the poll interval.
    service.reconcile_project_locks(PROJECT_ID)
    assert len(calls) == 2

    clock[0] += RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS
    service.get_lock_status(PROJECT_ID)
    assert len(calls) == 3


def test_lock_polls_still_check_a_scheduled_owner_on_every_poll(
    monkeypatch: Any, init_db: Any
) -> None:
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="scheduled", note={"flow_run_id": flow_run_id})
    _claim("exec-1")
    calls = _stub_prefect(monkeypatch, [_make_run(flow_run_id, "PENDING")])
    monkeypatch.setattr(execution_service, "monotonic", lambda: 1000.0)
    service = _make_service()

    service.get_lock_status(PROJECT_ID)
    service.get_lock_status(PROJECT_ID)

    assert len(calls) == 2


def test_lock_polls_check_a_pipeline_reservation_at_most_once_per_interval(
    monkeypatch: Any, init_db: Any
) -> None:
    """A ``flow:`` claim with no recorded step is checked against Prefect on the interval."""
    flow_run_id = str(uuid4())
    _claim(f"flow:{flow_run_id}")
    calls = _stub_prefect(monkeypatch, [_make_run(flow_run_id, "RUNNING")])
    clock = [1000.0]
    monkeypatch.setattr(execution_service, "monotonic", lambda: clock[0])
    service = _make_service()

    service.get_lock_status(PROJECT_ID)
    clock[0] += RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS / 2
    service.get_lock_status(PROJECT_ID)
    assert len(calls) == 1

    clock[0] += RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS
    service.get_lock_status(PROJECT_ID)
    assert len(calls) == 2
    assert _owners() == [f"flow:{flow_run_id}"]
