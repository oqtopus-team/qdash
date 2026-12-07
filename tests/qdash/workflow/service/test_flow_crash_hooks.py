"""Tests for the Prefect terminal hooks in calib_service (Issues #1270 / #1111).

When a flow run ends via cancellation, failure, or an infrastructure crash,
Prefect fires the corresponding ``on_*`` hook registered on the ``@flow``
decorator. These hooks run in a *separate* process, so they cannot access
in-memory state -- instead they read ``flow_run.parameters`` and close any
executions/tasks left open in MongoDB directly, via
``qdash.repository.execution_finalizer.finalize_executions_by_flow_run_id``.

These tests exercise the hook functions directly against an in-memory
MongoDB (mongomock via the ``init_db`` fixture).
"""

from __future__ import annotations

import runpy
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution_lock import ExecutionLockDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.workflow.service.calib_service import (
    on_flow_cancellation,
    on_flow_cancellation_keep_lock,
    on_flow_crashed,
    on_flow_crashed_keep_lock,
    on_flow_failure,
    on_flow_failure_keep_lock,
)

PROJECT_ID = "proj-1270"
FLOW_RUN_ID = "flow-run-1270"


def _make_execution(
    *,
    status: str,
    execution_id: str = "exec-1",
    flow_run_id: str = FLOW_RUN_ID,
    project_id: str = PROJECT_ID,
) -> ExecutionHistoryDocument:
    """Create and save an ExecutionHistoryDocument with the given status."""
    doc = ExecutionHistoryDocument(
        project_id=project_id,
        username="tester",
        name="test-flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note={"flow_run_id": flow_run_id},
        status=status,
        tags=["test"],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    )
    doc.save()
    return doc


def _make_task(
    *,
    status: str,
    task_id: str,
    execution_id: str = "exec-1",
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
        chip_id="chip-1",
    )
    doc.save()
    return doc


def _fake_flow_run(
    *, flow_run_id: str = FLOW_RUN_ID, project_id: str | None = PROJECT_ID
) -> SimpleNamespace:
    """Build a stub Prefect flow run carrying the given id and project_id parameter."""
    parameters = {"project_id": project_id} if project_id is not None else {}
    return SimpleNamespace(id=flow_run_id, parameters=parameters)


def _reload_execution(
    execution_id: str = "exec-1", project_id: str = PROJECT_ID
) -> ExecutionHistoryDocument | None:
    """Fetch the execution history document matching the given project and execution id."""
    return cast(
        "ExecutionHistoryDocument | None",
        ExecutionHistoryDocument.find_one(
            {"project_id": project_id, "execution_id": execution_id}
        ).run(),
    )


def _reload_task(task_id: str, project_id: str = PROJECT_ID) -> TaskResultHistoryDocument | None:
    """Fetch the task result history document matching the given project and task id."""
    return cast(
        "TaskResultHistoryDocument | None",
        TaskResultHistoryDocument.find_one({"project_id": project_id, "task_id": task_id}).run(),
    )


def test_on_flow_crashed_closes_running_execution_and_open_tasks(init_db) -> None:
    """on_flow_crashed marks a running execution failed and closes its open tasks."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")
    _make_task(status="completed", task_id="task-completed")

    on_flow_crashed(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"
    assert execution.end_at is not None

    running = _reload_task("task-running")
    assert running is not None
    assert running.status == "failed"
    assert running.end_at is not None

    completed = _reload_task("task-completed")
    assert completed is not None
    assert completed.status == "completed"


def test_on_flow_crashed_keep_lock_closes_execution_without_releasing_lock(init_db) -> None:
    """on_flow_crashed_keep_lock closes the execution but leaves the project lock alone."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")
    _make_task(status="completed", task_id="task-completed")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-1").save()

    on_flow_crashed_keep_lock(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"
    assert execution.end_at is not None

    running = _reload_task("task-running")
    assert running is not None
    assert running.status == "failed"
    assert running.end_at is not None

    completed = _reload_task("task-completed")
    assert completed is not None
    assert completed.status == "completed"

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True


def test_on_flow_cancellation_keep_lock_closes_execution_without_releasing_lock(init_db) -> None:
    """on_flow_cancellation_keep_lock closes the execution but leaves the project lock alone."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")
    _make_task(status="completed", task_id="task-completed")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-1").save()

    on_flow_cancellation_keep_lock(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "cancelled"

    running = _reload_task("task-running")
    assert running is not None
    assert running.status == "cancelled"

    completed = _reload_task("task-completed")
    assert completed is not None
    assert completed.status == "completed"

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True


def test_on_flow_failure_keep_lock_closes_execution_without_releasing_lock(init_db) -> None:
    """on_flow_failure_keep_lock closes the execution but leaves the project lock alone."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")
    _make_task(status="completed", task_id="task-completed")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-1").save()

    on_flow_failure_keep_lock(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"

    running = _reload_task("task-running")
    assert running is not None
    assert running.status == "failed"

    completed = _reload_task("task-completed")
    assert completed is not None
    assert completed.status == "completed"

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True


def test_on_flow_cancellation_closes_execution_as_cancelled(init_db) -> None:
    """on_flow_cancellation marks a running execution cancelled."""
    _make_execution(status="running")

    on_flow_cancellation(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "cancelled"


def test_on_flow_failure_closes_execution_as_failed(init_db) -> None:
    """on_flow_failure marks a running execution failed."""
    _make_execution(status="running")

    on_flow_failure(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"


def test_on_flow_failure_preserves_prefect_failure_message(init_db) -> None:
    _make_execution(status="running")
    state = SimpleNamespace(
        message=(
            "Flow run encountered an exception: ValueError: "
            "mux_ids is required; select MUX targets before running this flow"
        )
    )

    on_flow_failure(None, _fake_flow_run(), state)

    execution = _reload_execution()
    assert execution is not None
    assert execution.message == state.message


def test_hook_without_project_id_uses_persisted_execution(init_db) -> None:
    """A flow with an auto-resolved project is finalized using its persisted history."""
    _make_execution(status="running")

    on_flow_crashed(None, _fake_flow_run(project_id=None), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"


def test_hook_leaves_terminal_execution_untouched(init_db) -> None:
    """An execution that already reached a terminal status is not reopened."""
    _make_execution(status="completed")

    on_flow_crashed(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "completed"


def test_hook_swallows_finalizer_errors(init_db) -> None:
    """The hook never raises, even if the finalizer call blows up."""
    _make_execution(status="running")

    with patch(
        "qdash.repository.execution_finalizer.finalize_executions_by_flow_run_id",
        side_effect=RuntimeError("boom"),
    ):
        on_flow_crashed(None, _fake_flow_run(), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "running"


@pytest.mark.parametrize(
    ("hook_name", "terminal_status"),
    [
        ("on_cancellation", "cancelled"),
        ("on_failure", "failed"),
        ("on_crashed", "failed"),
    ],
)
@pytest.mark.parametrize("concurrent_claim", [False, True])
@pytest.mark.parametrize("omitted_project", [False, True])
def test_single_task_terminal_hooks_release_preparing_reservation(
    init_db, hook_name, terminal_status, concurrent_claim, omitted_project
) -> None:
    """A task interrupted before initialization releases only its own API claim."""
    from qdash.workflow.service import single_task_flow

    registered = {}

    def capture_flow(**kwargs):
        """Capture the hooks registered by the real flow module."""
        registered.update(kwargs)
        return lambda fn: fn

    with patch("prefect.flow", capture_flow):
        runpy.run_path(single_task_flow.__file__)

    # The API reserved hardware, but CalibService construction never completed.
    _make_execution(status="scheduled")
    assert ExecutionLockDocument.try_lock(
        PROJECT_ID, execution_id="exec-1", chip_id="chip-1", resources=("S137R",), exclusive=False
    )
    if concurrent_claim:
        assert ExecutionLockDocument.try_lock(
            PROJECT_ID,
            execution_id="unrelated-execution",
            chip_id="chip-1",
            resources=("S121R",),
            exclusive=False,
        )

    for hook in registered[hook_name]:
        hook(None, _fake_flow_run(project_id=None if omitted_project else PROJECT_ID), None)

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == terminal_status
    assert execution.end_at is not None
    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is concurrent_claim
    assert [claim.execution_id for claim in lock.claims] == (
        ["unrelated-execution"] if concurrent_claim else []
    )


@pytest.mark.parametrize("projects", [[], [PROJECT_ID, "another-project"]])
def test_hook_without_project_id_skips_missing_or_ambiguous_history(init_db, projects) -> None:
    """A missing project parameter cannot make the hook guess an unrecorded or ambiguous owner."""
    for project_id in projects:
        _make_execution(status="running", project_id=project_id)
        ExecutionLockDocument(project_id=project_id, locked=True, execution_id="exec-1").save()

    on_flow_cancellation(None, _fake_flow_run(project_id=None), None)

    for project_id in projects:
        execution = _reload_execution(project_id=project_id)
        assert execution is not None
        assert execution.status == "running"
        assert ExecutionLockDocument.get_lock_status(project_id)
