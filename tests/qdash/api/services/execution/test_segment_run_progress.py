"""A run's progress when the workflow engine ran several of its steps in one Execution.

The engine runs consecutive steps as one segment, in one Execution whose ``note.segment``
(``note.v2_segment`` in Executions recorded before it was renamed) lists their keys; each
task result names its step in ``invocation.step_id``. Progress expands such an Execution to
each of its steps. A V1 run, one Execution per step, reads as before.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
    # Filters recorded before spec version 4 ran as transforms, each in its own Execution.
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
    chip_id: str = "chip-1",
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
        chip_id=chip_id,
        message="",
        system_info=SystemInfoModel(),
    ).save()


def _task(
    execution_id: str,
    step_id: str | None,
    qid: str,
    status: str,
    *,
    call_id: str = "c",
    attempt: int = 1,
) -> None:
    invocation = {"step_id": step_id, "call_id": call_id} if step_id is not None else None
    TaskResultHistoryDocument(
        project_id=PROJECT_ID,
        username="tester",
        task_id=f"{execution_id}-{step_id}-{call_id}-{qid}-{attempt}",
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
        start_at=datetime(2026, 11, 1, tzinfo=UTC) + timedelta(minutes=attempt),
        end_at=None,
        elapsed_time=None,
        task_type="qubit",
        system_info=SystemInfoModel(),
        execution_id=execution_id,
        tags=[],
        chip_id="chip-1",
        invocation=invocation,
    ).save()


def _progress(execution_id: str = "seg-1", **kwargs: Any) -> Any:
    record = MongoExecutionHistoryRepository().find_by_id(PROJECT_ID, execution_id)
    assert record is not None
    reader = RunProgressReader(
        MongoExecutionHistoryRepository(),
        MongoExecutionLockRepository(),
        MongoTaskResultHistoryRepository(),
    )
    progress = reader.progress(PROJECT_ID, record, **kwargs)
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
        ("freq", "failed", "seg-1", 2, 2, 1),
        ("amp", "completed", "seg-1", 1, 1, 0),
    ]


def test_a_failed_segment_fails_the_step_that_failed_and_skips_the_rest() -> None:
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


def test_a_segment_step_that_ran_no_task_was_skipped() -> None:
    _segments("completed", "completed")
    _task("seg-1", "freq", "0", "completed")
    _task("seg-2", "cr", "0-1", "completed")

    progress = _progress("seg-2")

    assert progress.status == "completed"
    assert _rows(progress)[1] == ("amp", "skipped", "seg-1", 0, 0, 0)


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
        ("freq", "failed", "v1-freq", 2, 2, 1),
        ("amp", "completed", "v1-amp", 1, 1, 0),
        ("filter_by_status", "completed", "filter", 0, 0, 0),
        ("cr", "completed", "v1-cr", 0, 0, 0),
    ]


THREE_STEPS = {
    "name": "v2-run",
    PLAN_RECORDS_TRANSFORMS: True,
    "steps": [
        {"index": i, "name": key, "step_id": key, "type": "OneQubit", "kind": "calibration"}
        for i, key in enumerate(("rabi", "ramsey", "drag"), start=1)
    ],
}


def _three_steps(status: str) -> None:
    _execution(
        "seg-1", 1, status, segment=["rabi", "ramsey", "drag"], extra_note={"pipeline": THREE_STEPS}
    )


def _step_counts(progress: Any) -> dict[str, tuple[Any, ...]]:
    return {
        s.key: (
            s.status,
            s.task_total,
            s.task_completed,
            s.task_failed,
            s.task_running,
            s.task_skipped,
            s.task_cancelled,
        )
        for s in progress.steps
    }


FILTERED = {
    "name": "filtered-run",
    PLAN_RECORDS_TRANSFORMS: True,
    "steps": [
        {"index": 1, "name": "rabi", "step_id": "rabi", "type": "OneQubit", "kind": "calibration"},
        {"index": 2, "name": "filter_by_status", "type": "FilterByStatus", "kind": "filter"},
        {"index": 3, "name": "barrier", "type": "Barrier", "kind": "barrier"},
        {"index": 4, "name": "t1", "step_id": "t1", "type": "OneQubit", "kind": "calibration"},
    ],
}
DECIDED = {
    "condition": "status",
    "source_step": "rabi",
    "input_qids": ["0", "1"],
    "eligible_qids": ["0"],
    "excluded": [{"target": "1", "reason": "rabi:CheckRabi@1 failed"}],
}


def _filtered(status: str, **note: Any) -> None:
    keys = ["rabi", "filter_by_status", "barrier", "t1"]
    _execution("seg-1", 1, status, segment=keys, extra_note={"pipeline": FILTERED, **note})


def test_a_filter_reports_its_decisions_and_a_barrier_that_it_was_passed() -> None:
    _filtered("completed", filter_results={"filter_by_status": DECIDED})
    _task("seg-1", "rabi", "0", "completed")
    _task("seg-1", "rabi", "1", "failed")
    _task("seg-1", "t1", "0", "completed")

    progress = _progress()

    assert _rows(progress) == [
        ("rabi", "failed", "seg-1", 2, 2, 1),
        ("filter_by_status", "completed", "seg-1", 0, 0, 0),
        ("barrier", "completed", "seg-1", 0, 0, 0),
        ("t1", "completed", "seg-1", 1, 1, 0),
    ]
    _, decided, barrier, _ = progress.steps
    assert decided.filter_result.model_dump() == {
        "input_count": 2,
        "eligible_count": 1,
        "excluded_count": 1,
        "pending_count": 0,
        "excluded": DECIDED["excluded"],
    }
    assert (decided.transform, barrier.filter_result) == (None, None)


def test_a_filter_and_a_barrier_of_an_open_segment_follow_the_step_before() -> None:
    _filtered("running")
    assert [s.status for s in _progress().steps] == ["pending"] * 4

    _task("seg-1", "rabi", "0", "completed")
    assert [s.status for s in _progress().steps] == ["running", "running", "running", "pending"]


def _around_a_barrier(
    status: str, last: str, decided: dict[str, Any] | None = None
) -> dict[str, str]:
    """Each step's status in a segment whose barrier follows a step left without a pair to
    run, and comes before ``last``: a step named ``t1``, or a filter that ``decided``."""
    types = {"rabi": "OneQubit", "cr": "TwoQubit", "barrier": "Barrier", "t1": "OneQubit"}
    kinds = {"OneQubit": "calibration", "TwoQubit": "calibration", "Barrier": "barrier"}
    steps = [
        {
            "index": index,
            "name": key,
            "step_id": key,
            "type": types.get(key, "FilterByStatus"),
            "kind": kinds.get(types.get(key, ""), "filter"),
        }
        for index, key in enumerate(("rabi", "filter", "cr", "barrier", last), start=1)
    ]
    keys = [str(step["step_id"]) for step in steps]
    note = {
        "pipeline": {**PLAN, "steps": steps},
        "filter_results": {"filter": DECIDED, **({last: decided} if decided is not None else {})},
    }
    _execution("seg-1", 1, status, segment=keys, extra_note=note)
    _task("seg-1", "rabi", "0", "completed")
    _task("seg-1", "rabi", "1", "failed")
    if last == "t1":
        _task("seg-1", "t1", "0", "completed")
    return {step.key: step.status for step in _progress().steps}


def test_a_barrier_after_a_step_left_without_a_target_was_passed_all_the_same() -> None:
    assert _around_a_barrier("completed", "t1") == {
        "rabi": "failed",
        "filter": "completed",
        "cr": "skipped",
        "barrier": "completed",
        "t1": "completed",
    }


@pytest.mark.parametrize(
    ("status", "after", "expected"),
    [
        ("completed", {"eligible_qids": ["0"]}, "completed"),
        ("completed", {"excluded": [{"target": "0", "reason": "no result"}]}, "completed"),
        ("cancelled", {"pending_qids": ["0"]}, "skipped"),
        ("failed", {"pending_qids": ["0"]}, "skipped"),
        ("cancelled", None, "skipped"),
    ],
)
def test_a_barrier_was_passed_once_a_filter_after_it_decided(
    status: str, after: dict[str, Any] | None, expected: str
) -> None:
    record = {"condition": "status", "source_step": "rabi", "input_qids": ["0"]}
    decided = {**record, **after} if after is not None else None

    statuses = _around_a_barrier(status, "last", decided)

    assert (statuses["cr"], statuses["barrier"]) == ("skipped", expected)


def test_a_run_ends_though_no_execution_names_its_last_barrier() -> None:
    steps = [
        {"index": 1, "name": "configure_all_1", "type": "ConfigureAll", "kind": "calibration"},
        {"index": 2, "name": "barrier", "type": "Barrier", "kind": "barrier"},
    ]
    _execution("configure", 1, "completed", extra_note={"pipeline": {**PLAN, "steps": steps}})

    progress = _progress("configure")

    assert progress.status == "completed"
    assert [(s.status, s.execution_id) for s in progress.steps] == [
        ("completed", "configure"),
        ("completed", None),
    ]


def test_steps_running_at_once_in_a_segment_each_count_their_own_tasks() -> None:
    _three_steps("running")
    for qid, status in (("0", "completed"), ("1", "completed"), ("2", "failed")):
        _task("seg-1", "rabi", qid, status)
    _task("seg-1", "ramsey", "0", "running")
    _task("seg-1", "ramsey", "1", "completed")
    _task("seg-1", "drag", "1", "running")

    # Every Rabi task ended, but the open segment may still bring it another target.
    assert _step_counts(_progress()) == {
        "rabi": ("running", 3, 2, 1, 0, 0, 0),
        "ramsey": ("running", 2, 1, 0, 1, 0, 0),
        "drag": ("running", 1, 0, 0, 1, 0, 0),
    }


def test_a_step_keeps_its_own_outcome_when_another_fails_the_segment() -> None:
    _three_steps("failed")
    for qid in ("0", "1"):
        _task("seg-1", "rabi", qid, "completed")
    _task("seg-1", "ramsey", "0", "failed")
    _task("seg-1", "ramsey", "1", "completed")
    _task("seg-1", "drag", "0", "skipped")

    assert _step_counts(_progress()) == {
        "rabi": ("completed", 2, 2, 0, 0, 0, 0),
        "ramsey": ("failed", 2, 1, 1, 0, 0, 0),
        "drag": ("skipped", 1, 0, 0, 0, 1, 0),
    }


def test_a_retried_task_counts_once_with_its_latest_outcome() -> None:
    _three_steps("completed")
    _task("seg-1", "rabi", "0", "failed", attempt=1)
    _task("seg-1", "rabi", "0", "completed", attempt=2)
    # Another call on the same target is another task.
    _task("seg-1", "rabi", "0", "completed", call_id="second", attempt=3)
    _task("seg-1", "ramsey", "0", "completed", attempt=1)
    _task("seg-1", "ramsey", "0", "failed", attempt=2)

    progress = _progress()

    assert _step_counts(progress) == {
        "rabi": ("completed", 2, 2, 0, 0, 0, 0),
        "ramsey": ("failed", 1, 0, 1, 0, 0, 0),
        "drag": ("skipped", 0, 0, 0, 0, 0, 0),
    }
    assert progress.steps[0].task_finished == 2


def test_results_without_a_target_are_never_merged() -> None:
    _three_steps("completed")
    _task("seg-1", "rabi", "", "failed", attempt=1)
    _task("seg-1", "rabi", "", "completed", attempt=2)

    assert _step_counts(_progress())["rabi"] == ("failed", 2, 1, 1, 0, 0, 0)


def test_a_cancelling_segment_and_then_a_cancelled_one() -> None:
    _three_steps("cancelling")
    _task("seg-1", "rabi", "0", "completed")
    _task("seg-1", "ramsey", "0", "running")

    assert [step.status for step in _progress().steps] == ["cancelling", "cancelling", "pending"]

    ExecutionHistoryDocument.get_collection().update_many({}, {"$set": {"status": "cancelled"}})
    TaskResultHistoryDocument.get_collection().update_many(
        {"status": "running"}, {"$set": {"status": "cancelled"}}
    )

    progress = _progress()
    assert [step.status for step in progress.steps] == ["completed", "cancelled", "skipped"]
    assert (progress.steps[1].task_cancelled, progress.steps[1].task_finished) == (1, 1)


@pytest.mark.parametrize("unfinished", ["running", "scheduled", "pending"])
@pytest.mark.parametrize(
    ("execution_status", "expected"),
    [("completed", "failed"), ("failed", "failed"), ("cancelled", "cancelled")],
)
@pytest.mark.parametrize("other", ["completed", "cancelled", "skipped"])
def test_a_step_with_a_task_never_closed_is_not_completed(
    unfinished: str, execution_status: str, expected: str, other: str
) -> None:
    _three_steps(execution_status)
    _task("seg-1", "rabi", "0", other)
    _task("seg-1", "rabi", "1", unfinished)
    _task("seg-1", "ramsey", "0", "completed")

    rabi, ramsey, _ = _progress().steps

    assert (rabi.status, rabi.task_total, rabi.task_finished) == (expected, 2, 1)
    assert ramsey.status == "completed"


@pytest.mark.parametrize(
    ("execution_status", "tasks", "expected"),
    [
        ("completed", "completed completed", "completed"),
        ("completed", "completed failed", "failed"),
        ("completed", "completed cancelled", "cancelled"),
        ("completed", "completed skipped", "completed"),
        ("completed", "skipped skipped", "skipped"),
        ("completed", "completed running", "failed"),
        ("completed", "completed scheduled", "failed"),
        ("completed", "completed pending", "failed"),
        ("cancelled", "completed running", "cancelled"),
        ("cancelled", "completed failed", "failed"),
        # The Execution can fail around its tasks.
        ("failed", "completed completed", "failed"),
        ("failed", "completed cancelled", "failed"),
        ("cancelled", "completed completed", "cancelled"),
        ("running", "completed failed", "running"),
        # A step without tasks, such as a transform, is what its Execution is.
        ("completed", "", "completed"),
        ("failed", "", "failed"),
        ("scheduled", "", "pending"),
    ],
)
def test_a_step_with_an_execution_of_its_own(
    execution_status: str, tasks: str, expected: str
) -> None:
    _execution("lone", 1, execution_status)
    for qid, status in enumerate(tasks.split()):
        _task("lone", None, str(qid), status)

    assert _progress("lone").steps[0].status == expected


def test_progress_leaves_out_another_chip_of_the_flow_run() -> None:
    run = {"calibration_run_id": "run-1"}
    _execution("other-chip", 1, "failed", segment=["freq"], extra_note=run, chip_id="chip-2")
    _execution("seg-1", 1, "completed", segment=["freq", "amp"], extra_note=run)
    _execution("filter", 3, "running", step_kind="transform", extra_note=run)

    progress = _progress()

    assert progress.status == "running"
    assert [s.execution_id for s in progress.steps] == ["seg-1", "seg-1", "filter", None]


@pytest.mark.parametrize(
    ("older", "selected"),
    [(None, "run-b"), ("run-a", None), ("run-a", "run-b")],
    ids=["unstamped then stamped", "stamped then unstamped", "two runs"],
)
def test_runs_sharing_a_flow_run_and_chip_never_mix(
    older: str | None, selected: str | None
) -> None:
    def stamp(run_id: str | None) -> dict[str, Any]:
        return {} if run_id is None else {"calibration_run_id": run_id}

    _execution("old-1", 1, "completed", segment=["freq", "amp"], extra_note=stamp(older))
    _task("old-1", "freq", "0", "failed")
    # The older run went further, to a step the selected one has not recorded.
    _execution("old-2", 4, "failed", segment=["cr"], extra_note=stamp(older))
    _execution("new-1", 1, "completed", segment=["freq", "amp"], extra_note=stamp(selected))
    _execution("new-2", 3, "completed", step_kind="transform", extra_note=stamp(selected))
    for step in ("freq", "amp"):
        _task("new-1", step, "0", "completed")

    new, old = _progress("new-1"), _progress("old-1")

    assert [(s.key, s.execution_id, s.status) for s in new.steps][:3] == [
        ("freq", "new-1", "completed"),
        ("amp", "new-1", "completed"),
        ("filter_by_status", "new-2", "completed"),
    ]
    assert new.steps[3].execution_id is None
    assert new.root_execution_id == "new-1"
    assert [s.execution_id for s in old.steps] == ["old-1", "old-1", None, "old-2"]
    assert (old.steps[0].status, old.status) == ("failed", "failed")


def test_figure_paths_are_left_out_on_request() -> None:
    _three_steps("completed")
    _task("seg-1", "rabi", "0", "completed")

    assert _progress().steps[0].figure_paths == ["rabi-0.png"]
    step = _progress(include_figures=False).steps[0]
    assert (step.figure_paths, step.task_completed) == ([], 1)
