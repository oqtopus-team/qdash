"""Distributed runs a MUX-level batch over several representatives fans out."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task import QubitTaskModel, TaskResultModel, TaskStatusModel
from qdash.workflow.execution.run_tracking import DistributedRunTracker
from qdash.workflow.execution.runner import ExecutionRunner

TASK = "CheckResonatorSpectroscopy"


def _result(statuses: dict[str, TaskStatusModel]) -> TaskResultModel:
    return TaskResultModel(
        qubit_tasks={
            qid: [
                QubitTaskModel(
                    name=TASK, qid=qid, task_id=f"run-{qid}", status=status, message="rejected"
                )
            ]
            for qid, status in statuses.items()
        }
    )


def _legacy_representative(qid: str) -> str | None:
    return str(int(qid) // 4 * 4)


def test_batch_attributes_each_fanned_out_run_to_its_representative() -> None:
    tracker = DistributedRunTracker()
    last_ids: dict[str, str] = {}
    result = _result(
        {
            "0": TaskStatusModel.COMPLETED,
            "1": TaskStatusModel.COMPLETED,
            "4": TaskStatusModel.COMPLETED,
            "5": TaskStatusModel.FAILED,
        }
    )

    tracker.track(
        result, TASK, "qubit", ["0", "4"], None, last_ids, representative_of=_legacy_representative
    )

    member_1 = tracker.get(TASK, "1", None)
    member_5 = tracker.get(TASK, "5", None)
    assert member_1 is not None
    assert (member_1.representative_qid, member_1.failed) == ("0", False)
    assert member_5 is not None
    assert (member_5.representative_qid, member_5.failed, member_5.error) == (
        "4",
        True,
        "rejected",
    )
    assert last_ids == {"1": "run-1", "5": "run-5"}

    # A rerun of MUX 1's representative drops only the runs it distributed.
    tracker.forget(TASK, None, ["4"])
    assert tracker.get(TASK, "5", None) is None
    assert tracker.get(TASK, "1", None) is not None


def test_batch_without_a_resolver_tracks_no_failures() -> None:
    tracker = DistributedRunTracker()
    result = _result({"0": TaskStatusModel.COMPLETED, "1": TaskStatusModel.FAILED})

    tracker.track(result, TASK, "qubit", ["0", "4"], None, {})

    assert tracker.get(TASK, "1", None) is None


def test_representative_outside_the_batch_is_not_credited() -> None:
    tracker = DistributedRunTracker()
    result = _result({"9": TaskStatusModel.FAILED})

    tracker.track(
        result, TASK, "qubit", ["0", "4"], None, {}, representative_of=_legacy_representative
    )

    assert tracker.get(TASK, "9", None) is None


def test_runner_resolves_representatives_from_the_pinned_mapping() -> None:
    runner = object.__new__(ExecutionRunner)
    runner.config = cast("Any", SimpleNamespace(mux_mapping=None))
    assert runner._mux_representative_of("5") is None

    runner.config.mux_mapping = MuxMapping.from_groups(
        {3: ["12", "7"]}, known_qids=["12", "7", "40"]
    )
    assert runner._mux_representative_of("7") == "12"
    assert runner._mux_representative_of("40") is None
    runner.config.mux_mapping = MuxMapping.legacy()
    assert runner._mux_representative_of("6") == "4"


def test_runner_passes_mux_fanout_to_the_batch_task_only_when_given() -> None:
    runner = object.__new__(ExecutionRunner)
    calls: list[dict[str, Any]] = []

    def invoke(_task: Any, _instance: Any, _context: Any, **targets: Any) -> Any:
        calls.append(targets)
        return _context

    runner._invoke_prefect_task = invoke  # ty: ignore[invalid-assignment]
    context = cast("Any", object())
    instance = cast("Any", object())

    runner._run_prefect_batch_task(instance, context, ["0", "4"])
    runner._run_prefect_batch_task(
        instance, context, ["0", "4"], mux_fanout={"0": ("1", "2"), "4": ()}
    )

    assert calls == [
        {"qids": ["0", "4"]},
        {"qids": ["0", "4"], "mux_fanout": {"0": ["1", "2"], "4": []}},
    ]
