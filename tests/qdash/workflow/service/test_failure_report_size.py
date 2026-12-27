"""Failure reports stay far below MongoDB's 16 MiB document limit at chip scale."""

from __future__ import annotations

import os
from typing import Any

import bson
import pytest
from typing_extensions import override

from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service._internal.execution.call_results import (
    chunk_failure_results,
    summarize_target,
)
from qdash.workflow.service._internal.execution.failure_reports import (
    MAX_ERROR_DETAILS_BYTES,
    REPORT_TEXT_BUDGET_BYTES,
    bounded_utf8,
    compact_stage_failure_reports,
    utf8_size,
)
from tests.qdash.workflow.service.test_mux_chunk_execution import QSPEC, FakeSession, _chunk

BRINGUP_TASKS = (
    "CheckResonatorSpectroscopy",
    "CheckResonatorQubitMapping",
    "CheckQubitSpectroscopy",
    "CheckControlAmplitude",
    "CheckAdaptiveChevron",
)
QIDS = [str(qid) for qid in range(1024)]
# Far below MongoDB's 16 MiB document limit, with room for the step's other data.
SIZE_LIMIT = 4 * 1024 * 1024


def _raise_nanny_error() -> None:
    raise OSError("nanny log: " + "x" * 2048)


def _worker_death(message: str = "worker process died") -> RuntimeError:
    """A worker error whose formatted traceback is about 2 KiB more than ``message``."""
    try:
        try:
            _raise_nanny_error()
        except OSError as cause:
            raise RuntimeError(message) from cause
    except RuntimeError as error:
        return error
    raise AssertionError


def _plan() -> StepCalls:
    return StepCalls(
        step_id="bringup_batch",
        calls=normalize_calls(TaskCall(name=name) for name in BRINGUP_TASKS),
    )


def _stage_size(results: dict[str, Any]) -> int:
    return len(bson.encode({"1q_parallel_batch": {"Box_MIXED": results}}))


def test_a_failed_1024_qubit_chunk_stores_its_traceback_once() -> None:
    results = chunk_failure_results(QIDS, _plan(), _worker_death())

    assert _stage_size(results) < SIZE_LIMIT
    assert all(result["status"] == "failed" for result in results.values())
    calls = results["0"]["calls"]
    assert [call["status"] for call in calls] == ["failed"] * 5
    # Every call says why it failed; the chunk's traceback is stored once.
    assert all(str(dict(call).get("error")).startswith("Worker chunk failed") for call in calls)
    assert [("error_details" in call) for call in calls] == [True, False, False, False, False]
    assert "nanny log" in results["0"]["error_details"]
    assert results["0"]["error"].count("worker process died") == 1
    other = results["1023"]
    assert other["error_details"] == "Same details as target 0."
    assert all("worker process died" in str(dict(call).get("error")) for call in other["calls"])


@pytest.mark.parametrize("character", ["x", "測", "🔁"])
def test_a_long_multibyte_chunk_error_over_1024_qubits_stays_small(character: str) -> None:
    results = chunk_failure_results(QIDS, _plan(), _worker_death(character * 2048))

    assert _stage_size(results) < SIZE_LIMIT
    first = results["0"]["calls"][0]
    assert utf8_size(str(dict(first).get("error"))) <= 1_100
    assert "same error as target 0" in str(dict(results["5"]["calls"][0]).get("error"))


def test_a_qubit_level_batch_failing_mux_by_mux_over_1024_qubits_stays_small() -> None:
    class FailingQspec(FakeSession):
        @override
        def execute_task_batch(
            self,
            task_name: str,
            qids: list[str],
            *,
            parameters: Any = None,
            invocation: Any = None,
            mux_fanout: dict[str, list[str]] | None = None,
        ) -> dict[str, dict[str, Any]]:
            if task_name == QSPEC:
                raise RuntimeError("x" * 8192)
            return super().execute_task_batch(
                task_name,
                qids,
                parameters=parameters,
                invocation=invocation,
                mux_fanout=mux_fanout,
            )

    plan = StepCalls(
        step_id="bringup_batch",
        calls=normalize_calls(
            TaskCall(name=name)
            for name in ("CheckResonatorSpectroscopy", QSPEC, "CheckControlAmplitude")
        ),
    )
    groups = [QIDS[index : index + 4] for index in range(0, 1024, 4)]

    results = _chunk(FailingQspec(), groups, plan)

    assert _stage_size(results) < SIZE_LIMIT
    assert [call["status"] for call in results["0"]["calls"]] == ["success", "failed", "skipped"]
    assert "Traceback" in results["0"]["error_details"]
    assert results["1023"]["status"] == "failed"


def test_one_budget_bounds_every_stage_of_a_step() -> None:
    def distinct_failures(prefix: str) -> dict[str, Any]:
        # Distinct tracebacks cannot be referenced; the budget drops the excess.
        return {
            qid: summarize_target(
                [
                    {
                        "call_id": "c",
                        "name": "T",
                        "status": "failed",
                        "error": f"{prefix}{qid} " + "測" * 300,
                        "error_details": f"{prefix}{qid} " + "x" * 8000,
                    }
                ]
            )
            for qid in QIDS
        }

    stages = {"Box_A": distinct_failures("a"), "Box_B": distinct_failures("b")}

    compacted = compact_stage_failure_reports(stages)

    assert len(bson.encode(compacted)) < SIZE_LIMIT
    assert compacted["Box_A"]["0"]["error_details"].startswith("a0 ")
    assert "size limit" in compacted["Box_B"]["1023"]["error_details"]


def _report_text_bytes(stage: dict[str, Any]) -> int:
    return sum(
        utf8_size(str(record.get(key, "")))
        for report in stage.values()
        for record in [report, *report["calls"]]
        for key in ("error", "error_details")
    )


def test_five_distinct_failures_on_each_of_1024_qubits_stay_within_the_text_budget() -> None:
    plan = _plan()

    def failures(qid: str) -> list[Any]:
        return [
            {
                "call_id": call.call_id,
                "name": call.name,
                "status": "failed",
                "error": f"error {qid} {index} " + "測" * 300,
                "error_details": f"trace {qid} {index} " + "x" * 8000,
            }
            for index, call in enumerate(plan.calls)
        ]

    reports = {qid: summarize_target(failures(qid)) for qid in QIDS}

    compacted = compact_stage_failure_reports({"Box_MIXED": reports})

    assert _report_text_bytes(compacted["Box_MIXED"]) <= REPORT_TEXT_BUDGET_BYTES
    assert str(dict(compacted["Box_MIXED"]["0"]["calls"][0]).get("error")).startswith("error 0 0 ")
    last = compacted["Box_MIXED"]["1023"]
    assert all(call["status"] == "failed" for call in last["calls"])
    assert "size limit" in last["error_details"]


class _FailingBatches(FakeSession):
    @override
    def execute_task_batch(self, *_args: Any, **_kwargs: Any) -> dict[str, dict[str, Any]]:
        raise RuntimeError("generic")


@pytest.mark.parametrize("calls", [5, 12])
def test_many_failed_calls_on_each_of_1024_qubits_stay_within_the_text_budget(
    calls: int,
) -> None:
    # Even the omission markers of 12 calls on 1,024 qubits would exceed the budget.
    plan = StepCalls(
        step_id="bringup_batch",
        calls=normalize_calls(TaskCall(name=QSPEC, call_id=f"scan_{i}") for i in range(calls)),
        continue_on_failure=True,
    )
    groups = [QIDS[offset : offset + 4] for offset in range(0, len(QIDS), 4)]

    compacted = compact_stage_failure_reports(
        {"Box_MIXED": _chunk(_FailingBatches(), groups, plan)}
    )

    assert _report_text_bytes(compacted["Box_MIXED"]) <= REPORT_TEXT_BUDGET_BYTES
    assert "generic" in str(dict(compacted["Box_MIXED"]["0"]["calls"][0]).get("error"))


def test_an_undecodable_path_in_a_chunk_error_is_still_stored() -> None:
    # ``os.fsdecode`` maps undecodable bytes to lone surrogates, which UTF-8 rejects.
    error = RuntimeError("cannot open " + os.fsdecode(b"file-\xff"))

    compacted = compact_stage_failure_reports(
        {"Box_MIXED": chunk_failure_results(QIDS, _plan(), error)}
    )

    assert _stage_size(compacted["Box_MIXED"]) < SIZE_LIMIT
    assert "cannot open file-" in compacted["Box_MIXED"]["0"]["error"]


def test_bounded_utf8_counts_bytes_and_never_splits_a_character() -> None:
    text = "測" * 4096

    bounded = bounded_utf8(text, MAX_ERROR_DETAILS_BYTES)

    assert utf8_size(bounded) <= MAX_ERROR_DETAILS_BYTES
    assert "bytes omitted" in bounded
    assert bounded.startswith("測") and bounded.endswith("測")


def test_a_target_summary_lists_identical_details_once_and_is_capped() -> None:
    calls = [
        {"call_id": f"c{i}", "name": "T", "status": "failed", "error": "e", "error_details": "same"}
        for i in range(3)
    ]
    calls.append(
        {
            "call_id": "big",
            "name": "T",
            "status": "failed",
            "error": "e",
            "error_details": "x" * 50_000,
        }
    )

    summary = summarize_target(calls)  # ty: ignore[invalid-argument-type]

    details = summary["error_details"]
    assert details.count("same") == 1
    assert utf8_size(details) <= MAX_ERROR_DETAILS_BYTES
    assert "bytes omitted" in details
