"""Per-target call execution: ordered results, failure policy, and its scope."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import pytest
from typing_extensions import override

from qdash.datamodel.task_call import OnFailure, StepCalls, TaskCall, normalize_calls
from qdash.workflow.service._internal.call_runner import run_target_calls
from qdash.workflow.service._internal.mux_execution import (
    execute_coupling_pair_with_session,
    execute_mux_qubits_with_session,
    execute_single_qubit_with_session,
)
from qdash.workflow.service.steps import StepContext, TwoQubit
from qdash.workflow.service.targets import QubitTargets

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.types import CallResultDict, TargetCallSummaryDict


class FakeLogger:
    def error(self, message: str, *args: object) -> None:
        _ = message, args

    def info(self, message: str, *args: object) -> None:
        _ = message, args


class FakeSession:
    project_task_classes: ClassVar[dict[str, Any]] = {}
    backend_name = "qubex"

    def __init__(self, fail_on: set[tuple[str, str]] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.invocations: list[Any] = []
        self.fail_on = fail_on

    def execute_task(
        self,
        task_name: str,
        qid: str,
        *,
        parameters: dict[str, Any] | None = None,
        invocation: Any = None,
    ) -> dict[str, Any]:
        self.calls.append((task_name, qid))
        self.invocations.append(invocation)
        fails = (
            (task_name, qid) in self.fail_on if self.fail_on is not None else task_name == "fails"
        )
        if fails:
            error = ValueError("fit failed")
            error.qdash_task_ids = {qid: f"{invocation.call_id}-{qid}"}  # ty: ignore[missing-attribute]
            raise error
        return {"task_id": f"{invocation.call_id}-{qid}", "value": 1.0}


def plan(*names: str, continue_on_failure: bool = False, **on_failure: OnFailure) -> StepCalls:
    calls = normalize_calls(TaskCall(name=name, on_failure=on_failure.get(name)) for name in names)
    return StepCalls(step_id="step", calls=calls, continue_on_failure=continue_on_failure)


def statuses(result: TargetCallSummaryDict) -> list[tuple[str, str]]:
    return [(call["call_id"], call["status"]) for call in result["calls"]]


def ran_task_id(call: CallResultDict) -> str | None:
    """The task id of a call that ran; a skipped call has none."""
    return call.get("task_id") if call["status"] != "skipped" else None


def test_single_qubit_best_effort_continues_after_task_failure() -> None:
    session = FakeSession()

    result = execute_single_qubit_with_session(
        cast("ExecutionRuntime", session),
        "0",
        plan("first", "fails", "last", continue_on_failure=True),
        FakeLogger(),
    )

    assert session.calls == [("first", "0"), ("fails", "0"), ("last", "0")]
    assert statuses(result) == [("first", "success"), ("fails", "failed"), ("last", "success")]
    assert result["calls"][0] == {
        "call_id": "first",
        "name": "first",
        "status": "success",
        "task_id": "first-0",
        "output": {"value": 1.0},
    }
    # A failed call keeps the task id of its failed run.
    assert ran_task_id(result["calls"][1]) == "fails-0"
    assert result["calls"][2] == {
        "call_id": "last",
        "name": "last",
        "status": "success",
        "task_id": "last-0",
        "output": {"value": 1.0},
    }
    assert result["status"] == "failed"
    assert "fails (fails): fit failed" in result["error"]


def test_single_qubit_remains_fail_fast_by_default_and_keeps_earlier_calls() -> None:
    session = FakeSession()

    result = execute_single_qubit_with_session(
        cast("ExecutionRuntime", session),
        "0",
        plan("first", "fails", "last"),
        FakeLogger(),
    )

    assert session.calls == [("first", "0"), ("fails", "0")]
    assert statuses(result) == [("first", "success"), ("fails", "failed"), ("last", "skipped")]
    assert result["calls"][2] == {
        "call_id": "last",
        "name": "last",
        "status": "skipped",
        "reason": "stopped_after_failure",
        "after_call_id": "fails",
    }
    assert result["status"] == "failed"


def test_call_stop_policy_overrides_best_effort_step() -> None:
    session = FakeSession()

    result = execute_single_qubit_with_session(
        cast("ExecutionRuntime", session),
        "0",
        plan("first", "fails", "last", continue_on_failure=True, fails="stop"),
        FakeLogger(),
    )

    assert session.calls == [("first", "0"), ("fails", "0")]
    assert statuses(result)[-1] == ("last", "skipped")
    assert result["status"] == "failed"


def test_call_continue_policy_overrides_fail_fast_step() -> None:
    session = FakeSession()

    result = execute_single_qubit_with_session(
        cast("ExecutionRuntime", session),
        "0",
        plan("first", "fails", "last", fails="continue"),
        FakeLogger(),
    )

    assert session.calls == [("first", "0"), ("fails", "0"), ("last", "0")]
    assert statuses(result)[-1] == ("last", "success")


def test_mux_failure_policy_is_scoped_to_one_target() -> None:
    session = FakeSession(fail_on={("first", "0")})

    result = execute_mux_qubits_with_session(
        cast("ExecutionRuntime", session),
        ["0", "1"],
        plan("first", "last"),
        FakeLogger(),
    )

    assert statuses(result["0"]) == [("first", "failed"), ("last", "skipped")]
    assert statuses(result["1"]) == [("first", "success"), ("last", "success")]
    assert result["0"]["status"] == "failed"
    assert result["1"]["status"] == "success"
    assert session.calls == [("first", "0"), ("first", "1"), ("last", "1")]


def test_mux_best_effort_continues_each_qubit_independently() -> None:
    session = FakeSession()

    result = execute_mux_qubits_with_session(
        cast("ExecutionRuntime", session),
        ["0", "1"],
        plan("fails", "last", continue_on_failure=True),
        FakeLogger(),
    )

    assert ran_task_id(result["0"]["calls"][1]) == "last-0"
    assert ran_task_id(result["1"]["calls"][1]) == "last-1"
    assert result["0"]["status"] == "failed"
    assert result["1"]["status"] == "failed"


def test_repeated_task_keeps_one_result_per_call_with_its_own_invocation() -> None:
    session = FakeSession()
    calls = normalize_calls(
        [
            TaskCall(name="CheckRamsey", call_id="ramsey_coarse", run={"detuning": 0.001}),
            TaskCall(name="CheckRamsey", call_id="ramsey_fine", run={"detuning": 0.0002}),
        ]
    )

    result = execute_single_qubit_with_session(
        cast("ExecutionRuntime", session),
        "0",
        StepCalls(step_id="coherence", calls=calls, plan_digest="abc"),
        FakeLogger(),
    )

    assert [(call["call_id"], call["name"]) for call in result["calls"]] == [
        ("ramsey_coarse", "CheckRamsey"),
        ("ramsey_fine", "CheckRamsey"),
    ]
    assert [ran_task_id(call) for call in result["calls"]] == ["ramsey_coarse-0", "ramsey_fine-0"]
    assert [(inv.step_id, inv.call_id, inv.plan_digest) for inv in session.invocations] == [
        ("coherence", "ramsey_coarse", "abc"),
        ("coherence", "ramsey_fine", "abc"),
    ]


def test_coupling_best_effort_continues_after_task_failure() -> None:
    session = FakeSession()

    result = execute_coupling_pair_with_session(
        cast("ExecutionRuntime", session),
        "0-1",
        plan("fails", "last", continue_on_failure=True),
        FakeLogger(),
    )

    assert session.calls == [("fails", "0-1"), ("last", "0-1")]
    assert statuses(result) == [("fails", "failed"), ("last", "success")]
    assert ran_task_id(result["calls"][1]) == "last-0-1"
    assert result["status"] == "failed"


def test_custom_two_qubit_uses_saved_schedule_after_candidate_filtering(monkeypatch: Any) -> None:
    calls: list[dict[str, Any]] = []

    def run_coupling_calibrations_parallel(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {qid: {"status": "success", "calls": []} for qid in kwargs["coupling_qids"]}

    monkeypatch.setattr(
        "qdash.workflow.service._internal.scheduling_tasks.run_coupling_calibrations_parallel",
        run_coupling_calibrations_parallel,
    )
    spec = object()
    session = SimpleNamespace(
        username="alice",
        chip_id="64Q",
        project_id="project-1",
        worker_spec=lambda: spec,
        record_stage_result=lambda *args: None,
    )
    ctx = StepContext(
        candidate_qids=["0", "1"], metadata={"cr_schedule": [[("0", "1"), ("4", "5")]]}
    )
    step = TwoQubit(
        step_id="jazz_characterization",
        tasks=[TaskCall(name="CheckJAZZ")],
        continue_on_failure=True,
    )

    result = step.execute(cast("ExecutionRuntime", session), QubitTargets([]), ctx)

    assert calls[0]["coupling_qids"] == ["0-1"]
    assert calls[0]["plan"].continue_on_failure is True
    assert calls[0]["plan"].step_id == "jazz_characterization"
    assert calls[0]["worker"] is spec
    latest = result.get_latest_two_qubit_result()
    assert latest is result.get_step_result("jazz_characterization")
    assert latest is not None
    assert latest.successful_couplings() == ["0-1"]
    assert "jazz_characterization" not in result.metadata


class CancelledRun(Exception):
    """Named like Prefect's exception; ``is_cancellation`` matches by class name."""


class CancelledError(Exception):
    pass


class TerminationSignal(Exception):
    """Named like Prefect's signal; ``is_external_termination`` matches by class name."""


class ExternalSignal(Exception):
    pass


RUN_ENDING_ERRORS = [CancelledRun, CancelledError, TerminationSignal, ExternalSignal]


class RunEndingSession(FakeSession):
    """Raises ``error`` from the ``ends`` task; every other task succeeds."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(fail_on=set())
        self.error = error

    @override
    def execute_task(
        self,
        task_name: str,
        qid: str,
        *,
        parameters: dict[str, Any] | None = None,
        invocation: Any = None,
    ) -> dict[str, Any]:
        if task_name == "ends":
            self.calls.append((task_name, qid))
            raise self.error
        return super().execute_task(task_name, qid, parameters=parameters, invocation=invocation)


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
@pytest.mark.parametrize("on_failure", [None, "continue"])
def test_single_qubit_best_effort_stops_on_cancellation_or_termination(
    error_type: type[Exception], on_failure: OnFailure | None
) -> None:
    error = error_type("run ended")
    session = RunEndingSession(error)
    policy: dict[str, OnFailure] = {} if on_failure is None else {"ends": on_failure}

    with pytest.raises(error_type) as raised:
        execute_single_qubit_with_session(
            cast("ExecutionRuntime", session),
            "0",
            plan("first", "ends", "last", continue_on_failure=True, **policy),
            FakeLogger(),
        )

    assert raised.value is error
    assert session.calls == [("first", "0"), ("ends", "0")]


def test_wrapped_cancellation_still_stops_a_best_effort_step() -> None:
    cause = CancelledRun("cancelled")
    error = RuntimeError("task ended")
    error.__cause__ = cause
    session = RunEndingSession(error)

    with pytest.raises(RuntimeError):
        execute_single_qubit_with_session(
            cast("ExecutionRuntime", session),
            "0",
            plan("ends", "last", continue_on_failure=True),
            FakeLogger(),
        )

    assert session.calls == [("ends", "0")]


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
def test_coupling_best_effort_stops_on_cancellation_or_termination(
    error_type: type[Exception],
) -> None:
    session = RunEndingSession(error_type("run ended"))

    with pytest.raises(error_type):
        execute_coupling_pair_with_session(
            cast("ExecutionRuntime", session),
            "0-1",
            plan("ends", "last", continue_on_failure=True),
            FakeLogger(),
        )

    assert session.calls == [("ends", "0-1")]


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
def test_mux_best_effort_stops_every_qubit_on_cancellation_or_termination(
    error_type: type[Exception],
) -> None:
    session = RunEndingSession(error_type("run ended"))

    with pytest.raises(error_type):
        execute_mux_qubits_with_session(
            cast("ExecutionRuntime", session),
            ["0", "1"],
            plan("ends", "last", continue_on_failure=True),
            FakeLogger(),
        )

    assert session.calls == [("ends", "0")]


@pytest.mark.parametrize("error_type", RUN_ENDING_ERRORS)
def test_skip_check_cancellation_is_not_recorded_as_a_call_failure(
    error_type: type[Exception],
) -> None:
    session = FakeSession()

    def skip_call(_call: TaskCall, _target: str) -> bool:
        raise error_type("run ended")

    with pytest.raises(error_type):
        run_target_calls(
            cast("ExecutionRuntime", session),
            "0",
            plan("first", "last", continue_on_failure=True),
            FakeLogger(),
            skip_call=skip_call,
        )

    assert session.calls == []
