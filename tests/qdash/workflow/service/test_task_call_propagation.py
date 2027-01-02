"""Call identity and settings reach every batch of a ``simultaneous_spectroscopy`` step.

The step runs in the session of the run, replaced by a recording fake, so the tests see
exactly which call each target executed, in which order, and with which identity.
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks
from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.calibration_spec import CalibrationSpecTargets
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.barriers import (
    BringUp,
    OneQubit,
    StepContext,
)
from qdash.workflow.service.results import OneQubitResult, QubitCalibData

if TYPE_CHECKING:
    from qdash.workflow.service.runtime import CalibrationRuntime


def _one_qubit(ctx: StepContext, step_id: str) -> OneQubitResult:
    result = ctx.get_step_result(step_id)
    assert isinstance(result, OneQubitResult)
    return result


def _qubit(result: OneQubitResult, qid: str) -> QubitCalibData:
    data = result.get_qubit(qid)
    assert data is not None
    return data


class RecordingSession:
    """Records the calls of each batch and fails where it is told to."""

    def __init__(self) -> None:
        self.log: list[tuple[str, str, str, str]] = []
        self.fail: set[tuple[str, str]] = set()
        self.parameters: dict[str, Any] = {}
        self.ids = itertools.count()

    def execute_task_batch(
        self, task_name: str, qids: list[str], *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, dict[str, Any]]:
        assert invocation.plan_digest == "digest-1"
        results = {}
        self.parameters[invocation.call_id] = parameters
        for qid in qids:
            self.log.append((invocation.step_id, invocation.call_id, task_name, qid))
            failed = (invocation.call_id, qid) in self.fail
            results[qid] = {
                "task_id": f"task-{next(self.ids)}-{qid}-{invocation.call_id}",
                "status": "failed" if failed else "success",
            }
        return results


@pytest.fixture
def recorder() -> RecordingSession:
    return RecordingSession()


def _session(recorder: RecordingSession) -> CalibrationRuntime:
    """The step's runtime, whose batches go to ``recorder``."""
    session = SimpleNamespace(
        username="alice",
        chip_id="64Q",
        backend_name="qubex",
        execution_id="exec-1",
        project_id="project-1",
        task_parameters={},
        plan_digest="digest-1",
        mux_mapping=MuxMapping.legacy(),
        execute_task_batch=recorder.execute_task_batch,
        record_stage_result=lambda *args: None,
    )
    return cast("CalibrationRuntime", session)


def _schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.execution.barriers import one_qubit_strategy

    schedule = SimpleNamespace(
        steps=[
            SimpleNamespace(box_type="A", parallel_qids=["0", "4"], step_index=0),
            SimpleNamespace(box_type="A", parallel_qids=["1", "5"], step_index=1),
        ],
        metadata={},
    )
    scheduler = SimpleNamespace(
        generate_simultaneous_spectroscopy_batches_from_mux=lambda **_: schedule,
    )
    monkeypatch.setattr(one_qubit_strategy, "OneQubitScheduler", lambda **_: scheduler)


def _per_target(log: list[tuple[str, str, str, str]], qid: str) -> list[str]:
    return [call_id for _, call_id, _, target in log if target == qid]


def test_batch_mode_runs_each_call_once_per_batch(
    recorder: RecordingSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("spec_coarse", "4"))
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[
            TaskCall(name="CheckQubitSpectroscopy", call_id="spec_coarse"),
            TaskCall(name="CheckQubitSpectroscopy", call_id="spec_fine", run={"shots": 2048}),
        ],
    )
    ctx = step.execute(
        _session(recorder), CalibrationSpecTargets(qids=["0", "1", "4", "5"]), StepContext()
    )

    # One batch per schedule round and call; qubit 4 leaves after its failed coarse call.
    assert [(call_id, qid) for _, call_id, _, qid in recorder.log] == [
        ("spec_coarse", "0"),
        ("spec_coarse", "4"),
        ("spec_fine", "0"),
        ("spec_coarse", "1"),
        ("spec_coarse", "5"),
        ("spec_fine", "1"),
        ("spec_fine", "5"),
    ]
    result = _one_qubit(ctx, "spectroscopy")
    assert [c.status for c in _qubit(result, "4").calls] == ["failed", "skipped"]
    assert recorder.parameters["spec_fine"]["run"] == {"shots": {"value": 2048}}


@pytest.mark.parametrize("continue_after_missing", [False, True])
def test_batch_missing_target_is_failed_and_obeys_call_policy(
    recorder: RecordingSession,
    monkeypatch: pytest.MonkeyPatch,
    continue_after_missing: bool,
) -> None:
    _schedule(monkeypatch)
    execute_batch = recorder.execute_task_batch

    def incomplete_batch(*args: Any, **kwargs: Any) -> dict[str, dict[str, Any]]:
        results = execute_batch(*args, **kwargs)
        if kwargs["invocation"].call_id == "spec_coarse":
            results.pop("4", None)
        return results

    monkeypatch.setattr(recorder, "execute_task_batch", incomplete_batch)
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[
            TaskCall(
                name="CheckQubitSpectroscopy",
                call_id="spec_coarse",
                on_failure="continue" if continue_after_missing else "stop",
            ),
            TaskCall(name="CheckQubitSpectroscopy", call_id="spec_fine"),
        ],
    )
    ctx = step.execute(_session(recorder), CalibrationSpecTargets(qids=["0", "4"]), StepContext())
    result = ctx.get_step_result("spectroscopy")
    assert isinstance(result, OneQubitResult)
    missing = result.get_qubit("4")
    assert missing is not None
    assert missing.status == "failed"
    assert missing.calls[0].status == "failed"
    assert missing.calls[0].task_id is None
    assert "returned no result for target 4" in (missing.calls[0].error or "")
    assert missing.calls[1].status == ("success" if continue_after_missing else "skipped")
    assert _per_target(recorder.log, "4") == (
        ["spec_coarse", "spec_fine"] if continue_after_missing else ["spec_coarse"]
    )
    unaffected = result.get_qubit("0")
    assert unaffected is not None
    assert [call.status for call in unaffected.calls] == ["success", "success"]


def test_batch_mode_rejects_input_overrides_before_any_batch(
    recorder: RecordingSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[TaskCall(name="CheckQubitSpectroscopy", input={"qubit_frequency": 5.0})],
    )

    with pytest.raises(ValueError, match="calibration input overrides"):
        step.execute(_session(recorder), CalibrationSpecTargets(qids=["0", "1"]), StepContext())
    assert recorder.log == []


def test_stage_runner_batch_carries_measurement_only_calls(
    recorder: RecordingSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[
            TaskCall(
                name="CheckQubitSpectroscopy",
                call_id="spec_measure",
                update_calibration_parameters=False,
            )
        ],
    )

    step.execute(_session(recorder), CalibrationSpecTargets(qids=["0", "1"]), StepContext())

    assert recorder.parameters["spec_measure"]["update_calibration_parameters"] is False


def test_each_call_of_a_hardware_step_keeps_its_own_successes(
    recorder: RecordingSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("fine", "1"))
    step = BringUp(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[TaskCall(name="CheckQubitSpectroscopy", call_id=c) for c in ("coarse", "fine")],
        continue_on_failure=True,
    )

    ctx = step.execute(_session(recorder), CalibrationSpecTargets(mux_ids=[0, 1]), StepContext())

    result = _one_qubit(ctx, "spectroscopy")
    assert sorted(result.call_succeeded_qids("coarse")) == ["0", "1", "4", "5"]
    assert sorted(result.call_succeeded_qids("fine")) == ["0", "4", "5"]
