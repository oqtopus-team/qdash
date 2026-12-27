"""Intra-MUX routing of calls that measure the MUX's qubits together."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service._internal.execution.call_runner import run_batch_calls, run_target_calls
from qdash.workflow.service._internal.execution.mux_calls import run_multiplexed_mux_calls
from qdash.workflow.service._internal.execution.mux_execution import (
    execute_mux_qubits_with_session,
    mux_skip,
)

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime import CalibrationRuntime
    from qdash.workflow.service._internal.types import TargetCallSummaryDict

MUX_TASK = "CheckResonatorQubitMapping"
CHEVRON = "CheckAdaptiveChevron"
QIDS = ["0", "1", "2", "3"]


class FakeLogger:
    def __getattr__(self, _name: str) -> Any:
        return lambda *_args, **_kwargs: None


class FakeSession:
    backend_name = "qubex"

    def __init__(
        self,
        *,
        fail_on: set[tuple[str, str]] | None = None,
        batch_status: dict[str, str] | None = None,
        task_parameters: dict[str, Any] | None = None,
    ) -> None:
        self.fail_on = fail_on or set()
        self.batch_status = batch_status or {}
        self.task_parameters = task_parameters or {}
        self.mux_mapping = MuxMapping.legacy()
        self.events: list[tuple[str, str, Any]] = []

    def execute_task(
        self, task_name: str, qid: str, *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, Any]:
        self.events.append(("task", task_name, qid))
        if (task_name, qid) in self.fail_on:
            error = ValueError(f"{task_name} failed")
            error.qdash_task_ids = {qid: f"{invocation.call_id}-{qid}"}  # ty: ignore[missing-attribute]
            raise error
        return {"task_id": f"{invocation.call_id}-{qid}", "value": 1.0}

    def execute_task_batch(
        self, task_name: str, qids: list[str], *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, dict[str, Any]]:
        self.events.append(("batch", task_name, list(qids)))
        results: dict[str, dict[str, Any]] = {}
        for qid in qids:
            status = self.batch_status.get(qid, "success")
            result: dict[str, Any] = {"task_id": f"{invocation.call_id}-{qid}", "status": status}
            if status == "success":
                result["value"] = 1.0
            else:
                result["error"] = f"{task_name} failed"
            results[qid] = result
        return results

    def distributed_task_run(self, _task_name: str, _qid: str, _invocation: Any = None) -> None:
        return None


def _plan(*calls: TaskCall, continue_on_failure: bool = False) -> StepCalls:
    return StepCalls(
        step_id="bringup", calls=normalize_calls(calls), continue_on_failure=continue_on_failure
    )


def _chevron(multiplex: bool | None = True, **settings: Any) -> TaskCall:
    run = {"shots": 256} if multiplex is None else {"shots": 256, "multiplex_qubits": multiplex}
    return TaskCall(name=CHEVRON, run=run, **settings)


def _run(session: FakeSession, plan: StepCalls, qids: list[str] | None = None) -> dict[str, Any]:
    return execute_mux_qubits_with_session(
        cast("CalibrationRuntime", session), qids or QIDS, plan, FakeLogger()
    )


def _statuses(result: TargetCallSummaryDict) -> list[tuple[str, str]]:
    return [(call["call_id"], call["status"]) for call in result["calls"]]


def test_without_multiplexing_each_qubit_runs_all_its_calls_in_turn() -> None:
    for chevron in (_chevron(None), _chevron(False)):
        session = FakeSession()

        _run(session, _plan(TaskCall(name="CheckQubitSpectroscopy"), chevron), ["0", "1"])

        assert session.events == [
            ("task", "CheckQubitSpectroscopy", "0"),
            ("task", CHEVRON, "0"),
            ("task", "CheckQubitSpectroscopy", "1"),
            ("task", CHEVRON, "1"),
        ]


def test_multiplexed_call_runs_once_for_the_mux_after_the_previous_call() -> None:
    session = FakeSession()

    result = _run(session, _plan(TaskCall(name="CheckQubitSpectroscopy"), _chevron()))

    assert session.events == [
        *(("task", "CheckQubitSpectroscopy", qid) for qid in QIDS),
        ("batch", CHEVRON, QIDS),
    ]
    assert list(result) == QIDS
    assert result["2"]["calls"][1] == {
        "call_id": CHEVRON,
        "name": CHEVRON,
        "status": "success",
        "task_id": f"{CHEVRON}-2",
        "output": {"value": 1.0},
    }
    assert all(target["status"] == "success" for target in result.values())


def test_batch_results_match_the_per_qubit_result_shape() -> None:
    plan = _plan(TaskCall(name="CheckQubitSpectroscopy"), _chevron())
    session = FakeSession(fail_on={("CheckQubitSpectroscopy", "1")})

    batched = _run(session, plan)

    # The same calls run one qubit at a time give the same per-qubit results.
    expected = {
        qid: run_target_calls(
            cast("CalibrationRuntime", FakeSession(fail_on=session.fail_on)),
            qid,
            plan,
            FakeLogger(),
            skip_call=mux_skip(cast("CalibrationRuntime", session)),
        )
        for qid in QIDS
    }
    assert batched == expected


def test_qubits_stopped_by_an_earlier_call_leave_the_batch() -> None:
    session = FakeSession(fail_on={("CheckQubitSpectroscopy", "1")})

    result = _run(
        session,
        _plan(TaskCall(name="CheckQubitSpectroscopy"), _chevron(), TaskCall(name="CheckRabi")),
    )

    assert ("batch", CHEVRON, ["0", "2", "3"]) in session.events
    assert _statuses(result["1"]) == [
        ("CheckQubitSpectroscopy", "failed"),
        (CHEVRON, "skipped"),
        ("CheckRabi", "skipped"),
    ]
    assert result["1"]["calls"][1]["reason"] == "stopped_after_failure"
    assert result["1"]["calls"][1]["after_call_id"] == "CheckQubitSpectroscopy"
    assert ("task", "CheckRabi", "1") not in session.events


def test_a_qubit_failing_the_batch_stops_alone() -> None:
    session = FakeSession(batch_status={"2": "failed"})

    result = _run(session, _plan(_chevron(), TaskCall(name="CheckRabi")))

    assert _statuses(result["2"]) == [(CHEVRON, "failed"), ("CheckRabi", "skipped")]
    assert result["2"]["calls"][0]["task_id"] == f"{CHEVRON}-2"
    assert result["2"]["error"] == f"{CHEVRON} ({CHEVRON}): {CHEVRON} failed"
    assert [event for event in session.events if event[1] == "CheckRabi"] == [
        ("task", "CheckRabi", qid) for qid in ("0", "1", "3")
    ]


def test_batch_exception_fails_every_active_qubit() -> None:
    session = FakeSession()

    def explode(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("hardware lost")

    session.execute_task_batch = explode

    result = _run(session, _plan(_chevron(), TaskCall(name="CheckRabi")), ["0", "1"])

    for qid in ("0", "1"):
        assert _statuses(result[qid]) == [(CHEVRON, "failed"), ("CheckRabi", "skipped")]
        assert "hardware lost" in result[qid]["error"]


def test_one_active_qubit_runs_the_call_on_its_own() -> None:
    session = FakeSession(fail_on={("CheckQubitSpectroscopy", "0")})

    _run(session, _plan(TaskCall(name="CheckQubitSpectroscopy"), _chevron()), ["0", "1"])

    assert session.events[-1] == ("task", CHEVRON, "1")
    assert not any(kind == "batch" for kind, _name, _qid in session.events)


def test_call_input_overrides_keep_the_per_qubit_path() -> None:
    session = FakeSession()

    _run(session, _plan(_chevron(input={"coarse_control_amplitude": 0.05})), ["0", "1"])

    assert session.events == [("task", CHEVRON, "0"), ("task", CHEVRON, "1")]


def test_default_input_overrides_keep_the_per_qubit_path() -> None:
    session = FakeSession(
        task_parameters={CHEVRON: {"run": {}, "input": {"readout_amplitude": 0.1}}}
    )

    _run(session, _plan(_chevron()), ["0", "1"])

    assert session.events == [("task", CHEVRON, "0"), ("task", CHEVRON, "1")]


def test_mux_task_runs_on_the_representative_before_the_batch() -> None:
    session = FakeSession()

    result = _run(session, _plan(TaskCall(name=MUX_TASK), _chevron()))

    assert session.events == [("task", MUX_TASK, "0"), ("batch", CHEVRON, QIDS)]
    assert result["1"]["calls"][0]["reason"] == "not_mux_representative"
    assert result["0"]["calls"][0]["status"] == "success"


def test_failed_mux_task_stops_every_member_before_the_batch() -> None:
    session = FakeSession(fail_on={(MUX_TASK, "0")})

    result = _run(session, _plan(TaskCall(name=MUX_TASK), _chevron()))

    assert session.events == [("task", MUX_TASK, "0")]
    for qid in ("1", "2", "3"):
        assert _statuses(result[qid]) == [(MUX_TASK, "failed"), (CHEVRON, "skipped")]
        assert "MUX representative 0 failed" in result[qid]["calls"][0]["error"]


def test_representative_runs_first_but_results_keep_the_given_order() -> None:
    session = FakeSession()

    result = _run(session, _plan(TaskCall(name=MUX_TASK), _chevron()), ["2", "0", "1"])

    assert session.events == [("task", MUX_TASK, "0"), ("batch", CHEVRON, ["0", "2", "1"])]
    assert list(result) == ["2", "0", "1"]


def test_best_effort_step_keeps_failed_qubits_in_later_batches() -> None:
    session = FakeSession(batch_status={"1": "failed"})

    result = _run(
        session,
        _plan(_chevron(call_id="first"), _chevron(call_id="second"), continue_on_failure=True),
        ["0", "1"],
    )

    assert session.events == [("batch", CHEVRON, ["0", "1"]), ("batch", CHEVRON, ["0", "1"])]
    assert _statuses(result["1"]) == [("first", "failed"), ("second", "failed")]


class CancelledRun(Exception):
    """Named like Prefect's exception; ``is_cancellation`` matches by class name."""


class CancelledError(Exception):
    pass


class TerminationSignal(Exception):
    """Named like Prefect's signal; ``is_external_termination`` matches by class name."""


class ExternalSignal(Exception):
    pass


RUN_ENDING_ERRORS = [CancelledRun, CancelledError, TerminationSignal, ExternalSignal]


def _raise_from_batch(session: FakeSession, error: Exception) -> None:
    def execute_task_batch(task_name: str, qids: list[str], **_kwargs: Any) -> Any:
        session.events.append(("batch", task_name, list(qids)))
        raise error

    session.execute_task_batch = execute_task_batch


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
def test_multiplexed_batch_cancellation_stops_a_best_effort_step(
    error_type: type[Exception],
) -> None:
    session = FakeSession()
    _raise_from_batch(session, error_type("run ended"))

    with pytest.raises(error_type):
        _run(
            session,
            _plan(_chevron(call_id="first"), TaskCall(name="CheckRabi"), continue_on_failure=True),
            ["0", "1"],
        )

    assert session.events == [("batch", CHEVRON, ["0", "1"])]


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
def test_batch_cancellation_stops_a_best_effort_step(error_type: type[Exception]) -> None:
    session = FakeSession()
    _raise_from_batch(session, error_type("run ended"))

    with pytest.raises(error_type):
        run_batch_calls(
            cast("CalibrationRuntime", session),
            ["0", "1"],
            _plan(TaskCall(name="CheckRabi"), TaskCall(name="CheckT1"), continue_on_failure=True),
            FakeLogger(),
        )

    assert session.events == [("batch", "CheckRabi", ["0", "1"])]


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
def test_skip_check_cancellation_stops_the_multiplexed_group(
    error_type: type[Exception],
) -> None:
    session = FakeSession()

    def skip_call(_call: TaskCall, _qid: str) -> bool:
        raise error_type("run ended")

    with pytest.raises(error_type):
        run_multiplexed_mux_calls(
            cast("CalibrationRuntime", session),
            ["0", "1"],
            _plan(_chevron(), continue_on_failure=True),
            FakeLogger(),
            skip_call=skip_call,
            representative_of=lambda _qid, _results: None,
        )

    assert session.events == []
