"""A run's step progress reads the tasks of all its steps in one query."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.api.services.execution.progress import RunProgressReader
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution_history import MongoExecutionHistoryRepository
from qdash.repository.execution_lock import MongoExecutionLockRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

PROJECT_ID = "proj-progress"
STEPS = ("coarse", "fine", "coherence")
PLAN = {
    "name": "three-steps",
    "steps": [
        {"index": index, "name": name, "step_id": name, "type": "OneQubit", "kind": "calibration"}
        for index, name in enumerate(STEPS, start=1)
    ],
}


def _seed() -> ExecutionHistoryDocument:
    first: ExecutionHistoryDocument | None = None
    for index, name in enumerate(STEPS, start=1):
        execution = ExecutionHistoryDocument(
            project_id=PROJECT_ID,
            username="tester",
            name="flow",
            execution_id=f"exec-{index}",
            calib_data_path="/tmp/calib",
            note={
                "flow_run_id": "flow-run-1",
                "pipeline": PLAN,
                "step_index": index,
                "step_name": name,
            },
            status="completed",
            tags=[],
            chip_id="chip-1",
            message="",
            system_info=SystemInfoModel(),
        )
        execution.save()
        first = first or execution
        for qid, status in enumerate(("completed", "failed", "running")[:index]):
            TaskResultHistoryDocument(
                project_id=PROJECT_ID,
                username="tester",
                task_id=f"{name}-{qid}",
                name="CheckRabi",
                qid=str(qid),
                upstream_id="",
                status=status,
                message="",
                input_parameters={},
                output_parameters={},
                output_parameter_names=[],
                note={},
                figure_path=[f"{name}-{qid}.png"],
                start_at=None,
                end_at=None,
                elapsed_time=None,
                task_type="qubit",
                system_info=SystemInfoModel(),
                execution_id=f"exec-{index}",
                tags=[],
                chip_id="chip-1",
            ).save()
    assert first is not None
    return first


@pytest.mark.usefixtures("init_db")
def test_every_steps_tasks_are_read_in_one_query(monkeypatch: pytest.MonkeyPatch) -> None:
    execution = _seed()
    record = MongoExecutionHistoryRepository().find_by_id(PROJECT_ID, execution.execution_id)
    assert record is not None
    queries: list[dict[str, Any]] = []
    find = TaskResultHistoryDocument.find

    def counting_find(*args: Any, **kwargs: Any) -> Any:
        queries.append(args[0])
        return find(*args, **kwargs)

    monkeypatch.setattr(TaskResultHistoryDocument, "find", counting_find)
    reader = RunProgressReader(
        MongoExecutionHistoryRepository(),
        MongoExecutionLockRepository(),
        MongoTaskResultHistoryRepository(),
    )

    progress = reader.progress(PROJECT_ID, record)

    assert queries == [
        {"project_id": PROJECT_ID, "execution_id": {"$in": ["exec-1", "exec-2", "exec-3"]}}
    ]
    assert progress is not None
    # Step i ran i tasks: completed, then failed, then running (which has not finished).
    assert [(s.task_total, s.task_finished, s.task_failed) for s in progress.steps] == [
        (1, 1, 0),
        (2, 2, 1),
        (3, 2, 1),
    ]
    assert progress.steps[2].figure_paths == ["coherence-0.png", "coherence-1.png"]


@pytest.mark.usefixtures("init_db")
def test_no_query_is_made_for_no_execution() -> None:
    repository = MongoTaskResultHistoryRepository()

    assert repository.list_progress_by_executions(project_id=PROJECT_ID, execution_ids=[]) == {}
    assert repository.list_progress_by_executions(
        project_id=PROJECT_ID, execution_ids=["none"]
    ) == {"none": []}
