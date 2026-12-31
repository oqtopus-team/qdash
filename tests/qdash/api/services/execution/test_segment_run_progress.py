"""A run's progress when the workflow engine ran several of its steps in one Execution.

The engine runs consecutive steps as one segment, in one Execution whose ``note.segment``
(``note.v2_segment`` in Executions recorded before it was renamed) lists their keys; each
task result names its step in ``invocation.step_id``. Progress expands such an Execution to
each of its steps. A V1 run, one Execution per step, reads as before.
"""

from __future__ import annotations

from typing import Any

import pytest

from qdash.api.services.execution.progress import RunProgressReader
from qdash.datamodel.step_record import PLAN_RECORDS_TRANSFORMS
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution_history import MongoExecutionHistoryRepository
from qdash.repository.execution_lock import MongoExecutionLockRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

pytestmark = pytest.mark.usefixtures("init_db")

PROJECT_ID = "proj-segment-progress"
FLOW_RUN_ID = "flow-run-segments"
PLAN = {
    "name": "v2-run",
    PLAN_RECORDS_TRANSFORMS: True,
    "steps": [
        {"index": 1, "name": "freq", "step_id": "freq", "type": "OneQubit", "kind": "calibration"},
        {"index": 2, "name": "amp", "step_id": "amp", "type": "OneQubit", "kind": "calibration"},
        {"index": 3, "name": "filter_by_status", "type": "FilterByStatus", "kind": "transform"},
        {"index": 4, "name": "cr", "step_id": "cr", "type": "TwoQubit", "kind": "calibration"},
    ],
}


def _execution(
    execution_id: str,
    index: int,
    status: str,
    *,
    segment: list[str] | None = None,
    segment_key: str = "segment",
    extra_note: dict[str, Any] | None = None,
    **note: Any,
) -> None:
    ExecutionHistoryDocument(
        project_id=PROJECT_ID,
        username="tester",
        name="v2-run",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note={
            "flow_run_id": FLOW_RUN_ID,
            "pipeline": PLAN,
            "step_index": index,
            **(
                {segment_key: {"segment_id": execution_id, "step_keys": segment}}
                if segment is not None
                else {}
            ),
            **note,
            **(extra_note or {}),
        },
        status=status,
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    ).save()


def _task(execution_id: str, step_id: str | None, qid: str, status: str) -> None:
    invocation = {"step_id": step_id, "call_id": "c"} if step_id is not None else None
    TaskResultHistoryDocument(
        project_id=PROJECT_ID,
        username="tester",
        task_id=f"{execution_id}-{step_id}-{qid}",
        name="CheckRabi",
        qid=qid,
        upstream_id="",
        status=status,
        message="",
        input_parameters={},
        output_parameters={},
        output_parameter_names=[],
        note={},
        figure_path=[f"{step_id}-{qid}.png"],
        start_at=None,
        end_at=None,
        elapsed_time=None,
        task_type="qubit",
        system_info=SystemInfoModel(),
        execution_id=execution_id,
        tags=[],
        chip_id="chip-1",
        invocation=invocation,
    ).save()


def _progress(execution_id: str = "seg-1") -> Any:
    record = MongoExecutionHistoryRepository().find_by_id(PROJECT_ID, execution_id)
    assert record is not None
    reader = RunProgressReader(
        MongoExecutionHistoryRepository(),
        MongoExecutionLockRepository(),
        MongoTaskResultHistoryRepository(),
    )
    progress = reader.progress(PROJECT_ID, record)
    assert progress is not None
    return progress


def _rows(progress: Any) -> list[tuple[str, str, str | None, int, int, int]]:
    return [
        (s.key, s.status, s.execution_id, s.task_total, s.task_finished, s.task_failed)
        for s in progress.steps
    ]


def _segments(
    seg1: str,
    seg2: str | None,
    filter_status: str | None = "completed",
    *,
    segment_key: str = "segment",
) -> None:
    _execution("seg-1", 1, seg1, segment=["freq", "amp"], segment_key=segment_key)
    if filter_status is not None:
        _execution(
            "filter",
            3,
            filter_status,
            step_kind="transform",
            transform_result={"kind": "transform", "input_qids": ["0", "1"]},
        )
    if seg2 is not None:
        _execution("seg-2", 4, seg2, segment=["cr"], segment_key=segment_key)


@pytest.mark.parametrize("segment_key", ["segment", "v2_segment"], ids=["current", "legacy"])
def test_a_completed_multi_segment_run_completes_every_step(segment_key: str) -> None:
    _segments("completed", "completed", segment_key=segment_key)
    for qid in ("0", "1"):
        _task("seg-1", "freq", qid, "completed")
        _task("seg-1", "amp", qid, "completed")
    _task("seg-2", "cr", "0-1", "completed")

    progress = _progress()

    assert progress.status == "completed"
    assert _rows(progress) == [
        ("freq", "completed", "seg-1", 2, 2, 0),
        ("amp", "completed", "seg-1", 2, 2, 0),
        ("filter_by_status", "completed", "filter", 0, 0, 0),
        ("cr", "completed", "seg-2", 1, 1, 0),
    ]
    assert progress.steps[1].figure_paths == ["amp-0.png", "amp-1.png"]
    assert progress.root_execution_id == "seg-1"


def test_a_note_named_segment_that_is_no_segment_never_hides_a_legacy_one() -> None:
    # A lab's own note under ``segment`` beside a segment recorded under its legacy key.
    lab_note = {"segment": "lab-A"}
    _execution(
        "seg-1",
        1,
        "completed",
        segment=["freq", "amp"],
        segment_key="v2_segment",
        extra_note=lab_note,
    )
    _execution(
        "filter",
        3,
        "completed",
        step_kind="transform",
        transform_result={"kind": "transform", "input_qids": ["0", "1"]},
    )
    _execution(
        "seg-2", 4, "completed", segment=["cr"], segment_key="v2_segment", extra_note=lab_note
    )
    for qid in ("0", "1"):
        _task("seg-1", "freq", qid, "completed")
        _task("seg-1", "amp", qid, "completed")
    _task("seg-2", "cr", "0-1", "completed")

    progress = _progress()

    assert progress.status == "completed"
    assert _rows(progress) == [
        ("freq", "completed", "seg-1", 2, 2, 0),
        ("amp", "completed", "seg-1", 2, 2, 0),
        ("filter_by_status", "completed", "filter", 0, 0, 0),
        ("cr", "completed", "seg-2", 1, 1, 0),
    ]


def test_a_running_segment_shows_its_started_steps_running() -> None:
    _segments("running", None, filter_status=None)
    _task("seg-1", "freq", "0", "completed")
    _task("seg-1", "freq", "1", "running")

    progress = _progress()

    assert progress.status == "running"
    assert [(key, status) for key, status, *_ in _rows(progress)] == [
        ("freq", "running"),
        ("amp", "pending"),
        ("filter_by_status", "pending"),
        ("cr", "pending"),
    ]
    assert _rows(progress)[0][3:] == (2, 1, 0)


def test_failed_tasks_in_a_completed_segment_count_on_their_own_step() -> None:
    _segments("completed", "completed")
    _task("seg-1", "freq", "0", "completed")
    _task("seg-1", "freq", "1", "failed")
    _task("seg-1", "amp", "0", "completed")
    _task("seg-2", "cr", "0-1", "completed")

    progress = _progress()

    assert progress.status == "completed"
    assert _rows(progress)[:2] == [
        ("freq", "completed", "seg-1", 2, 2, 1),
        ("amp", "completed", "seg-1", 1, 1, 0),
    ]


def test_a_failed_segment_fails_its_started_steps_and_skips_the_rest() -> None:
    _segments("failed", None, filter_status=None)
    _task("seg-1", "freq", "0", "completed")
    _task("seg-1", "freq", "1", "failed")

    progress = _progress()

    assert progress.status == "failed"
    assert [(key, status) for key, status, *_ in _rows(progress)] == [
        ("freq", "failed"),
        ("amp", "skipped"),
        ("filter_by_status", "skipped"),
        ("cr", "skipped"),
    ]


def test_a_segment_step_without_targets_completes_with_its_segment() -> None:
    _segments("completed", "completed")
    _task("seg-1", "freq", "0", "completed")
    _task("seg-2", "cr", "0-1", "completed")

    progress = _progress("seg-2")

    assert progress.status == "completed"
    assert _rows(progress)[1] == ("amp", "completed", "seg-1", 0, 0, 0)


def test_a_v1_run_keeps_one_step_per_execution() -> None:
    for index, key in ((1, "freq"), (2, "amp"), (4, "cr")):
        _execution(f"v1-{key}", index, "completed")
    _execution(
        "filter",
        3,
        "completed",
        step_kind="transform",
        transform_result={"kind": "transform", "input_qids": ["0"]},
    )
    # A V1 Execution counts every task it holds, whatever its invocation names.
    _task("v1-freq", "freq", "0", "completed")
    _task("v1-freq", None, "1", "failed")
    _task("v1-amp", "other", "0", "completed")

    progress = _progress("v1-freq")

    assert progress.status == "completed"
    assert _rows(progress) == [
        ("freq", "completed", "v1-freq", 2, 2, 1),
        ("amp", "completed", "v1-amp", 1, 1, 0),
        ("filter_by_status", "completed", "filter", 0, 0, 0),
        ("cr", "completed", "v1-cr", 0, 0, 0),
    ]
