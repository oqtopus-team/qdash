"""Tests for ExecutionService Prefect reconciliation of stuck executions."""

from __future__ import annotations

from datetime import UTC
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

import qdash.api.services.execution.reconciliation as reconciliation
from qdash.api.adapters.prefect import flow_runs as prefect_flow_runs
from qdash.api.services.execution import ExecutionService
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution_history import MongoExecutionHistoryRepository
from qdash.repository.execution_lock import MongoExecutionLockRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

PROJECT_ID = "proj-1"
CHIP_ID = "chip-1"


def _make_service() -> ExecutionService:
    """Create an ExecutionService backed by real Mongo repositories."""
    return ExecutionService(
        execution_history_repository=MongoExecutionHistoryRepository(),
        execution_lock_repository=MongoExecutionLockRepository(),
    )


def _list_executions_after_reconciliation() -> list[Any]:
    """Exercise reconciliation explicitly, then return the execution summaries."""
    service = _make_service()
    docs = ExecutionHistoryDocument.find({"project_id": PROJECT_ID, "chip_id": CHIP_ID}).run()
    service._reconcile_with_prefect(docs)
    return service.list_executions(project_id=PROJECT_ID, chip_id=CHIP_ID, skip=0, limit=20)


def _make_execution(
    *,
    execution_id: str,
    status: str,
    note: dict[str, Any] | None = None,
    project_id: str = PROJECT_ID,
    chip_id: str = CHIP_ID,
) -> ExecutionHistoryDocument:
    """Create and save an ExecutionHistoryDocument with the given status and note."""
    doc = ExecutionHistoryDocument(
        project_id=project_id,
        username="tester",
        name="test-flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note=note if note is not None else {},
        status=status,
        tags=["test"],
        chip_id=chip_id,
        message="",
        system_info=SystemInfoModel(),
    )
    doc.save()
    return doc


def _make_task(
    *,
    task_id: str,
    execution_id: str,
    status: str,
    project_id: str = PROJECT_ID,
) -> TaskResultHistoryDocument:
    """Create and save a TaskResultHistoryDocument with the given status."""
    doc = TaskResultHistoryDocument(
        project_id=project_id,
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
        tags=["test"],
        chip_id=CHIP_ID,
    )
    doc.save()
    return doc


def _reload_execution(
    execution_id: str, project_id: str = PROJECT_ID
) -> ExecutionHistoryDocument | None:
    """Reload an ExecutionHistoryDocument by execution_id from the database."""
    return ExecutionHistoryDocument.find_one(
        {"project_id": project_id, "execution_id": execution_id}
    ).run()


def _reload_task(task_id: str, project_id: str = PROJECT_ID) -> TaskResultHistoryDocument | None:
    """Reload a TaskResultHistoryDocument by task_id from the database."""
    return TaskResultHistoryDocument.find_one({"project_id": project_id, "task_id": task_id}).run()


def _make_run(flow_run_id: str, state_type: str | None) -> SimpleNamespace:
    """Build a fake Prefect flow run with the given id and optional state type."""
    state = (
        SimpleNamespace(type=SimpleNamespace(value=state_type))
        if state_type is not None and state_type != ""
        else None
    )
    return SimpleNamespace(id=UUID(flow_run_id), state=state)


class _FakeSyncClient:
    """A fake Prefect sync client that returns a fixed list of flow runs and logs."""

    def __init__(self, runs: list[SimpleNamespace], logs: list[str] | None = None) -> None:
        """Store the flow runs and log messages to return and initialize the call logs."""
        self._runs = runs
        self._logs = logs or []
        self.calls: list[dict[str, Any]] = []
        self.log_calls: list[dict[str, Any]] = []

    def read_flow_runs(self, **kwargs: Any) -> list[SimpleNamespace]:
        """Record the call kwargs and return the configured flow runs."""
        self.calls.append(kwargs)
        return self._runs

    def read_logs(self, **kwargs: Any) -> list[SimpleNamespace]:
        """Record the call kwargs and return the configured log messages."""
        self.log_calls.append(kwargs)
        return [SimpleNamespace(message=message) for message in self._logs]


class _RaisingSyncClient:
    """A fake Prefect sync client whose read_flow_runs always raises."""

    def read_flow_runs(self, **kwargs: Any) -> list[SimpleNamespace]:
        """Raise RuntimeError to simulate Prefect being unavailable."""
        raise RuntimeError("prefect unavailable")


class _FakeSyncClientContext:
    """A context manager that yields a fixed fake Prefect client."""

    def __init__(self, client: Any) -> None:
        """Store the client to yield on enter."""
        self._client = client

    def __enter__(self) -> Any:
        """Return the stored fake client."""
        return self._client

    def __exit__(self, *args: Any) -> None:
        """Exit the context without suppressing exceptions."""


def _make_get_client(client: Any, calls: list[dict[str, Any]]) -> Any:
    """Build a fake get_client callable that returns client wrapped in a context manager."""

    def _get_client(**kwargs: Any) -> _FakeSyncClientContext:
        """Record the call kwargs and return the fake client context manager."""
        calls.append(kwargs)
        return _FakeSyncClientContext(client)

    return _get_client


def test_list_executions_does_not_query_prefect(monkeypatch: Any, init_db: Any) -> None:
    """Listing history stays available without making a synchronous Prefect request."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})

    call_count: list[dict[str, Any]] = []
    monkeypatch.setattr(
        prefect_flow_runs, "get_client", _make_get_client(_RaisingSyncClient(), call_count)
    )

    executions = _make_service().list_executions(
        project_id=PROJECT_ID, chip_id=CHIP_ID, skip=0, limit=20
    )

    assert call_count == []
    assert executions[0].status == "running"


def test_list_executions_returns_only_the_small_note_keys(init_db: Any) -> None:
    """A list row leaves heavy note entries such as stage results to the detail."""
    flow_run_id = str(uuid4())
    note = {
        "flow_run_id": flow_run_id,
        "calibration_run_id": "run-1",
        "step_kind": "transform",
        "stage_results": {"stage": {"payload": "x" * 1000}},
    }
    _make_execution(execution_id="exec-1", status="completed", note=note)

    service = _make_service()
    rows = service._history_repo.list_by_chip(project_id=PROJECT_ID, chip_id=CHIP_ID)
    executions = service.list_executions(project_id=PROJECT_ID, chip_id=CHIP_ID)
    detail = service.get_execution(PROJECT_ID, "exec-1")

    small = {"flow_run_id": flow_run_id, "calibration_run_id": "run-1", "step_kind": "transform"}
    assert rows[0].note == small
    assert executions[0].note == small
    assert detail is not None
    assert detail.note == note


def test_list_executions_closes_running_execution_on_failed_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution with a FAILED flow run is closed and its running task fails."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "FAILED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    # One request reads the run states, a second reads the failed run's error logs.
    assert len(call_count) == 2
    for call in call_count:
        assert call["sync_client"] is True
        assert call["httpx_settings"] == {"timeout": reconciliation.RECONCILE_TIMEOUT_SECONDS}
    assert len(executions) == 1
    assert executions[0].status == "failed"

    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "failed"
    assert reloaded.end_at is not None

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "failed"


def test_list_executions_closes_running_execution_on_crashed_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution with a CRASHED flow run is closed and its running task fails."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "CRASHED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "failed"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "failed"

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "failed"


def test_list_executions_closes_running_execution_on_cancelled_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution with a CANCELLED flow run is closed and its running task cancels."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "CANCELLED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "cancelled"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "cancelled"

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "cancelled"


def test_list_executions_closes_cancelling_execution_on_cancelled_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A cancelling execution with a CANCELLED flow run is closed and its running task cancels."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="cancelling", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "CANCELLED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "cancelled"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "cancelled"

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "cancelled"


def test_list_executions_completes_scheduled_execution_without_closing_its_tasks(
    monkeypatch: Any, init_db: Any
) -> None:
    """A scheduled execution with a COMPLETED flow run completes without closing its task."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="scheduled", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "COMPLETED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "completed"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "completed"

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "running"


def test_list_executions_fails_running_execution_on_completed_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution whose flow run COMPLETED is marked failed along with its task."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "COMPLETED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "failed"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "failed"

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "failed"


def test_list_executions_fails_cancelling_execution_on_completed_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A cancelling execution whose flow run COMPLETED is marked failed along with its task."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="cancelling", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "COMPLETED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "failed"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "failed"

    task = _reload_task("task-1")
    assert task is not None
    assert task.status == "failed"


def test_list_executions_leaves_execution_untouched_when_flow_run_still_running(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution whose flow run is still RUNNING is left untouched."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "RUNNING")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert executions[0].status == "running"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "running"
    assert reloaded.end_at is None


def test_list_executions_leaves_execution_untouched_when_prefect_omits_flow_run(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution is left untouched when Prefect returns no matching flow run."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert len(call_count) == 1
    assert executions[0].status == "running"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "running"


def test_list_executions_skips_prefect_when_no_open_executions(
    monkeypatch: Any, init_db: Any
) -> None:
    """Prefect is not queried when no execution is running or scheduled."""
    _make_execution(execution_id="exec-1", status="completed", note={})

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    executions = _list_executions_after_reconciliation()

    assert call_count == []
    assert executions[0].status == "completed"


def test_list_executions_skips_executions_with_missing_or_invalid_flow_run_id(
    monkeypatch: Any, init_db: Any
) -> None:
    """Executions with a missing or invalid flow_run_id are skipped without querying Prefect."""
    _make_execution(execution_id="exec-missing-note", status="running", note={})
    _make_execution(
        execution_id="exec-bad-uuid", status="running", note={"flow_run_id": "not-a-uuid"}
    )

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    _list_executions_after_reconciliation()

    assert call_count == []
    missing_note = _reload_execution("exec-missing-note")
    bad_uuid = _reload_execution("exec-bad-uuid")
    assert missing_note is not None
    assert missing_note.status == "running"
    assert bad_uuid is not None
    assert bad_uuid.status == "running"


def test_list_executions_returns_unreconciled_summaries_when_prefect_raises(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running execution is left untouched when the Prefect client raises."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})

    call_count: list[dict[str, Any]] = []
    monkeypatch.setattr(
        prefect_flow_runs, "get_client", _make_get_client(_RaisingSyncClient(), call_count)
    )

    executions = _list_executions_after_reconciliation()

    assert len(call_count) == 1
    assert executions[0].status == "running"
    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "running"


def test_get_execution_reconciles_crashed_flow_run(monkeypatch: Any, init_db: Any) -> None:
    """get_execution reconciles a CRASHED flow run, marking the execution and task failed."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "CRASHED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-1")

    assert detail is not None
    assert detail.status == "failed"
    assert len(detail.task) == 1
    assert detail.task[0].status == "failed"

    reloaded = _reload_execution("exec-1")
    assert reloaded is not None
    assert reloaded.status == "failed"


def test_reconcile_skips_execution_without_project_id(monkeypatch: Any, init_db: Any) -> None:
    """_reconcile_with_prefect leaves an execution without a project_id untouched."""
    flow_run_id = str(uuid4())
    doc = _make_execution(
        execution_id="exec-1",
        status="running",
        note={"flow_run_id": flow_run_id},
        project_id="",
    )

    call_count: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "FAILED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, call_count))

    _make_service()._reconcile_with_prefect([doc])

    assert len(call_count) == 1
    assert doc.status == "running"
    assert doc.end_at is None

    reloaded = _reload_execution("exec-1", project_id="")
    assert reloaded is not None
    assert reloaded.status == "running"
    assert reloaded.end_at is None


def test_get_lock_status_includes_latest_execution_metadata() -> None:
    history_repository = MagicMock()
    history_repository.find_latest_by_project.return_value = SimpleNamespace(
        execution_id="exec-running",
        chip_id="chip-1",
        name="quick-run:CheckChevron",
        status="running",
    )
    lock_repository = MagicMock()
    lock_repository.get_lock_status.return_value = True
    service = ExecutionService(history_repository, lock_repository)

    result = service.get_lock_status("project-1")

    assert result.model_dump() == {
        "lock": True,
        "execution_id": "exec-running",
        "chip_id": "chip-1",
        "name": "quick-run:CheckChevron",
        "status": "running",
    }
    history_repository.find_latest_by_project.assert_called_once_with("project-1")


def test_get_lock_status_without_execution_returns_lock_only() -> None:
    history_repository = MagicMock()
    history_repository.find_latest_by_project.return_value = None
    lock_repository = MagicMock()
    lock_repository.get_lock_status.return_value = False
    service = ExecutionService(history_repository, lock_repository)

    result = service.get_lock_status("project-1")

    assert result.lock is False
    assert result.execution_id is None


def test_get_lock_status_releases_a_claimed_lock_whose_flow_run_crashed(
    monkeypatch: Any, init_db: Any
) -> None:
    """A lock claimed at dispatch is freed when its run died before the flow started."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="scheduled", note={"flow_run_id": flow_run_id})
    MongoExecutionLockRepository().try_lock(project_id=PROJECT_ID, execution_id="exec-1")

    calls: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "CRASHED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, calls))

    result = _make_service().get_lock_status(PROJECT_ID)

    assert len(client.calls) == 1
    assert len(client.log_calls) == 1
    assert result.lock is False
    assert result.status == "failed"
    assert MongoExecutionLockRepository().is_locked(PROJECT_ID) is False


def test_get_lock_status_keeps_the_lock_while_the_flow_run_is_still_scheduled(
    monkeypatch: Any, init_db: Any
) -> None:
    """A run that is merely queued keeps its claim; only terminal runs release it."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="scheduled", note={"flow_run_id": flow_run_id})
    MongoExecutionLockRepository().try_lock(project_id=PROJECT_ID, execution_id="exec-1")

    calls: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, "SCHEDULED")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, calls))

    result = _make_service().get_lock_status(PROJECT_ID)

    assert result.lock is True
    assert result.status == "scheduled"


def test_get_lock_status_keeps_a_running_owner_whose_flow_run_is_still_running(
    monkeypatch: Any, init_db: Any
) -> None:
    """A running owner is checked against Prefect and keeps its claim while its run runs."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": flow_run_id})
    MongoExecutionLockRepository().try_lock(project_id=PROJECT_ID, execution_id="exec-1")

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        prefect_flow_runs,
        "get_client",
        _make_get_client(_FakeSyncClient([_make_run(flow_run_id, "RUNNING")]), calls),
    )

    result = _make_service().get_lock_status(PROJECT_ID)

    assert len(calls) == 1
    assert result.lock is True
    assert result.status == "running"


def test_get_lock_status_keeps_the_lock_when_prefect_cannot_be_read(
    monkeypatch: Any, init_db: Any
) -> None:
    """An unreadable Prefect proves nothing, so a running owner keeps its claim."""
    _make_execution(execution_id="exec-1", status="running", note={"flow_run_id": str(uuid4())})
    MongoExecutionLockRepository().try_lock(project_id=PROJECT_ID, execution_id="exec-1")
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(_RaisingSyncClient(), []))

    result = _make_service().get_lock_status(PROJECT_ID)

    assert result.lock is True
    assert result.status == "running"


# ---------------------------------------------------------------------------
# Pipeline runs: one execution per calibration step, one flow run
# ---------------------------------------------------------------------------

PIPELINE_PLAN: dict[str, Any] = {
    "name": "coarse-then-coherence",
    "steps": [
        {"index": 1, "name": "one_qubit_check", "type": "OneQubit", "kind": "calibration"},
        {"index": 2, "name": "filter_by_status", "type": "FilterByStatus", "kind": "transform"},
        {"index": 3, "name": "coherence", "type": "OneQubit", "kind": "calibration"},
    ],
}


def _pipeline_note(flow_run_id: str, step_index: int) -> dict[str, Any]:
    return {
        "flow_run_id": flow_run_id,
        "pipeline": PIPELINE_PLAN,
        "step_index": step_index,
        "step_name": PIPELINE_PLAN["steps"][step_index - 1]["name"],
    }


def _stub_prefect_running(monkeypatch: Any, flow_run_id: str) -> None:
    client = _FakeSyncClient([_make_run(flow_run_id, "RUNNING")])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, []))


def test_get_execution_follows_a_pipeline_across_its_steps(monkeypatch: Any, init_db: Any) -> None:
    """Step 1 done, step 3 running: the pipeline is running and lists every step."""
    flow_run_id = str(uuid4())
    _stub_prefect_running(monkeypatch, flow_run_id)
    _make_execution(execution_id="exec-1", status="completed", note=_pipeline_note(flow_run_id, 1))
    _make_execution(execution_id="exec-2", status="running", note=_pipeline_note(flow_run_id, 3))
    done = _make_task(task_id="t1", execution_id="exec-1", status="completed")
    done.figure_path = ["exec-1/CheckRabi_0.png"]
    done.save()
    _make_task(task_id="t2", execution_id="exec-1", status="failed")
    _make_task(task_id="t3", execution_id="exec-2", status="running")

    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-1")

    assert detail is not None and detail.run_progress is not None
    pipeline = detail.run_progress
    assert pipeline.name == "coarse-then-coherence"
    assert pipeline.root_execution_id == "exec-1"
    assert pipeline.status == "running"
    # A run recorded before transforms had executions: its filter is not reported as pending.
    assert [s.status for s in pipeline.steps] == ["failed", "not_recorded", "running"]
    assert pipeline.steps[1].execution_id is None and pipeline.steps[1].transform is None
    first = pipeline.steps[0]
    assert (first.execution_id, first.task_total, first.task_finished, first.task_failed) == (
        "exec-1",
        2,
        2,
        1,
    )
    assert first.figure_paths == ["exec-1/CheckRabi_0.png"]
    assert pipeline.steps[2].execution_id == "exec-2"

    # The same view from the later step's execution.
    from_step = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-2")
    assert from_step is not None and from_step.run_progress is not None
    assert from_step.run_progress.root_execution_id == "exec-1"

    # A caller that shows no steps can leave them out; nothing else changes.
    alone = _make_service().get_execution(
        project_id=PROJECT_ID, execution_id="exec-2", include_run_progress=False
    )
    assert alone is not None
    assert alone.run_progress is None
    assert alone.model_dump(exclude={"run_progress"}) == from_step.model_dump(
        exclude={"run_progress"}
    )


def test_pipeline_between_steps_is_running_while_the_run_holds_the_lock(
    monkeypatch: Any, init_db: Any
) -> None:
    """Step 1 finished, step 3 not started: running if the lock is held by the run."""
    flow_run_id = str(uuid4())
    _stub_prefect_running(monkeypatch, flow_run_id)
    _make_execution(execution_id="exec-1", status="completed", note=_pipeline_note(flow_run_id, 1))
    service = _make_service()

    service._lock_repo.lock(project_id=PROJECT_ID, execution_id="exec-1")
    detail = service.get_execution(project_id=PROJECT_ID, execution_id="exec-1")
    assert detail is not None and detail.run_progress is not None
    assert detail.run_progress.status == "running"
    assert [s.status for s in detail.run_progress.steps] == ["completed", "not_recorded", "pending"]

    # Lock gone with steps still pending: the run died and never reached them.
    service._lock_repo.unlock(project_id=PROJECT_ID, execution_id="exec-1")
    detail = service.get_execution(project_id=PROJECT_ID, execution_id="exec-1")
    assert detail is not None and detail.run_progress is not None
    assert detail.run_progress.status == "failed"
    assert [s.status for s in detail.run_progress.steps] == ["completed", "not_recorded", "skipped"]


def test_pipeline_outcome_is_the_last_step_outcome(monkeypatch: Any, init_db: Any) -> None:
    flow_run_id = str(uuid4())
    _stub_prefect_running(monkeypatch, flow_run_id)
    _make_execution(execution_id="exec-1", status="completed", note=_pipeline_note(flow_run_id, 1))
    _make_execution(execution_id="exec-2", status="completed", note=_pipeline_note(flow_run_id, 3))
    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-2")
    assert detail is not None and detail.run_progress is not None
    assert detail.run_progress.status == "completed"

    _make_execution(execution_id="exec-9", status="failed", note=_pipeline_note(str(uuid4()), 1))
    failed = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-9")
    assert failed is not None and failed.run_progress is not None
    assert failed.run_progress.status == "failed"


RECORDING_PLAN: dict[str, Any] = {
    "name": "filter-twice-then-schedule",
    "records_transform_steps": True,
    "steps": [
        {
            "index": 1,
            "name": "check",
            "step_id": "check",
            "type": "OneQubit",
            "kind": "calibration",
        },
        {"index": 2, "name": "filter_by_status", "type": "FilterByStatus", "kind": "transform"},
        {"index": 3, "name": "filter_by_status", "type": "FilterByStatus", "kind": "transform"},
        {
            "index": 4,
            "name": "generate_cr_schedule",
            "type": "GenerateCRSchedule",
            "kind": "transform",
        },
        {
            "index": 5,
            "name": "two_qubit",
            "step_id": "two_qubit",
            "type": "TwoQubit",
            "kind": "calibration",
        },
    ],
}


def _recording_note(flow_run_id: str, index: int, **extra: Any) -> dict[str, Any]:
    entry = RECORDING_PLAN["steps"][index - 1]
    return {
        "flow_run_id": flow_run_id,
        "pipeline": RECORDING_PLAN,
        "step_index": index,
        "step_name": entry["name"],
        "step_kind": entry["kind"],
        **extra,
    }


def test_transform_steps_report_their_own_execution_and_outcome(
    monkeypatch: Any, init_db: Any
) -> None:
    """Repeated filters keep apart; a transform's status is its execution's, not its tasks'."""
    flow_run_id = str(uuid4())
    _stub_prefect_running(monkeypatch, flow_run_id)
    _make_execution(execution_id="exec-1", status="completed", note=_recording_note(flow_run_id, 1))
    _make_execution(
        execution_id="exec-2",
        status="completed",
        note=_recording_note(
            flow_run_id,
            2,
            transform_result={
                "kind": "filter",
                "input_qids": ["0", "1"],
                "output_qids": ["0"],
                "excluded": [{"target": "1", "reason": "step check failed"}],
                "criteria": "step check: status == success",
                "source_step": "check",
                "source_found": True,
            },
        ),
    )
    _make_execution(
        execution_id="exec-3",
        status="completed",
        note=_recording_note(
            flow_run_id,
            3,
            transform_result={"kind": "filter", "input_qids": ["0"], "output_qids": []},
        ),
    )
    _make_execution(
        execution_id="exec-4",
        status="failed",
        note=_recording_note(flow_run_id, 4),
    )

    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-2")

    assert detail is not None and detail.run_progress is not None
    steps = detail.run_progress.steps
    assert [s.key for s in steps] == [
        "check",
        "filter_by_status_2",
        "filter_by_status_3",
        "generate_cr_schedule",
        "two_qubit",
    ]
    assert [s.status for s in steps] == ["completed", "completed", "completed", "failed", "skipped"]
    assert [s.execution_id for s in steps] == ["exec-1", "exec-2", "exec-3", "exec-4", None]
    first_filter = steps[1].transform
    assert first_filter is not None and first_filter.output_qids == ["0"]
    assert [(e.target, e.reason) for e in first_filter.excluded] == [("1", "step check failed")]
    assert steps[2].transform is not None and steps[2].transform.output_qids == []
    # A failed transform without a recorded outcome is failed, not given a made-up one.
    assert steps[3].transform is None and steps[3].task_total == 0
    assert detail.run_progress.status == "failed"


def test_a_running_transform_is_running_and_later_steps_pending(
    monkeypatch: Any, init_db: Any
) -> None:
    flow_run_id = str(uuid4())
    _stub_prefect_running(monkeypatch, flow_run_id)
    _make_execution(execution_id="exec-1", status="completed", note=_recording_note(flow_run_id, 1))
    _make_execution(execution_id="exec-2", status="running", note=_recording_note(flow_run_id, 2))
    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-1")
    assert detail is not None and detail.run_progress is not None
    assert detail.run_progress.status == "running"
    assert [s.status for s in detail.run_progress.steps] == [
        "completed",
        "running",
        "pending",
        "pending",
        "pending",
    ]


def test_plain_executions_have_no_pipeline(init_db: Any) -> None:
    _make_execution(execution_id="exec-1", status="completed", note={"flow_run_id": str(uuid4())})
    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-1")
    assert detail is not None
    assert detail.run_progress is None


@pytest.mark.parametrize("prefect_state", ["CANCELLED", "CANCELLING", "RUNNING"])
def test_get_lock_status_reconciles_cancelling_execution(
    monkeypatch: Any, init_db: Any, prefect_state: str
) -> None:
    """Polling recovers a cancelled run, but retains claims until Prefect confirms termination."""
    flow_run_id = str(uuid4())
    _make_execution(execution_id="exec-1", status="cancelling", note={"flow_run_id": flow_run_id})
    _make_task(task_id="task-1", execution_id="exec-1", status="running")
    repo = MongoExecutionLockRepository()
    repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1")
    calls: list[dict[str, Any]] = []
    client = _FakeSyncClient([_make_run(flow_run_id, prefect_state)])
    monkeypatch.setattr(prefect_flow_runs, "get_client", _make_get_client(client, calls))

    result = _make_service().get_lock_status(PROJECT_ID)

    terminated = prefect_state == "CANCELLED"
    assert len(calls) == 1
    assert result.lock is (not terminated)
    assert result.status == ("cancelled" if terminated else "cancelling")
    execution = ExecutionHistoryDocument.find_one(
        {"project_id": PROJECT_ID, "execution_id": "exec-1"}
    ).run()
    assert execution is not None
    assert execution.status == result.status
    task = TaskResultHistoryDocument.find_one({"task_id": "task-1"}).run()
    assert task is not None
    assert task.status == ("cancelled" if terminated else "running")


@pytest.mark.parametrize("newer_status", ["running", "completed"])
def test_lock_poll_recovers_older_cancelling_claim(
    monkeypatch: Any, init_db: Any, newer_status: str
) -> None:
    """A newer execution cannot hide a stopped owner's outstanding hardware claim."""
    from datetime import datetime

    from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument

    old_run, new_run = str(uuid4()), str(uuid4())
    old = _make_execution(execution_id="older", status="cancelling", note={"flow_run_id": old_run})
    new = _make_execution(execution_id="newer", status=newer_status, note={"flow_run_id": new_run})
    old.start_at = datetime(2026, 10, 22, 1, tzinfo=UTC)
    old.save()
    new.start_at = datetime(2026, 10, 22, 2, tzinfo=UTC)
    new.save()
    repo = MongoExecutionLockRepository()
    assert repo.try_lock(PROJECT_ID, "older", CHIP_ID, ("module:ctrl:S137R",), False)
    assert repo.try_lock(PROJECT_ID, "newer", CHIP_ID, ("module:ctrl:S121R",), False)
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        prefect_flow_runs,
        "get_client",
        _make_get_client(
            _FakeSyncClient([_make_run(old_run, "CANCELLED"), _make_run(new_run, "RUNNING")]),
            calls,
        ),
    )

    result = _make_service().get_lock_status(PROJECT_ID)

    assert result.execution_id == "newer"
    assert result.status == newer_status
    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked
    assert [claim.execution_id for claim in lock.claims] == ["newer"]
    recovered = _make_service().get_execution(PROJECT_ID, "older")
    assert recovered is not None
    assert recovered.status == "cancelled"


def test_get_execution_returns_task_warnings_and_defaults_legacy_rows(init_db: Any) -> None:
    """Execution detail tasks carry their warnings; rows written before warnings read as []."""
    from qdash.plugin_sdk import TaskWarning

    _make_execution(execution_id="exec-warn", status="completed")
    flagged = _make_task(task_id="task-flagged", execution_id="exec-warn", status="completed")
    flagged.warnings = [TaskWarning(code="low_quality_level", message="Peak SNR is weak")]
    flagged.save()
    _make_task(task_id="task-legacy", execution_id="exec-warn", status="completed")
    TaskResultHistoryDocument.get_collection().update_one(
        {"project_id": PROJECT_ID, "task_id": "task-legacy"}, {"$unset": {"warnings": ""}}
    )

    detail = _make_service().get_execution(project_id=PROJECT_ID, execution_id="exec-warn")

    assert detail is not None
    tasks = {task.task_id: task for task in detail.task}
    assert tasks["task-legacy"].warnings == []
    assert [w.model_dump() for w in tasks["task-flagged"].warnings] == [
        {"code": "low_quality_level", "message": "Peak SNR is weak"}
    ]
    payload = detail.model_dump(mode="json")
    flagged_payload = next(t for t in payload["task"] if t["task_id"] == "task-flagged")
    assert flagged_payload["warnings"] == [
        {"code": "low_quality_level", "message": "Peak SNR is weak"}
    ]


def test_get_execution_reads_tasks_through_the_injected_repository(init_db: Any) -> None:
    """Execution detail tasks come from the task result repository the service was given."""
    _make_execution(execution_id="exec-injected", status="completed")
    stored = _make_task(task_id="task-injected", execution_id="exec-injected", status="completed")
    task_results = MagicMock(spec=MongoTaskResultHistoryRepository)
    task_results.list_by_execution.return_value = [stored]
    service = ExecutionService(
        execution_history_repository=MongoExecutionHistoryRepository(),
        execution_lock_repository=MongoExecutionLockRepository(),
        task_result_history_repository=task_results,
    )

    detail = service.get_execution(project_id=PROJECT_ID, execution_id="exec-injected")

    assert detail is not None
    assert [task.task_id for task in detail.task] == ["task-injected"]
    task_results.list_by_execution.assert_called_once_with(
        project_id=PROJECT_ID, execution_id="exec-injected"
    )
