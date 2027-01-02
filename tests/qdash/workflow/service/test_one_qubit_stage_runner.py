from types import SimpleNamespace
from typing import Any, cast

import pytest

from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.execution.barriers.one_qubit_layout.types import (
    MuxBatchScheduleResult,
    MuxBatchStepInfo,
)
from qdash.workflow.execution.barriers.one_qubit_strategy import OneQubitStageRunner
from qdash.workflow.execution.call_types import CallResultDict
from qdash.workflow.service.runtime import CalibrationRuntime


def _plan(*calls: TaskCall) -> StepCalls:
    return StepCalls(step_id="spectroscopy", calls=normalize_calls(calls))


def _session(backend_name: str = "qubex") -> CalibrationRuntime:
    return cast(
        "CalibrationRuntime",
        SimpleNamespace(
            username="alice",
            chip_id="144Q-test",
            backend_name=backend_name,
            project_id="project-1",
            default_run_parameters={"interval": {"value": 1024}},
            task_parameters={"CreateHPIPulse": {"run": {"hpi_duration": {"value": 52}}}},
            tags=["tag-1"],
            note={"kind": "test"},
            worker_session_opener=object(),
        ),
    )


def _batch_schedule(*steps: list[str]) -> MuxBatchScheduleResult:
    return MuxBatchScheduleResult(
        steps=[
            MuxBatchStepInfo(step_index=index, box_type="A", parallel_batches=[qids])
            for index, qids in enumerate(steps)
        ],
        metadata={},
        mux_box_map={},
        qid_to_mux={},
    )


def _task_id(call: CallResultDict) -> str | None:
    return call.get("task_id") if call["status"] != "skipped" else None


class FakeBatchSession:
    def __init__(self, failures: dict[str, set[str]] | None = None) -> None:
        self.calls: list[tuple[str, list[str], str]] = []
        self.failures = failures or {}

    def execute_task_batch(
        self, task_name: str, qids: list[str], *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, dict[str, Any]]:
        self.calls.append((task_name, qids, invocation.call_id))
        failed = self.failures.get(invocation.call_id, set())
        return {
            qid: {
                "task_id": f"{invocation.call_id}-{qid}",
                "status": "failed" if qid in failed else "success",
                **({"error": "fit failed"} if qid in failed else {}),
            }
            for qid in qids
        }


def test_execute_simultaneous_spectroscopy_schedule_batches_current_session() -> None:
    session = FakeBatchSession()
    runner = OneQubitStageRunner(cast("CalibrationRuntime", session))
    schedule = _batch_schedule(["0", "4"], ["1", "5"])

    result = runner.execute_simultaneous_spectroscopy_schedule(
        schedule,
        plan=_plan(TaskCall(name="CheckSimultaneousQubitSpectroscopy")),
        allowed_qids=["0", "5"],
    )

    assert session.calls == [
        ("CheckSimultaneousQubitSpectroscopy", ["0"], "CheckSimultaneousQubitSpectroscopy"),
        ("CheckSimultaneousQubitSpectroscopy", ["5"], "CheckSimultaneousQubitSpectroscopy"),
    ]
    assert _task_id(result["step_0"]["0"]["calls"][0]) == "CheckSimultaneousQubitSpectroscopy-0"
    assert result["step_1"]["5"]["status"] == "success"


def test_batch_repeats_a_call_per_batch_and_stops_only_the_failed_qubit() -> None:
    session = FakeBatchSession(failures={"coarse": {"0"}})
    runner = OneQubitStageRunner(cast("CalibrationRuntime", session))
    schedule = _batch_schedule(["0", "4"])

    result = runner.execute_simultaneous_spectroscopy_schedule(
        schedule,
        plan=_plan(
            TaskCall(name="CheckQubitSpectroscopy", call_id="coarse"),
            TaskCall(name="CheckQubitSpectroscopy", call_id="fine", run={"shots": 2048}),
        ),
    )

    # Each call is one batch over the qubits still running; qubit 0 stopped after coarse.
    assert session.calls == [
        ("CheckQubitSpectroscopy", ["0", "4"], "coarse"),
        ("CheckQubitSpectroscopy", ["4"], "fine"),
    ]
    qubit0 = result["step_0"]["0"]
    qubit4 = result["step_0"]["4"]
    assert [(c["call_id"], c["status"]) for c in qubit0["calls"]] == [
        ("coarse", "failed"),
        ("fine", "skipped"),
    ]
    assert _task_id(qubit0["calls"][0]) == "coarse-0"
    assert [_task_id(c) for c in qubit4["calls"]] == ["coarse-4", "fine-4"]
    assert (qubit0["status"], qubit4["status"]) == ("failed", "success")


def test_batch_preflight_rejects_input_overrides_and_non_batch_tasks(monkeypatch: Any) -> None:
    runner = OneQubitStageRunner(_session())
    monkeypatch.setattr(
        "qdash.workflow.execution.barriers.mux_execution.batch_capable_tasks",
        lambda backend: {"CheckQubitSpectroscopy": True, "CheckRabi": False},
    )

    with pytest.raises(ValueError, match="cannot run this step") as error:
        runner.preflight_batch(
            _plan(
                TaskCall(name="CheckQubitSpectroscopy", input={"qubit_frequency": 5.0}),
                TaskCall(name="CheckRabi"),
            )
        )

    message = str(error.value)
    assert "spectroscopy.CheckQubitSpectroscopy" in message
    assert "calibration input overrides (qubit_frequency)" in message
    assert "spectroscopy.CheckRabi (CheckRabi): task does not support batch execution" in message
    runner.preflight_batch(_plan(TaskCall(name="CheckQubitSpectroscopy", run={"shots": 1})))


@pytest.mark.parametrize("task_name", ["CheckResonatorQubitMapping", "CheckResonatorSpectroscopy"])
def test_batch_preflight_rejects_mux_level_tasks(task_name: str) -> None:
    import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks

    runner = OneQubitStageRunner(_session())

    with pytest.raises(ValueError, match="cannot run this step") as error:
        runner.preflight_batch(
            _plan(TaskCall(name="CheckQubitSpectroscopy"), TaskCall(name=task_name))
        )

    message = str(error.value)
    assert f"spectroscopy.{task_name} ({task_name}): task is MUX-level" in message
    assert "execution_mode parallel_batch or auto" in message
    assert "CheckQubitSpectroscopy (CheckQubitSpectroscopy)" not in message


def test_batch_capable_tasks_reads_the_task_registry() -> None:
    import qdash_qubex.tasks  # noqa: F401
    from qdash.workflow.execution.barriers.mux_execution import batch_capable_tasks

    capable = batch_capable_tasks("qubex")
    assert capable["CheckQubitSpectroscopy"] is True
    assert capable["CheckRabi"] is True
    assert capable["ReadoutClassification"] is True
    assert capable["X180InterleavedRandomizedBenchmarking"] is False


def test_fake_batch_preflight_rejects_a_task_without_a_batch_runner() -> None:
    from qdash.workflow.calibtasks import backend_tasks
    from qdash.workflow.execution.barriers.mux_execution import batch_capable_tasks

    bring_up = backend_tasks("qubex_emulator")["QubexEmulatorBringUp"]
    assert bring_up.supports_batch_run() is False
    assert batch_capable_tasks("qubex_emulator")["QubexEmulatorBringUp"] is False
    runner = OneQubitStageRunner(_session("qubex_emulator"))
    with pytest.raises(ValueError, match=r"QubexEmulatorBringUp.*does not support batch execution"):
        runner.preflight_batch(_plan(TaskCall(name="QubexEmulatorBringUp")))


@pytest.mark.parametrize("step_kind", ["BringUp", "OneQubit"])
def test_step_preflight_rejects_a_mux_level_simultaneous_spectroscopy_plan(
    monkeypatch: Any, step_kind: str
) -> None:
    import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks
    from qdash.workflow.service import barriers

    session = SimpleNamespace(backend_name="qubex", task_parameters={})
    step_class = getattr(barriers, step_kind)
    bad = step_class(
        execution_mode="simultaneous_spectroscopy",
        tasks=[TaskCall(name="CheckResonatorQubitMapping")],
    )
    ok = step_class(
        execution_mode="simultaneous_spectroscopy",
        tasks=[TaskCall(name="CheckQubitSpectroscopy")],
    )
    for step in (bad, ok):
        monkeypatch.setattr(step, "step_calls", lambda _session, step=step: _plan(*step.tasks))

    ok.preflight(cast("CalibrationRuntime", session))
    with pytest.raises(ValueError, match=r"CheckResonatorQubitMapping\): task is MUX-level"):
        bad.preflight(cast("CalibrationRuntime", session))
