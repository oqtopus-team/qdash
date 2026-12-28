"""Tests for finalize_executions_by_flow_run_id."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from qdash.common.plugins import clear_event_bus, get_event_bus
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.plugin_sdk import ExecutionCompletedEvent, PluginEvent
from qdash.repository.execution_finalizer import (
    fail_open_executions,
    finalize_executions_by_flow_run_id,
    mark_executions_cancelling_by_flow_run_id,
)
from qdash.repository.execution_lock import MongoExecutionLockRepository

PROJECT_ID = "proj-1"
FLOW_RUN_ID = "flow-run-1"


def _make_execution(
    *,
    status: str,
    execution_id: str = "exec-1",
    flow_run_id: str | None = FLOW_RUN_ID,
    project_id: str | None = PROJECT_ID,
) -> ExecutionHistoryDocument:
    """Create and save an ExecutionHistoryDocument fixture with the given status."""
    note = {"flow_run_id": flow_run_id} if flow_run_id is not None else {}
    doc = ExecutionHistoryDocument(
        project_id=project_id,
        username="tester",
        name="test-flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note=note,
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
    project_id: str | None = PROJECT_ID,
) -> TaskResultHistoryDocument:
    """Create and save a TaskResultHistoryDocument fixture with the given status."""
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


def _reload_execution(
    execution_id: str = "exec-1", project_id: str = PROJECT_ID
) -> ExecutionHistoryDocument | None:
    """Reload the execution document with the given execution_id from the database."""
    return ExecutionHistoryDocument.find_one(
        {"project_id": project_id, "execution_id": execution_id}
    ).run()


def _reload_task(task_id: str, project_id: str = PROJECT_ID) -> TaskResultHistoryDocument | None:
    """Reload the task document with the given task_id from the database."""
    return TaskResultHistoryDocument.find_one({"project_id": project_id, "task_id": task_id}).run()


def test_closes_running_execution_and_open_tasks(init_db) -> None:
    """A running execution matching flow_run_id is closed with its open tasks."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")
    _make_task(status="scheduled", task_id="task-scheduled")
    _make_task(status="pending", task_id="task-pending")
    _make_task(status="completed", task_id="task-completed")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
    )

    assert closed == ["exec-1"]
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"
    assert execution.end_at is not None
    assert execution.message == "boom"

    for task_id in ("task-running", "task-scheduled", "task-pending"):
        task = _reload_task(task_id)
        assert task is not None
        assert task.status == "failed"
        assert task.message == "boom"
        assert task.end_at is not None

    completed = _reload_task("task-completed")
    assert completed is not None
    assert completed.status == "completed"


def test_ignores_execution_from_different_project(init_db) -> None:
    """An execution with the same flow_run_id in a different project is untouched."""
    _make_execution(status="running", project_id="other-project")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
    )

    assert closed == []
    execution = _reload_execution(project_id="other-project")
    assert execution is not None
    assert execution.status == "running"


def test_ignores_execution_with_different_flow_run_id(init_db) -> None:
    """An execution with a different flow_run_id is untouched."""
    _make_execution(status="running", flow_run_id="other-flow-run")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
    )

    assert closed == []
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "running"


def test_ignores_already_terminal_execution(init_db) -> None:
    """A completed execution is not in the default from_statuses and is left alone."""
    _make_execution(status="completed")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
    )

    assert closed == []
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "completed"


def test_does_not_overwrite_execution_that_becomes_terminal_before_update(init_db) -> None:
    """A concurrent normal completion wins over a delayed finalizer."""
    _make_execution(status="running")
    original_find = ExecutionHistoryDocument.find
    find_calls = 0

    def racing_find(query):
        nonlocal find_calls
        find_calls += 1
        if find_calls == 2:
            ExecutionHistoryDocument.get_collection().update_one(
                {"project_id": PROJECT_ID, "execution_id": "exec-1"},
                {"$set": {"status": "completed"}},
            )
        return original_find(query)

    with patch.object(ExecutionHistoryDocument, "find", side_effect=racing_find):
        closed = finalize_executions_by_flow_run_id(
            project_id=PROJECT_ID,
            flow_run_id=FLOW_RUN_ID,
            status="failed",
            message="boom",
        )

    assert closed == []
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "completed"


def test_from_statuses_restricts_which_executions_close(init_db) -> None:
    """from_statuses=("scheduled",) only closes the scheduled execution."""
    _make_execution(status="scheduled", execution_id="exec-scheduled")
    _make_execution(status="running", execution_id="exec-running")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
        from_statuses=("scheduled",),
    )

    assert closed == ["exec-scheduled"]
    scheduled = _reload_execution(execution_id="exec-scheduled")
    running = _reload_execution(execution_id="exec-running")
    assert scheduled is not None
    assert scheduled.status == "failed"
    assert running is not None
    assert running.status == "running"


def test_close_tasks_false_leaves_tasks_untouched(init_db) -> None:
    """close_tasks=False still closes the execution but leaves its tasks alone."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
        close_tasks=False,
    )

    assert closed == ["exec-1"]
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"

    task = _reload_task("task-running")
    assert task is not None
    assert task.status == "running"


def test_release_lock_true_unlocks_unowned_project(init_db) -> None:
    """release_lock=True flips a locked-but-unowned ExecutionLockDocument to unlocked."""
    _make_execution(status="running")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True).save()

    finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
        release_lock=True,
    )

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is False
    assert lock.execution_id is None


def test_release_lock_owned_by_closed_execution_unlocks_project(init_db) -> None:
    """A lock owned by the execution being closed is released."""
    _make_execution(status="running", execution_id="exec-1")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-1").save()

    finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
        release_lock=True,
    )

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is False
    assert lock.execution_id is None


def test_release_lock_owned_by_other_execution_stays_locked(init_db) -> None:
    """A lock owned by a different, still-running execution is not released.

    Regression test for the finding where a delayed finalizer for one
    execution could clear the lock of a newer, unrelated execution that had
    since acquired it.
    """
    _make_execution(status="running", execution_id="exec-1")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-other").save()

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
        release_lock=True,
    )

    assert closed == ["exec-1"]
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True
    assert lock.execution_id == "exec-other"


def test_release_lock_does_not_clear_concurrently_reassigned_owner(init_db) -> None:
    """The conditional unlock leaves a lock reassigned immediately before the update intact."""
    _make_execution(status="running", execution_id="exec-1")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-1").save()
    collection = ExecutionLockDocument.get_collection()

    class RacingCollection:
        """Reassigns the lock right before the conditional unlock runs."""

        def update_one(self, query, update):
            if "$set" in update:
                collection.update_one(
                    {"project_id": PROJECT_ID},
                    {"$set": {"locked": True, "execution_id": "exec-new"}},
                )
            return collection.update_one(query, update)

    with patch.object(ExecutionLockDocument, "get_collection", return_value=RacingCollection()):
        closed = finalize_executions_by_flow_run_id(
            project_id=PROJECT_ID,
            flow_run_id=FLOW_RUN_ID,
            status="failed",
            message="boom",
            release_lock=True,
        )

    assert closed == ["exec-1"]
    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True
    assert lock.execution_id == "exec-new"


def test_release_lock_false_leaves_lock_untouched(init_db) -> None:
    """release_lock=False leaves an existing lock in place."""
    _make_execution(status="running")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True).save()

    finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
        release_lock=False,
    )

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True


def test_returns_empty_list_when_nothing_matches(init_db) -> None:
    """Returns [] when there is nothing to close."""
    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="boom",
    )

    assert closed == []


@pytest.mark.parametrize("has_running_step", [False, True])
@pytest.mark.parametrize("release_lock", [False, True])
def test_terminal_flow_releases_lock_owned_by_completed_first_step(
    init_db, has_running_step: bool, release_lock: bool
) -> None:
    """A crash between or during later steps preserves the completed first step."""
    _make_execution(status="completed", execution_id="exec-first")
    if has_running_step:
        _make_execution(status="running", execution_id="exec-second")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-first").save()

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="failed",
        message="Flow crashed",
        release_lock=release_lock,
    )

    assert closed == (["exec-second"] if has_running_step else [])
    first = _reload_execution("exec-first")
    assert first is not None
    assert first.status == "completed"
    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is not release_lock


def test_release_lock_swallows_a_release_failure(init_db) -> None:
    """A lock release failure is logged and swallowed, not raised."""
    _make_execution(status="running")

    with patch.object(
        MongoExecutionLockRepository, "release_claims", side_effect=RuntimeError("boom")
    ) as release:
        closed = finalize_executions_by_flow_run_id(
            project_id=PROJECT_ID,
            flow_run_id=FLOW_RUN_ID,
            status="failed",
            message="boom",
            release_lock=True,
        )

    release.assert_called_once()
    assert closed == ["exec-1"]
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "failed"


def test_finalizer_releases_cron_pipeline_before_first_step_history(init_db) -> None:
    owner = f"flow:{FLOW_RUN_ID}"
    assert MongoExecutionLockRepository().try_lock(PROJECT_ID, owner, "chip-1", ("mux:0",), False)
    assert MongoExecutionLockRepository().try_lock(PROJECT_ID, "other", "chip-2", (), True)
    assert (
        finalize_executions_by_flow_run_id(
            project_id=PROJECT_ID, flow_run_id=FLOW_RUN_ID, status="failed", message="crashed"
        )
        == []
    )
    doc = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert doc is not None
    assert [c.execution_id for c in doc.claims] == ["other"]


def test_finalizer_releases_original_owner_after_step_ids_change(init_db) -> None:
    _make_execution(status="completed", execution_id="first-step")
    _make_execution(status="running", execution_id="second-step")
    assert MongoExecutionLockRepository().try_lock(PROJECT_ID, "first-step", "chip-1", (), True)
    assert MongoExecutionLockRepository().try_lock(PROJECT_ID, "other", "chip-2", (), True)
    finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID, flow_run_id=FLOW_RUN_ID, status="cancelled", message="cancelled"
    )
    doc = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert doc is not None
    assert [c.execution_id for c in doc.claims] == ["other"]


def test_mark_cancelling_marks_running_and_scheduled_executions(init_db) -> None:
    """Both a running and a scheduled execution are marked cancelling."""
    _make_execution(status="running", execution_id="exec-running")
    _make_execution(status="scheduled", execution_id="exec-scheduled")

    marked = mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    assert marked == 2
    running = _reload_execution(execution_id="exec-running")
    scheduled = _reload_execution(execution_id="exec-scheduled")
    assert running is not None
    assert running.status == "cancelling"
    assert scheduled is not None
    assert scheduled.status == "cancelling"


def test_mark_cancelling_ignores_execution_from_different_project(init_db) -> None:
    """An execution with the same flow_run_id in a different project is untouched."""
    _make_execution(status="running", project_id="other-project")

    marked = mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    assert marked == 0
    execution = _reload_execution(project_id="other-project")
    assert execution is not None
    assert execution.status == "running"


def test_mark_cancelling_ignores_execution_with_different_flow_run_id(init_db) -> None:
    """An execution with a different flow_run_id is untouched."""
    _make_execution(status="running", flow_run_id="other-flow-run")

    marked = mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    assert marked == 0
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "running"


def test_mark_cancelling_ignores_already_terminal_execution(init_db) -> None:
    """A completed execution is not in the default from_statuses and is left alone."""
    _make_execution(status="completed")

    marked = mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    assert marked == 0
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "completed"


def test_mark_cancelling_skips_execution_that_becomes_terminal_before_update(init_db) -> None:
    """A run that reaches a terminal status between the scan and the update is left alone."""
    _make_execution(status="running")
    original_find = ExecutionHistoryDocument.find
    find_calls = 0

    def racing_find(query):
        nonlocal find_calls
        find_calls += 1
        if find_calls == 2:
            ExecutionHistoryDocument.get_collection().update_one(
                {"project_id": PROJECT_ID, "execution_id": "exec-1"},
                {"$set": {"status": "completed"}},
            )
        return original_find(query)

    with patch.object(ExecutionHistoryDocument, "find", side_effect=racing_find):
        marked = mark_executions_cancelling_by_flow_run_id(
            project_id=PROJECT_ID,
            flow_run_id=FLOW_RUN_ID,
        )

    assert marked == 0
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "completed"


def test_mark_cancelling_does_not_set_end_at(init_db) -> None:
    """Marking an execution cancelling is a non-terminal transition; end_at stays unset."""
    _make_execution(status="running")

    mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "cancelling"
    assert execution.end_at is None


def test_mark_cancelling_does_not_touch_task_statuses(init_db) -> None:
    """Marking an execution cancelling leaves its tasks untouched."""
    _make_execution(status="running")
    _make_task(status="running", task_id="task-running")

    mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    task = _reload_task("task-running")
    assert task is not None
    assert task.status == "running"


def test_mark_cancelling_does_not_release_lock(init_db) -> None:
    """Marking an execution cancelling leaves the execution lock in place."""
    _make_execution(status="running", execution_id="exec-1")
    ExecutionLockDocument(project_id=PROJECT_ID, locked=True, execution_id="exec-1").save()

    mark_executions_cancelling_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
    )

    lock = ExecutionLockDocument.find_one({"project_id": PROJECT_ID}).run()
    assert lock is not None
    assert lock.locked is True
    assert lock.execution_id == "exec-1"


def test_finalize_closes_cancelling_execution_as_cancelled(init_db) -> None:
    """A cancelling execution is closed as cancelled once Prefect's terminal state lands."""
    _make_execution(status="cancelling")

    closed = finalize_executions_by_flow_run_id(
        project_id=PROJECT_ID,
        flow_run_id=FLOW_RUN_ID,
        status="cancelled",
        message="Execution was cancelled",
    )

    assert closed == ["exec-1"]
    execution = _reload_execution()
    assert execution is not None
    assert execution.status == "cancelled"
    assert execution.end_at is not None


def test_fail_open_executions_fails_only_open_executions_and_their_open_tasks(init_db) -> None:
    _make_execution(status="running", execution_id="exec-open")
    _make_execution(status="completed", execution_id="exec-done")
    _make_task(status="running", task_id="t-open", execution_id="exec-open")
    _make_task(status="completed", task_id="t-done", execution_id="exec-open")
    _make_task(status="running", task_id="t-other", execution_id="exec-done")

    closed = fail_open_executions(
        project_id=PROJECT_ID,
        execution_ids=["exec-open", "exec-done"],
        open_statuses=("running", "scheduled"),
        message="forced",
    )

    assert closed == ["exec-open"]
    statuses = {
        doc.execution_id: (doc.status, doc.message)
        for doc in ExecutionHistoryDocument.find({"project_id": PROJECT_ID}).run()
    }
    assert statuses == {"exec-open": ("failed", "forced"), "exec-done": ("completed", "")}
    tasks = {
        doc.task_id: doc.status
        for doc in TaskResultHistoryDocument.find({"project_id": PROJECT_ID}).run()
    }
    assert tasks == {"t-open": "failed", "t-done": "completed", "t-other": "running"}


def test_fail_open_executions_ignores_other_projects(init_db) -> None:
    _make_execution(status="running", execution_id="exec-1", project_id="other")

    closed = fail_open_executions(
        project_id=PROJECT_ID,
        execution_ids=["exec-1"],
        open_statuses=("running",),
        message="forced",
    )

    assert closed == []


def test_each_closed_execution_emits_execution_completed(init_db) -> None:
    _make_execution(status="running", execution_id="exec-1")
    _make_execution(status="completed", execution_id="exec-2")
    received: list[PluginEvent] = []
    clear_event_bus()
    get_event_bus().register_hook("record", received.append, events=("execution.completed",))
    try:
        finalize_executions_by_flow_run_id(
            project_id=PROJECT_ID,
            flow_run_id=FLOW_RUN_ID,
            status="cancelled",
            message="Execution was cancelled",
        )
    finally:
        clear_event_bus()

    assert received == [
        ExecutionCompletedEvent(
            project_id=PROJECT_ID,
            chip_id="chip-1",
            execution_id="exec-1",
            username="tester",
            status="cancelled",
        )
    ]


def test_fail_open_executions_emits_execution_completed_for_each_closed_one(init_db) -> None:
    _make_execution(status="running", execution_id="exec-1")
    _make_execution(status="completed", execution_id="exec-2")
    received: list[PluginEvent] = []
    clear_event_bus()
    get_event_bus().register_hook("record", received.append, events=("execution.completed",))
    try:
        fail_open_executions(
            project_id=PROJECT_ID,
            execution_ids=["exec-1", "exec-2"],
            open_statuses=("running",),
            message="forced",
        )
    finally:
        clear_event_bus()

    assert received == [
        ExecutionCompletedEvent(
            project_id=PROJECT_ID,
            chip_id="chip-1",
            execution_id="exec-1",
            username="tester",
            status="failed",
        )
    ]
