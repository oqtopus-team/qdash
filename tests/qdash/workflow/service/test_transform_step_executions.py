"""What a transform step records about the candidates it changed.

Each transform step (a filter, a CR schedule) records its outcome in its own Execution:
the candidates it was given and kept, and why it excluded each one. A run's transform
Executions are checked end to end on Workflow Core V2 in ``test_spec_runner`` and
``test_transform_step_executions_emulator_e2e``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from qdash.datamodel.step_record import TransformStepRecord, step_keys
from qdash.workflow.service.barriers import FilterByMetric, StepContext
from qdash.workflow.service.barriers.base import CandidateSnapshot
from qdash.workflow.service.results import OneQubitResult, QubitCalibData


def test_step_keys_keep_repeated_transforms_apart() -> None:
    assert step_keys(
        [
            ("check", "check"),
            ("filter_by_status", None),
            ("filter_by_t1", None),
            ("filter_by_status", None),
            ("generate_cr_schedule", None),
        ]
    ) == [
        "check",
        "filter_by_status_2",
        "filter_by_t1",
        "filter_by_status_4",
        "generate_cr_schedule",
    ]
    # A transform never takes a calibration step's ID.
    assert step_keys([("filter_by_status", "filter_by_status"), ("filter_by_status", None)]) == [
        "filter_by_status",
        "filter_by_status_2",
    ]


def test_filter_reasons_follow_the_selected_call() -> None:
    result = OneQubitResult(step_id="check")
    for qid, status, output in (
        ("0", "success", {"t2": 40.0}),
        ("1", "failed", {"t2": 90.0}),
        ("2", "skipped", {}),
        ("3", "success", {}),
    ):
        result.add_qubit(
            qid,
            QubitCalibData(
                status="success",
                raw={
                    "calls": [
                        {
                            "call_id": "ramsey",
                            "name": "CheckRamsey",
                            "status": status,
                            "output": output,
                        }
                    ]
                },
            ),
        )
    result.add_qubit("4", QubitCalibData(status="success", raw={"calls": []}))
    ctx = StepContext(candidate_qids=["0", "1", "2", "3", "4", "5"])
    ctx.record_step_result("check", result)
    step = FilterByMetric(step="check", call_id="ramsey", metric="t2", threshold=50.0)
    before = CandidateSnapshot.of(ctx)

    after = step.execute(MagicMock(), MagicMock(), ctx)
    record = step.result_record(before, after)

    assert isinstance(record, TransformStepRecord)
    assert record.output_qids == []
    assert {e.target: e.reason for e in record.excluded} == {
        "0": "t2 = 40 < 50",
        "1": "call ramsey failed",
        "2": "call ramsey skipped",
        "3": "output t2 of call ramsey is missing",
        "4": "call ramsey has no result",
        "5": "no result from check.ramsey",
    }
