from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.steps.one_qubit import OneQubit

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service.results import OneQubitResult


def test_one_qubit_direct_targets_reuse_step_execution(monkeypatch) -> None:
    from unittest.mock import MagicMock

    run = MagicMock(return_value={"1": {"status": "success"}})
    spec = object()
    monkeypatch.setattr(
        "qdash.workflow.service._internal.scheduling_tasks.run_qubit_calibrations_parallel",
        run,
    )
    session = SimpleNamespace(
        mux_mapping=MuxMapping.legacy(),
        chip_id="64Qv3",
        worker_spec=MagicMock(return_value=spec),
        record_stage_result=MagicMock(),
        finish_calibration=MagicMock(side_effect=AssertionError("pipeline owns completion")),
    )
    step = OneQubit(step_id="simple_tasks", tasks=[TaskCall(name="CheckRabi")])
    result = step._execute_direct(cast("ExecutionRuntime", session), ["1"])

    assert result == {"direct": {"1": {"status": "success"}}}
    # Workers receive the step session's spec and borrow its Execution.
    assert run.call_args.kwargs["worker"] is spec
    assert run.call_args.kwargs["plan"].step_id == "simple_tasks"
    session.record_stage_result.assert_called_once_with("simple_tasks", result)
    session.finish_calibration.assert_not_called()


def test_one_qubit_qubit_targets_use_scheduled_strategy(monkeypatch) -> None:
    from qdash.workflow.service.steps.pipeline import StepContext
    from qdash.workflow.service.targets import QubitTargets

    calls = []

    class FakeStrategy:
        def execute(self, session, config):
            calls.append(config)
            return {"scheduled": {"1": {"status": "success"}, "4": {"status": "success"}}}

    monkeypatch.setattr(
        "qdash.workflow.service._internal.strategy.get_one_qubit_strategy",
        lambda mode: FakeStrategy(),
    )

    session = SimpleNamespace(
        mux_mapping=MuxMapping.legacy(),
        username="alice",
        chip_id="64Qv3",
        backend_name="qubex",
        project_id="project-1",
        default_run_parameters={},
        task_parameters={},
        tags=[],
        flow_name="simple_calibration",
        note={},
    )
    step = OneQubit(
        step_id="simple_tasks",
        tasks=[TaskCall(name="Configure", on_failure="stop"), TaskCall(name="CheckRabi")],
        execution_mode="parallel_by_mux",
        continue_on_failure=True,
    )

    step.execute(cast("ExecutionRuntime", session), QubitTargets(["1", "4"]), StepContext())

    assert len(calls) == 1
    assert calls[0].mux_ids == [0, 1]
    assert calls[0].qids == ["1", "4"]
    assert calls[0].tasks == ["Configure", "CheckRabi"]
    assert calls[0].plan.continue_on_failure is True
    assert [call.on_failure for call in calls[0].plan.calls] == ["stop", None]


def test_default_one_qubit_qubit_targets_use_scheduled_strategy(monkeypatch) -> None:
    from qdash.workflow.service.steps.pipeline import StepContext
    from qdash.workflow.service.targets import QubitTargets

    calls = []

    class FakeStrategy:
        def execute(self, session, config):
            calls.append(config)
            return {"scheduled": {"2": {"status": "success"}, "5": {"status": "success"}}}

    monkeypatch.setattr(
        "qdash.workflow.service._internal.strategy.get_one_qubit_strategy",
        lambda mode: FakeStrategy(),
    )

    session = SimpleNamespace(
        mux_mapping=MuxMapping.legacy(),
        username="alice",
        chip_id="64Qv3",
        backend_name="qubex",
        project_id="project-1",
        default_run_parameters={},
        task_parameters={},
        tags=[],
        flow_name="one_qubit",
        note={},
    )
    step = OneQubit(execution_mode="parallel_by_round", tasks=[TaskCall(name="CheckRabi")])

    step.execute(cast("ExecutionRuntime", session), QubitTargets(["2", "5"]), StepContext())

    assert len(calls) == 1
    assert calls[0].mux_ids == [0, 1]
    assert calls[0].qids == ["2", "5"]
    assert calls[0].tasks == ["CheckRabi"]


@pytest.mark.parametrize("successful_qids", [[], ["1"]])
def test_second_one_qubit_step_runs_on_the_filtered_candidates(
    monkeypatch, successful_qids
) -> None:
    from unittest.mock import MagicMock

    from qdash.workflow.service.results import OneQubitResult, QubitCalibData
    from qdash.workflow.service.steps import FilterByStatus, StepContext
    from qdash.workflow.service.targets import QubitTargets

    coarse_result = OneQubitResult(step_id="one_qubit_check")
    for qid in ["0", "1"]:
        coarse_result.add_qubit(
            qid, QubitCalibData(status="success" if qid in successful_qids else "failed")
        )
    ctx = StepContext(candidate_qids=["0", "1"])
    ctx.record_step_result("one_qubit_check", coarse_result)
    session = cast("ExecutionRuntime", SimpleNamespace(chip_id="64Q"))
    targets = QubitTargets(["0", "1"])
    # Without step, the filter reads the latest one-qubit result.
    ctx = FilterByStatus().execute(session, targets, ctx)
    execute = MagicMock(return_value={})
    step = OneQubit(step_id="one_qubit_fine_tune", tasks=[TaskCall(name="CheckRabi")])
    monkeypatch.setattr(step, "_execute_scheduled", execute)

    step.execute(session, targets, ctx)

    # The step runs on the filtered candidates, not the pipeline targets, and
    # skips the hardware when the filter left none.
    if successful_qids:
        assert execute.call_args.args[1] == successful_qids
    else:
        execute.assert_not_called()
    result = ctx.get_step_result("one_qubit_fine_tune")
    assert isinstance(result, OneQubitResult)
    assert result.qubits == {}
    assert ctx.get_latest_one_qubit_result() is result


@pytest.mark.parametrize(
    ("step_factory", "stage_name"),
    [
        (lambda: OneQubit(step_id="custom", tasks=[TaskCall(name="CheckRabi")]), "custom"),
        (lambda: OneQubit(tasks=[TaskCall(name="CheckRabi")]), "one_qubit"),
        (
            lambda: OneQubit(execution_mode="sequential", tasks=[TaskCall(name="CheckRabi")]),
            "one_qubit",
        ),
    ],
)
def test_one_qubit_steps_schedule_explicit_qids_with_their_mode(
    monkeypatch, step_factory, stage_name
) -> None:
    calls = []

    def scheduled(session, **kwargs):
        calls.append(kwargs)
        return {}

    monkeypatch.setattr(
        "qdash.workflow.service.steps.one_qubit._execute_scheduled_one_qubit", scheduled
    )
    step = step_factory()
    session = cast("ExecutionRuntime", SimpleNamespace(chip_id="64Qv3"))
    plan = object()

    step._execute_scheduled(session, ["1", "4"], plan)

    assert calls == [
        {
            "qids": ["1", "4"],
            "plan": plan,
            "stage_name": stage_name,
            "execution_mode": step.execution_mode,
        }
    ]


def _x90_result(step_id: str, fidelities: dict[str, float]) -> "OneQubitResult":
    from qdash.workflow.service.results import OneQubitResult, QubitCalibData

    result = OneQubitResult(step_id=step_id)
    for qid, fidelity in fidelities.items():
        call = {
            "call_id": "X90InterleavedRandomizedBenchmarking",
            "name": "X90InterleavedRandomizedBenchmarking",
            "status": "success",
            "output": {"x90_gate_fidelity": {"value": fidelity}},
        }
        status = "success" if fidelity >= 0.5 else "failed"
        result.add_qubit(qid, QubitCalibData(status=status, raw={"calls": [call]}))
    return result


@pytest.mark.parametrize(
    ("order", "kept"),
    [
        # BringUp ran last, so its result is the one read.
        (("one_qubit", "bringup"), ["1", "2"]),
        (("bringup", "one_qubit"), ["0", "1"]),
    ],
)
@pytest.mark.parametrize("kind", ["status", "metric"])
def test_filter_without_step_reads_the_latest_one_qubit_or_bringup_result(
    order: tuple[str, str], kept: list[str], kind: str
) -> None:
    from qdash.workflow.service.steps import FilterByMetric, FilterByStatus, StepContext
    from qdash.workflow.service.steps.base import CandidateSnapshot
    from qdash.workflow.service.targets import QubitTargets

    results = {
        "one_qubit": _x90_result("one_qubit", {"0": 0.99, "1": 0.95, "2": 0.4}),
        "bringup": _x90_result("bringup", {"0": 0.3, "1": 0.97, "2": 0.96}),
    }
    ctx = StepContext(candidate_qids=["0", "1", "2"])
    for step_id in order:
        ctx.record_step_result(step_id, results[step_id])
    session = cast("ExecutionRuntime", SimpleNamespace(chip_id="64Q"))
    step: FilterByStatus | FilterByMetric = (
        FilterByStatus()
        if kind == "status"
        else FilterByMetric(
            call_id="X90InterleavedRandomizedBenchmarking",
            metric="x90_gate_fidelity",
            threshold=0.9,
        )
    )
    before = CandidateSnapshot.of(ctx)

    ctx = step.execute(session, QubitTargets(["0", "1", "2"]), ctx)

    assert ctx.candidate_qids == kept
    assert step.result_record(before, ctx).source_step == order[-1]
