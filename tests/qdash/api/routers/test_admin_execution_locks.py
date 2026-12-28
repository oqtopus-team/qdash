"""Tests for the admin execution-lock endpoints."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import httpx
import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository.execution_lock import MongoExecutionLockRepository

if TYPE_CHECKING:
    from collections.abc import Generator

FLOW_A = "11111111-1111-4111-8111-111111111111"
FLOW_B = "22222222-2222-4222-8222-222222222222"
PROJECT = "proj-locked"
ADMIN_HEADERS = {"Authorization": "Bearer admin-token"}
USER_HEADERS = {"Authorization": "Bearer regular-token"}
SERVICE = "qdash.api.services.admin_execution_lock_service"
FLOW_RUNS = "qdash.api.adapters.prefect.flow_runs"


def _user(username: str, token: str, role: SystemRole) -> None:
    UserDocument(
        username=username,
        hashed_password="hashed",
        access_token=token,
        disabled=False,
        system_role=role,
        system_info=SystemInfoModel(),
    ).insert()


@pytest.fixture
def users(init_db: object) -> None:
    _user("admin", "admin-token", SystemRole.ADMIN)
    _user("regularuser", "regular-token", SystemRole.USER)


def _execution(
    execution_id: str,
    *,
    status: str = "running",
    flow_run_id: str | None = None,
    project_id: str = PROJECT,
) -> None:
    ExecutionHistoryDocument(
        project_id=project_id,
        username="tester",
        name=f"flow-{execution_id}",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note={"flow_run_id": flow_run_id} if flow_run_id is not None else {},
        status=status,
        tags=[],
        chip_id="chip-1",
        start_at=datetime.now(tz=UTC) - timedelta(hours=1),
        message="",
        system_info=SystemInfoModel(),
    ).insert()


def _task(execution_id: str, task_id: str, status: str) -> None:
    TaskResultHistoryDocument(
        project_id=PROJECT,
        username="tester",
        task_id=task_id,
        name="CheckRabi",
        upstream_id="",
        status=status,
        message="",
        input_parameters={},
        output_parameters={},
        output_parameter_names=[],
        note={},
        figure_path=[],
        start_at=None,
        end_at=None,
        elapsed_time=None,
        task_type="qubit",
        system_info=SystemInfoModel(),
        execution_id=execution_id,
        tags=[],
        chip_id="chip-1",
    ).insert()


def _claim(execution_id: str, resources: tuple[str, ...] = ()) -> None:
    assert MongoExecutionLockRepository().try_lock(
        project_id=PROJECT,
        execution_id=execution_id,
        chip_id="chip-1",
        resources=resources,
        exclusive=not resources,
    )


def _lock() -> ExecutionLockDocument:
    doc = ExecutionLockDocument.find_one({"project_id": PROJECT}).run()
    assert doc is not None
    return doc


def _status(execution_id: str) -> str:
    doc = ExecutionHistoryDocument.find_one(
        {"project_id": PROJECT, "execution_id": execution_id}
    ).run()
    assert doc is not None
    return doc.status


def _task_status(task_id: str) -> str:
    doc = TaskResultHistoryDocument.find_one({"task_id": task_id}).run()
    assert doc is not None
    return doc.status


@contextmanager
def _prefect(
    states: dict[str, str], error: Exception | None = None
) -> Generator[MagicMock, None, None]:
    """Patch Prefect; ``states`` maps the flow runs it reports to their state type."""
    client = MagicMock()
    context = MagicMock()
    context.__enter__.return_value = client
    read = MagicMock(side_effect=error) if error is not None else MagicMock(return_value=states)
    with (
        patch(f"{SERVICE}.read_flow_run_states", read),
        patch(f"{FLOW_RUNS}.get_client", return_value=context),
    ):
        yield client


def _cancelled_ids(client: MagicMock) -> set[str]:
    return {str(call.kwargs["flow_run_id"]) for call in client.set_flow_run_state.call_args_list}


def test_list_shows_locked_projects_with_claims_and_open_executions(test_client, users):
    ProjectDocument(
        project_id=PROJECT, owner_user_id="u-admin", owner_username="admin", name="Locked lab"
    ).insert()
    _execution("exec-1", flow_run_id=FLOW_A)
    _execution("exec-done", status="completed")
    _claim("exec-1", ("Q00",))
    ExecutionLockDocument(project_id="proj-free", locked=False).insert()

    response = test_client.get("/admin/execution-locks", headers=ADMIN_HEADERS)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    lock = data["locks"][0]
    assert lock["project_id"] == PROJECT
    assert lock["project_name"] == "Locked lab"
    assert lock["locked"] is True
    assert [claim["execution_id"] for claim in lock["claims"]] == ["exec-1"]
    assert lock["claims"][0]["resources"] == ["Q00"]
    assert lock["claims"][0]["claimed_at"] is not None
    assert [item["execution_id"] for item in lock["open_executions"]] == ["exec-1"]
    assert lock["open_executions"][0]["flow_run_id"] == FLOW_A


def test_reconcile_releases_claims_of_ended_flow_runs(test_client, users):
    _execution("exec-1", flow_run_id=FLOW_A)
    _claim("exec-1")

    with patch(
        "qdash.api.services.execution.reconciliation.read_flow_run_states",
        return_value={FLOW_A: "FAILED"},
    ):
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/reconcile", headers=ADMIN_HEADERS
        )

    assert response.status_code == 200
    assert response.json() == {
        "project_id": PROJECT,
        "locked": False,
        "remaining_claim_count": 0,
    }
    assert _status("exec-1") == "failed"


def test_reconcile_unknown_project_is_not_found(test_client, users):
    response = test_client.post("/admin/execution-locks/nope/reconcile", headers=ADMIN_HEADERS)
    assert response.status_code == 404


def test_project_wide_force_release_cancels_fails_and_unlocks(test_client, users):
    _execution("exec-1", flow_run_id=FLOW_A)
    _execution("exec-2", status="scheduled", flow_run_id=FLOW_B)
    _execution("exec-noflow", status="cancelling")
    _task("exec-1", "task-running", "running")
    _task("exec-1", "task-done", "completed")
    _task("exec-noflow", "task-pending", "pending")
    _claim("exec-1", ("Q00",))
    _claim("exec-2", ("Q01",))

    with _prefect({FLOW_A: "RUNNING", FLOW_B: "COMPLETED"}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release", headers=ADMIN_HEADERS, json={}
        )

    assert response.status_code == 200
    data = response.json()
    assert data["released"] is True
    assert data["cancelled_flow_run_ids"] == [FLOW_A]
    assert data["closed_execution_ids"] == ["exec-1", "exec-2", "exec-noflow"]
    assert data["warnings"] == []
    assert _cancelled_ids(client) == {FLOW_A}
    assert client.set_flow_run_state.call_args.kwargs["force"] is True
    for execution_id in ("exec-1", "exec-2", "exec-noflow"):
        assert _status(execution_id) == "failed"
    assert _task_status("task-running") == "failed"
    assert _task_status("task-pending") == "failed"
    assert _task_status("task-done") == "completed"
    lock = _lock()
    assert (lock.locked, lock.execution_id, lock.claims) == (False, None, [])


def test_single_claim_release_keeps_other_claims(test_client, users):
    _execution("exec-1", flow_run_id=FLOW_A)
    _execution("exec-1b", status="scheduled", flow_run_id=FLOW_A)
    _execution("exec-2", flow_run_id=FLOW_B)
    _claim("exec-1", ("Q00",))
    _claim("exec-2", ("Q01",))

    with _prefect({FLOW_A: "RUNNING", FLOW_B: "RUNNING"}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release",
            headers=ADMIN_HEADERS,
            json={"execution_id": "exec-1"},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["released"] is True
    assert data["cancelled_flow_run_ids"] == [FLOW_A]
    assert data["closed_execution_ids"] == ["exec-1", "exec-1b"]
    assert _cancelled_ids(client) == {FLOW_A}
    assert _status("exec-2") == "running"
    lock = _lock()
    assert lock.locked is True
    assert [claim.execution_id for claim in lock.claims] == ["exec-2"]


def test_releasing_the_last_claim_unlocks(test_client, users):
    _execution("exec-noflow")
    _task("exec-noflow", "task-running", "running")
    _claim("exec-noflow")

    with _prefect({}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release",
            headers=ADMIN_HEADERS,
            json={"execution_id": "exec-noflow"},
        )

    assert response.status_code == 200
    assert response.json()["closed_execution_ids"] == ["exec-noflow"]
    client.set_flow_run_state.assert_not_called()
    assert _task_status("task-running") == "failed"
    lock = _lock()
    assert (lock.locked, lock.execution_id, lock.claims) == (False, None, [])


def test_flow_claim_release_cancels_the_reserved_flow_run(test_client, users):
    _claim(f"flow:{FLOW_A}")

    with _prefect({FLOW_A: "PENDING"}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release",
            headers=ADMIN_HEADERS,
            json={"execution_id": f"flow:{FLOW_A}"},
        )

    assert response.status_code == 200
    assert response.json()["cancelled_flow_run_ids"] == [FLOW_A]
    assert _cancelled_ids(client) == {FLOW_A}
    assert _lock().locked is False


def test_legacy_lock_without_claims_is_released(test_client, users):
    MongoExecutionLockRepository().lock(project_id=PROJECT, execution_id="exec-legacy")

    with _prefect({}):
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release",
            headers=ADMIN_HEADERS,
            json={"execution_id": "exec-legacy"},
        )

    assert response.status_code == 200
    assert response.json()["released"] is True
    lock = _lock()
    assert (lock.locked, lock.execution_id) == (False, None)


def test_force_release_survives_unreachable_prefect(test_client, users):
    _execution("exec-1", flow_run_id=FLOW_A)
    _task("exec-1", "task-running", "running")
    _claim("exec-1")

    with _prefect({}, error=httpx.ConnectError("connection refused")) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release", headers=ADMIN_HEADERS, json={}
        )

    assert response.status_code == 200
    data = response.json()
    assert data["released"] is True
    assert data["cancelled_flow_run_ids"] == []
    assert data["closed_execution_ids"] == ["exec-1"]
    assert len(data["warnings"]) == 1
    assert "Prefect could not be reached" in data["warnings"][0]
    client.set_flow_run_state.assert_not_called()
    assert _status("exec-1") == "failed"
    assert _task_status("task-running") == "failed"
    assert _lock().locked is False


def test_force_release_warns_on_flow_runs_prefect_does_not_report(test_client, users):
    _execution("exec-1", flow_run_id=FLOW_A)
    _claim("exec-1")

    with _prefect({}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release", headers=ADMIN_HEADERS, json={}
        )

    data = response.json()
    assert data["closed_execution_ids"] == ["exec-1"]
    assert data["warnings"] == [f"Prefect has no flow run {FLOW_A}; nothing to cancel"]
    client.set_flow_run_state.assert_not_called()
    assert _lock().locked is False


def test_force_release_warns_when_cancel_fails(test_client, users):
    _execution("exec-1", flow_run_id=FLOW_A)
    _claim("exec-1")

    with _prefect({FLOW_A: "RUNNING"}) as client:
        client.set_flow_run_state.side_effect = RuntimeError("boom")
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release", headers=ADMIN_HEADERS, json={}
        )

    data = response.json()
    assert data["cancelled_flow_run_ids"] == []
    assert "Could not cancel Prefect flow run" in data["warnings"][0]
    assert _status("exec-1") == "failed"
    assert _lock().locked is False


def test_single_release_cancels_the_flow_run_of_a_closed_claim_owner(test_client, users):
    _execution("step-1", status="completed", flow_run_id=FLOW_A)
    _claim("step-1")

    with _prefect({FLOW_A: "RUNNING"}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release",
            headers=ADMIN_HEADERS,
            json={"execution_id": "step-1"},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["cancelled_flow_run_ids"] == [FLOW_A]
    assert data["closed_execution_ids"] == []
    assert _cancelled_ids(client) == {FLOW_A}
    assert _status("step-1") == "completed"
    assert _lock().locked is False


def test_project_release_cancels_the_flow_run_of_a_closed_claim_owner(test_client, users):
    _execution("step-1", status="completed", flow_run_id=FLOW_A)
    _execution("exec-2", flow_run_id=FLOW_B)
    _claim("step-1", ("Q00",))
    _claim("exec-2", ("Q01",))

    with _prefect({FLOW_A: "RUNNING", FLOW_B: "RUNNING"}) as client:
        response = test_client.post(
            f"/admin/execution-locks/{PROJECT}/release", headers=ADMIN_HEADERS, json={}
        )

    assert response.status_code == 200
    data = response.json()
    assert data["cancelled_flow_run_ids"] == [FLOW_A, FLOW_B]
    assert data["closed_execution_ids"] == ["exec-2"]
    assert _cancelled_ids(client) == {FLOW_A, FLOW_B}
    assert _lock().locked is False


def test_release_of_unknown_owner_is_not_found(test_client, users):
    _claim("exec-1")

    response = test_client.post(
        f"/admin/execution-locks/{PROJECT}/release",
        headers=ADMIN_HEADERS,
        json={"execution_id": "exec-missing"},
    )

    assert response.status_code == 404
    assert _lock().locked is True


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/admin/execution-locks"),
        ("post", f"/admin/execution-locks/{PROJECT}/reconcile"),
        ("post", f"/admin/execution-locks/{PROJECT}/release"),
    ],
)
def test_non_admin_is_forbidden(test_client, users, method, path):
    _claim("exec-1")
    kwargs = {"json": {}} if method == "post" else {}

    response = getattr(test_client, method)(path, headers=USER_HEADERS, **kwargs)

    assert response.status_code == 403
    assert _lock().locked is True
