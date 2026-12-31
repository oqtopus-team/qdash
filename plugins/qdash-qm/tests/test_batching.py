"""QM batching: the QuAM wiring, the batch capability, and simultaneous QUA programs.

A Quantum Machines cluster has no readout MUX. Its backend describes each qubit's controller
ports from the QuAM wiring, measures up to every QuAM qubit in one program, and batches the
tasks that measure simultaneously without being asked; a step's ``batch`` field still decides.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from test_execution_integration import History

from qdash.plugin_sdk import BatchCapability, BatchSpec, RunResult
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.workflow.core import TaskCall
from qdash.workflow.core.operation import HardwareProfile
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.session import ExecutionSession
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.planning import StepPlanInput, plan_from_steps
from qdash.workflow.planning.lowering import task_batch_spec
from qdash.workflow.planning.wiring import load_wiring
from qdash_qm.backend import QMBackend, QuaBatchRequest
from qdash_qm.schedulers import QMTargetPlanner
from qdash_qm.tasks.batch import MAX_QUBITS_PER_PROGRAM, QMBatchResults, QMBatchRunner
from qdash_qm.tasks.measurement import ReadoutClassification
from qdash_qm.tasks.one_qubit_coarse import (
    CheckRabi,
    CheckResonatorSpectroscopy,
    CheckT1,
    CheckT2Echo,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from fake_runner import FakeCluster

    from qdash.plugin_sdk import BaseTask

PROJECT, CHIP, USER = "p", "qm-chip", "alice"
QIDS = ("0", "1")
TASKS: dict[str, type[BaseTask]] = {
    task.name: task for task in (CheckT1, CheckT2Echo, CheckRabi, CheckResonatorSpectroscopy)
}
SIMULTANEOUS = BatchSpec(
    max_targets=MAX_QUBITS_PER_PROGRAM,
    mode="simultaneous",
    target_kind="one_qubit",
    disjoint_resources=False,
)


def test_the_class_alone_describes_no_wiring() -> None:
    assert QMBackend.load_wiring_ir(CHIP) is None


def test_a_backend_describes_each_qubit_s_ports_from_its_quam_wiring(
    make_backend: Callable[..., QMBackend],
) -> None:
    backend = make_backend()

    wiring = backend.load_wiring_ir(CHIP)

    assert wiring is not None
    assert dict(wiring.qubit_resources) == {
        "0": frozenset({"con1/1:out", "con1/2:out"}),
        "1": frozenset({"con1/3:out", "con1/4:out"}),
    }
    assert dict(wiring.mux_resources) == {}
    assert wiring.metadata["source_format"] == "quam"
    # V2 asks the instance, and another chip gets nothing.
    assert load_wiring(backend, CHIP) == wiring
    assert backend.load_wiring_ir("another-chip") is None


def test_port_references_keep_fems_directions_and_mapped_qids(
    make_backend: Callable[..., QMBackend],
) -> None:
    wiring = {
        "wiring": {
            "qubits": {
                "q0": {
                    "xy": {"opx_output": "#/ports/mw_outputs/con1/1/2"},
                    "rr": {
                        "opx_output": "#/ports/mw_outputs/con1/1/1",
                        "opx_input": "#/ports/mw_inputs/con1/1/1",
                    },
                },
                "q1": {
                    "xy": {"opx_output": "#/ports/mw_outputs/con1/2/2"},
                    "rr": {
                        "opx_output": "#/ports/mw_outputs/con1/1/1",
                        "opx_input": "#/ports/mw_inputs/con1/1/1",
                    },
                    "trigger": {"digital_port": "#/ports/digital_outputs/con1/2/1"},
                    "note": "not a port",
                },
            }
        },
        "network": {"host": "127.0.0.1", "cluster_name": "lab_cluster"},
    }
    backend = make_backend(quam_wiring=wiring, qubit_map={"7": "q1"})

    found = backend.load_wiring_ir(CHIP)

    assert found is not None
    assert dict(found.qubit_resources) == {
        "0": frozenset({"con1/1/2:out", "con1/1/1:out", "con1/1/1:in"}),
        "7": frozenset({"con1/2/2:out", "con1/1/1:out", "con1/1/1:in", "con1/2/1:dig"}),
    }
    # The planner hints each qubit by the controller and FEMs of its ports.
    from qdash.plugin_sdk import TargetPlanRequest

    plan = QMTargetPlanner().plan(
        TargetPlanRequest(CHIP, "one_qubit", candidate_targets=("0", "7"), wiring=found)
    )
    assert plan.batch_hints == {"0": "qm:con1/1", "7": "qm:con1/1+con1/2"}


def test_a_state_without_wiring_describes_none(make_backend: Callable[..., QMBackend]) -> None:
    assert make_backend(quam_wiring={}).load_wiring_ir(CHIP) is None


def test_one_program_measures_every_quam_qubit_and_one_coupling(
    make_backend: Callable[..., QMBackend],
) -> None:
    capability = make_backend().get_capability(BatchCapability)

    assert capability == BatchCapability(
        max_one_qubit_batch=2, max_two_qubit_batch=1, auto_batch_modes=frozenset({"simultaneous"})
    )
    assert HardwareProfile.from_capability(capability).max_batch_size == 2
    bounded = make_backend(max_batch_qubits=8).get_capability(BatchCapability)
    assert bounded is not None and bounded.max_targets_for("one_qubit") == 8


@pytest.mark.parametrize("bound", [1, 0, True, 2.5])
def test_max_batch_qubits_must_allow_two_qubits(
    make_backend: Callable[..., QMBackend], bound: object
) -> None:
    with pytest.raises(ValueError, match="max_batch_qubits must be an integer of at least 2"):
        make_backend(max_batch_qubits=bound)


def test_sweep_tasks_measure_simultaneously_and_others_one_qubit_at_a_time() -> None:
    for task in (CheckT1, CheckT2Echo, CheckRabi):
        assert task_batch_spec(task) == SIMULTANEOUS
    for task in (CheckResonatorSpectroscopy, ReadoutClassification):
        assert task_batch_spec(task) is None


def plan_step(
    backend: QMBackend, calls: Sequence[TaskCall], *, batch: bool | None
) -> dict[tuple[str, str], Any]:
    plan = plan_from_steps(
        [StepPlanInput("s", QIDS, tuple(calls), batch=batch)], TASKS, backend=backend
    )
    return {(op.task_name, op.sites[0]): op for op in plan.ops}


def test_a_step_that_leaves_batch_unset_batches_simultaneous_tasks_without_muxes(
    make_backend: Callable[..., QMBackend],
) -> None:
    ops = plan_step(
        make_backend(),
        [TaskCall("CheckT1"), TaskCall("CheckResonatorSpectroscopy")],
        batch=None,
    )

    for qid in QIDS:
        t1 = ops["CheckT1", qid]
        assert t1.fusable and t1.max_batch_size == 2 and not t1.disjoint_resources
        assert t1.batch_hint == "batch:s"
        assert not ops["CheckResonatorSpectroscopy", qid].fusable


def test_a_call_that_refuses_fusion_is_not_batched_unasked(
    make_backend: Callable[..., QMBackend],
) -> None:
    # The backend batches simultaneous runners unasked; the call's own fusable=False holds.
    ops = plan_step(make_backend(), [TaskCall("CheckT1", fusable=False)], batch=None)

    assert not any(op.fusable for op in ops.values())


def test_batch_false_keeps_each_qubit_in_a_program_of_its_own(
    make_backend: Callable[..., QMBackend],
) -> None:
    ops = plan_step(make_backend(), [TaskCall("CheckT1")], batch=False)

    assert not any(op.fusable for op in ops.values())


def test_a_call_that_overrides_inputs_is_not_batched_unasked(
    make_backend: Callable[..., QMBackend],
) -> None:
    call = TaskCall("CheckT1", input={"readout_frequency": 7.1})

    assert not any(op.fusable for op in plan_step(make_backend(), [call], batch=None).values())
    with pytest.raises(ValueError, match="overrides inputs"):
        plan_step(make_backend(), [call], batch=True)


def test_batch_true_requires_a_batchable_task(make_backend: Callable[..., QMBackend]) -> None:
    assert all(
        op.fusable for op in plan_step(make_backend(), [TaskCall("CheckRabi")], batch=True).values()
    )
    with pytest.raises(ValueError, match="CheckResonatorSpectroscopy has no batch execution"):
        plan_step(make_backend(), [TaskCall("CheckResonatorSpectroscopy")], batch=True)


def run_step(backend: QMBackend, calib_dir: Path, *, batch: bool | None) -> tuple[Any, History]:
    """Run CheckT1 on both qubits through Workflow Core V2."""
    store = InMemoryCalibrationStateStore()
    for qid in QIDS:
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {})
    history = History()
    session = ExecutionSession(
        backend,
        state_store=store,
        history=TaskHistoryRecorder(history, InMemoryChipHistoryRepository()),
        username=USER,
        chip_id=CHIP,
        calib_dir=str(calib_dir),
        task_registry=TASKS,
        qid_to_mux={},
    )
    plan = plan_from_steps(
        [StepPlanInput("t1", QIDS, (TaskCall("CheckT1"),), batch=batch)], TASKS, backend=backend
    )
    record = ExecutionRecord.create(
        username=USER,
        execution_id="20261231-001",
        calib_data_path=str(calib_dir),
        chip_id=CHIP,
        project_id=PROJECT,
        repository=InMemoryExecutionRepository(),
    )
    record.save()
    backend.connect()
    try:
        summary = session.run(plan, execution_record=record)
    finally:
        backend.disconnect()
    return summary, history


def test_the_engine_measures_a_step_s_qubits_in_one_program(
    make_backend: Callable[..., QMBackend], cluster: FakeCluster, tmp_path: Path
) -> None:
    summary, history = run_step(make_backend(), tmp_path, batch=None)

    assert summary.status_counts == {"succeeded": 2}
    assert cluster.runs == []
    [batch] = cluster.batches
    assert batch.name == "qm.qua.t1" and batch.qubits == ("q0", "q1")
    t1 = {entry.qid: entry for entry in history.get_all() if entry.name == "CheckT1"}
    assert sorted(t1) == list(QIDS)
    for entry in t1.values():
        assert entry.output_parameters["t1"]["value"] == pytest.approx(40.0, rel=0.1)


def test_the_engine_runs_each_qubit_alone_when_the_step_says_batch_false(
    make_backend: Callable[..., QMBackend], cluster: FakeCluster, tmp_path: Path
) -> None:
    summary, _ = run_step(make_backend(), tmp_path, batch=False)

    assert summary.status_counts == {"succeeded": 2}
    assert cluster.batches == []
    assert sorted(request.qubit for request in cluster.runs) == ["q0", "q1"]


def prepared(task: CheckT1, backend: QMBackend, qids: Sequence[str]) -> QMBatchRunner:
    """The task's runner after the task runner resolved each qid's inputs and runs."""
    runner = task.batch_runner
    for qid in qids:
        runner.resolve_inputs(backend, qid)
        runner.record_run_parameters(qid)
    return runner


def test_qubits_with_their_own_sweep_run_in_programs_of_their_own(
    make_backend: Callable[..., QMBackend], cluster: FakeCluster
) -> None:
    backend = make_backend()
    task = CheckT1()
    runner = task.batch_runner
    for qid, n_avg in (("0", 100), ("1", 200)):
        runner.resolve_inputs(backend, qid)
        task.run_parameters["n_avg"].value = n_avg
        runner.record_run_parameters(qid)
    backend.connect()
    try:
        result = runner.run(backend, list(QIDS))
    finally:
        backend.disconnect()

    assert cluster.batches == []
    assert [(r.qubit, r.parameters["n_avg"]) for r in cluster.runs] == [("q0", 100), ("q1", 200)]
    assert isinstance(result.raw_result, QMBatchResults)
    assert sorted(result.raw_result.results) == list(QIDS)


def test_a_qubit_that_cannot_run_fails_alone(
    make_backend: Callable[..., QMBackend], cluster: FakeCluster
) -> None:
    backend = make_backend()
    task = CheckT1()
    runner = prepared(task, backend, ["0", "1", "9"])
    backend.connect()
    try:
        result = runner.run(backend, ["0", "1", "9"])
        raw = runner.extract_raw_data(backend, ["0", "1", "9"], result)
        missing = runner.postprocess(backend, "9", result)
        measured = runner.postprocess(backend, "1", result)
    finally:
        backend.disconnect()

    [batch] = cluster.batches
    assert batch.qubits == ("q0", "q1")
    assert raw is not None and sorted(raw) == ["0", "1"]
    assert raw["1"][0].target == "q1"
    assert missing is not None and missing.validation_error is not None
    assert "qid '9' has no QuAM qubit" in missing.validation_error
    assert measured is not None and measured.validation_error is None
    assert measured.output_parameters["t1"].value == pytest.approx(40.0, rel=0.1)


def test_the_runner_leaves_a_single_run_s_result_to_the_task(
    make_backend: Callable[..., QMBackend],
) -> None:
    backend = make_backend()
    runner = CheckT1().batch_runner

    assert runner.extract_raw_data(backend, ["0"], RunResult(raw_result=None)) is None
    assert runner.postprocess(backend, "0", RunResult(raw_result=None)) is None


def test_a_batch_request_needs_one_program_over_one_sweep() -> None:
    task = CheckT1()
    first = task.build_request("q0")
    task.run_parameters["delay_range"].value = [16, 4_016, 400]
    other = task.build_request("q1")

    with pytest.raises(ValueError, match="needs one program over one sweep"):
        QuaBatchRequest((first, other), build=task.batch_program([first, other]))
    with pytest.raises(ValueError, match="drives each QuAM qubit once"):
        QuaBatchRequest((first, first), build=task.batch_program([first]))
    with pytest.raises(ValueError, match="at least one request"):
        QuaBatchRequest((), build=task.batch_program([first]))
