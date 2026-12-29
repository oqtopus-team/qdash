"""Tests for settling agent backend applies whose flow run died without settling them."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from qdash.api.services.calibration_session.apply_reconciliation import reconcile_unsettled_applies
from qdash.api.services.calibration_session.lifecycle import CalibrationSessionLifecycle
from qdash.api.services.execution_reconciliation import (
    MISSING_FLOW_RUN_GRACE_SECONDS,
    ORPHAN_LOCK_GRACE_SECONDS,
)
from qdash.common.utils.datetime import now
from qdash.dbmodel.calibration.agent_session import (
    AgentBackendApplyLockDocument,
    AgentCandidateCommitDocument,
)
from qdash.repository.agent_parameter_state import acquire_backend_apply_lock
from qdash.repository.backend_apply_lease import (
    BACKEND_APPLY_LEASE_TTL,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
    agent_apply_holder,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

RETRY_ATTEMPT = "token-2"


def _stuck_apply(
    *,
    backend_status: str,
    operation_id: str | None,
    requested_ago: float,
    commit_id: str = "commit-1",
    attempt: str = "token-1",
) -> None:
    """A committed candidate whose apply holds the chip's lease and has not settled."""
    AgentCandidateCommitDocument(
        commit_id=commit_id,
        session_id="session-1",
        action_id="action-1",
        project_id="project-1",
        idempotency_key=f"{commit_id}-key",
        request_hash="hash",
        execution_id="execution-1",
        task_id="task-1",
        task_name="CheckRabi",
        chip_id="chip-1",
        qid="Q00",
        parameter_name="drive_amplitude",
        value=0.12,
        status="committed",
        after_snapshot={"value": 0.12},
        committed_by="tester",
        state_version_before=1,
        state_version_after=2,
        backend_status=backend_status,
        backend_dispatch_token=attempt,
        backend_dispatch_confirmed=True,
        backend_operation_id=operation_id,
        backend_requested_at=now() - timedelta(seconds=requested_ago),
    ).insert()
    assert (
        acquire_backend_apply_lock(
            project_id="project-1",
            chip_id="chip-1",
            session_id="session-1",
            commit_id=commit_id,
            token=attempt,
        )
        is None
    )


def _saved(commit_id: str = "commit-1") -> AgentCandidateCommitDocument:
    saved = AgentCandidateCommitDocument.find_one({"commit_id": commit_id}).run()
    assert saved is not None
    return saved


def _leases() -> int:
    return AgentBackendApplyLockDocument.find({}).count()


def _prefect(states: dict[str, str | None]) -> Any:
    def read(flow_run_ids: Sequence[str]) -> Mapping[str, str | None]:
        return {key: value for key, value in states.items() if key in flow_run_ids}

    return read


def test_the_sweep_settles_an_apply_whose_worker_was_oom_killed(init_db: Any) -> None:
    """Prefect reports the run crashed, but no hook ran: the sweep fails it and frees the chip."""
    flow_run_id = str(uuid4())
    _stuck_apply(backend_status="applying", operation_id=flow_run_id, requested_ago=600)
    files = MongoBackendApplyLeaseStore()
    commit = _saved()
    holder = agent_apply_holder(commit.commit_id, commit.backend_dispatch_token)
    assert (
        files.try_acquire(ResourceClaim("chip:chip-1"), holder, BACKEND_APPLY_LEASE_TTL) is not None
    )

    CalibrationSessionLifecycle(
        read_flow_states=_prefect({flow_run_id: "CRASHED"}),
        locked_projects=list,
    ).sweep()

    saved = _saved()
    assert saved.backend_status == "failed"
    assert saved.backend_verified is False
    assert "crashed" in saved.backend_error
    assert saved.backend_applied_at is not None
    assert _leases() == 0
    assert (
        files.try_acquire(ResourceClaim("chip:chip-1"), holder, BACKEND_APPLY_LEASE_TTL) is not None
    )


@pytest.mark.parametrize(
    ("requested_ago", "settled"),
    [(ORPHAN_LOCK_GRACE_SECONDS / 4, False), (ORPHAN_LOCK_GRACE_SECONDS + 60, True)],
)
def test_a_dispatch_that_timed_out_without_a_flow_run_is_settled_after_the_grace(
    init_db: Any, requested_ago: float, settled: bool
) -> None:
    """The API never learned the flow run; past the dispatch deadline it can only be failed."""
    _stuck_apply(backend_status="dispatching", operation_id=None, requested_ago=requested_ago)

    failed = reconcile_unsettled_applies(_prefect({}))

    assert failed == (["commit-1"] if settled else [])
    assert _saved().backend_status == ("failed" if settled else "dispatching")
    assert _leases() == (0 if settled else 1)


@pytest.mark.parametrize(
    ("state", "requested_ago", "settled"),
    [
        ("RUNNING", 3600.0, False),
        ("SCHEDULED", 3600.0, False),
        ("CANCELLED", 0.0, True),
        ("COMPLETED", 0.0, True),
        (None, MISSING_FLOW_RUN_GRACE_SECONDS / 2, False),
        (None, MISSING_FLOW_RUN_GRACE_SECONDS + 60, True),
    ],
)
def test_a_queued_apply_follows_its_flow_run(
    init_db: Any, state: str | None, requested_ago: float, settled: bool
) -> None:
    flow_run_id = str(uuid4())
    _stuck_apply(backend_status="queued", operation_id=flow_run_id, requested_ago=requested_ago)

    reconcile_unsettled_applies(_prefect({flow_run_id: state} if state is not None else {}))

    assert _saved().backend_status == ("failed" if settled else "queued")
    assert _leases() == (0 if settled else 1)


def test_an_unreadable_prefect_settles_nothing_it_would_need_to_read(init_db: Any) -> None:
    _stuck_apply(backend_status="applying", operation_id=str(uuid4()), requested_ago=3600)

    def unreadable(_ids: Sequence[str]) -> Mapping[str, str | None]:
        raise RuntimeError("prefect down")

    assert reconcile_unsettled_applies(unreadable) == []
    assert _saved().backend_status == "applying"
    assert _leases() == 1


def test_a_retry_minted_after_the_read_is_never_touched(init_db: Any) -> None:
    """The fence on the token read keeps a newer attempt's status and lease."""
    old_run = str(uuid4())
    _stuck_apply(backend_status="queued", operation_id=old_run, requested_ago=3600)

    def retried_meanwhile(_ids: Sequence[str]) -> Mapping[str, str | None]:
        AgentBackendApplyLockDocument.get_collection().delete_many({})
        AgentCandidateCommitDocument.get_collection().update_one(
            {"commit_id": "commit-1"},
            {"$set": {"backend_status": "dispatching", "backend_dispatch_token": RETRY_ATTEMPT}},
        )
        assert (
            acquire_backend_apply_lock(
                project_id="project-1",
                chip_id="chip-1",
                session_id="session-1",
                commit_id="commit-1",
                token=RETRY_ATTEMPT,
            )
            is None
        )
        return {old_run: "CRASHED"}

    assert reconcile_unsettled_applies(retried_meanwhile) == []
    saved = _saved()
    assert saved.backend_status == "dispatching"
    assert saved.backend_dispatch_token == RETRY_ATTEMPT
    assert _leases() == 1


def test_a_lease_left_by_an_interrupted_release_is_freed_by_the_next_sweep(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first sweep fails the apply but its release breaks; the next one frees the chip."""
    import qdash.api.services.calibration_session.apply_reconciliation as reconciliation

    flow_run_id = str(uuid4())
    _stuck_apply(backend_status="applying", operation_id=flow_run_id, requested_ago=600)

    def broken_release(*_args: object) -> None:
        raise RuntimeError("connection reset")

    with monkeypatch.context() as patched:
        patched.setattr(reconciliation, "release_backend_apply_lock", broken_release)
        with pytest.raises(RuntimeError, match="connection reset"):
            reconcile_unsettled_applies(_prefect({flow_run_id: "CRASHED"}))
    assert _saved().backend_status == "failed"
    assert _leases() == 1

    reconcile_unsettled_applies(_prefect({flow_run_id: "CRASHED"}))

    assert _leases() == 0


def test_a_lease_of_an_unsettled_apply_is_never_released_as_orphaned(init_db: Any) -> None:
    from qdash.api.services.calibration_session.apply_reconciliation import (
        release_orphaned_reservations,
    )

    _stuck_apply(backend_status="applying", operation_id=str(uuid4()), requested_ago=0)

    assert release_orphaned_reservations() == []
    assert _leases() == 1
