from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.barriers.one_qubit import OneQubit

if TYPE_CHECKING:
    from qdash.workflow.service.runtime import CalibrationRuntime


def test_hardware_mode_qubit_targets_use_scheduled_strategy(monkeypatch) -> None:
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.service.barriers import StepContext

    calls = []

    class FakeStrategy:
        def execute(self, session, config):
            calls.append(config)
            return {"scheduled": {"1": {"status": "success"}, "4": {"status": "success"}}}

    monkeypatch.setattr(
        "qdash.workflow.execution.barriers.one_qubit_strategy.get_one_qubit_strategy",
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
        execution_mode="simultaneous_spectroscopy",
        continue_on_failure=True,
    )

    step.execute(
        cast("CalibrationRuntime", session), CalibrationSpecTargets(qids=["1", "4"]), StepContext()
    )

    assert len(calls) == 1
    assert calls[0].mux_ids == [0, 1]
    assert calls[0].qids == ["1", "4"]
    assert calls[0].tasks == ["Configure", "CheckRabi"]
    assert calls[0].plan.continue_on_failure is True
    assert [call.on_failure for call in calls[0].plan.calls] == ["stop", None]


def test_hardware_mode_qubit_targets_keep_their_order(monkeypatch) -> None:
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.service.barriers import StepContext

    calls = []

    class FakeStrategy:
        def execute(self, session, config):
            calls.append(config)
            return {"scheduled": {"2": {"status": "success"}, "5": {"status": "success"}}}

    monkeypatch.setattr(
        "qdash.workflow.execution.barriers.one_qubit_strategy.get_one_qubit_strategy",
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
    step = OneQubit(execution_mode="simultaneous_spectroscopy", tasks=[TaskCall(name="CheckRabi")])

    step.execute(
        cast("CalibrationRuntime", session), CalibrationSpecTargets(qids=["2", "5"]), StepContext()
    )

    assert len(calls) == 1
    assert calls[0].mux_ids == [0, 1]
    assert calls[0].qids == ["2", "5"]
    assert calls[0].tasks == ["CheckRabi"]


@pytest.mark.parametrize("kept", [[], ["1"]])
def test_a_hardware_mode_step_runs_on_the_filtered_candidates(monkeypatch, kept) -> None:
    from unittest.mock import MagicMock

    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.service.barriers import StepContext
    from qdash.workflow.service.results import FilterResult, OneQubitResult

    ctx = StepContext(candidate_qids=kept)
    ctx.filters.append(
        FilterResult(
            input_qids=["0", "1"],
            output_qids=kept,
            filter_criteria="one_qubit_check: status == success",
        )
    )
    session = cast("CalibrationRuntime", SimpleNamespace(chip_id="64Q"))
    targets = CalibrationSpecTargets(qids=["0", "1"])
    execute = MagicMock(return_value={})
    step = OneQubit(
        step_id="one_qubit_fine_tune",
        tasks=[TaskCall(name="CheckRabi")],
        execution_mode="simultaneous_spectroscopy",
    )
    monkeypatch.setattr(step, "_execute_scheduled", execute)

    step.execute(session, targets, ctx)

    # The step runs on the filtered candidates, not the pipeline targets, and
    # skips the hardware when the filter left none.
    if kept:
        assert execute.call_args.args[1] == kept
    else:
        execute.assert_not_called()
    result = ctx.get_step_result("one_qubit_fine_tune")
    assert isinstance(result, OneQubitResult)
    assert result.qubits == {}
    assert ctx.get_latest_one_qubit_result() is result
