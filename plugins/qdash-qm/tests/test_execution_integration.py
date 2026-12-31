"""The real QM backend and tasks bring a qubit up through Workflow Core V2.

``ExecutionSession`` schedules resonator spectroscopy, qubit spectroscopy, Rabi, and T1 on
qid 0, and V1's task runner executes them on the offline runner (see
``conftest.make_backend``). Calibration, task history, and the execution record stay in
memory. Each task reads what the one before it wrote through the calibration state store, and
nothing in the run imports Qubex.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from fake_runner import RESONANCE_OFFSET_HZ, RESONATOR_RF_HZ
from isolation import loaded_modules

from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.inmemory.task_result_history import (
    InMemoryTaskResultHistoryRepository,
    TaskResultHistoryEntry,
)
from qdash.workflow.core import PlanBuilder, TaskCall
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.session import ExecutionSession, RunSummary
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.planning import task_spec_from_base_task
from qdash_qm.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckResonatorSpectroscopy,
    CheckT1,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fake_runner import FakeCluster

    from qdash.plugin_sdk import BaseTask
    from qdash.workflow.core.scheduler import Scheduler
    from qdash_qm.backend import QMBackend

PROJECT, CHIP, USER, QID = "p", "qm-chip", "alice", "0"
CHAIN: tuple[type[BaseTask], ...] = (
    CheckResonatorSpectroscopy,
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckT1,
)
TASKS: dict[str, type[BaseTask]] = {task.name: task for task in CHAIN}
TARGET = CalibrationTarget(PROJECT, CHIP, QID, "qubit")


class History(InMemoryTaskResultHistoryRepository):
    """V1's in-memory task history with the lookup these tests read results through."""

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not used by V2 runs."""

    def final(self, name: str) -> TaskResultHistoryEntry:
        return next(e for e in reversed(self.get_all()) if e.name == name and e.qid == QID)


@dataclass
class BringUp:
    summary: RunSummary
    scheduler: Scheduler
    op_ids: dict[str, str]
    store: InMemoryCalibrationStateStore
    history: History


def bring_up(backend: QMBackend, calib_dir: Path) -> BringUp:
    """Run the four-task chain on ``QID`` through V2, starting from an empty calibration."""
    store = InMemoryCalibrationStateStore()
    store.seed(TARGET, {})
    history = History()
    session = ExecutionSession(
        backend,
        state_store=store,
        history=TaskHistoryRecorder(history, InMemoryChipHistoryRepository()),
        username=USER,
        chip_id=CHIP,
        calib_dir=str(calib_dir),
        task_registry=TASKS,
        qid_to_mux={QID: 0},
    )
    # The QM backend declares no session modes, so every task runs in the default one.
    plan = (
        PlanBuilder("v2")
        .add_1q("bring_up", [QID], [TaskCall(name) for name in TASKS])
        .build({name: task_spec_from_base_task(task) for name, task in TASKS.items()})
    )
    record = ExecutionRecord.create(
        username=USER,
        execution_id="20261230-001",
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
    assert session.scheduler is not None
    return BringUp(
        summary=summary,
        scheduler=session.scheduler,
        op_ids={op.task_name: op.op_id for op in plan.ops},
        store=store,
        history=history,
    )


@pytest.fixture
def run(make_backend: Callable[..., QMBackend], tmp_path: Path) -> BringUp:
    return bring_up(make_backend(), tmp_path)


def stored_value(store: InMemoryCalibrationStateStore, name: str) -> Any:
    return (store.read_parameters(TARGET) or {})[name]["value"]


def test_every_task_commits_in_dependency_order(run: BringUp, cluster: FakeCluster) -> None:
    assert run.summary.status_counts == {"succeeded": len(CHAIN)}
    assert run.summary.failed_ops == ()
    assert run.summary.quarantined_resources == ()
    names = {op_id: name for name, op_id in run.op_ids.items()}
    succeeded = [names[e.op_ids[0]] for e in run.scheduler.events.of_kind("succeeded")]
    assert succeeded == list(TASKS)
    assert [request.name for request in cluster.runs] == [
        "qm.qua.resonator_spectroscopy",
        "qm.qua.qubit_spectroscopy",
        "qm.qua.power_rabi",
        "qm.qua.t1",
    ]
    # Each task waits for the one that writes what it reads, not only for its place in line.
    submitted = {names[e.op_ids[0]]: e.detail for e in run.scheduler.events.of_kind("submit")}
    resonator, qubit = (
        run.op_ids["CheckResonatorSpectroscopy"],
        run.op_ids["CheckQubitSpectroscopy"],
    )
    assert resonator in submitted["CheckQubitSpectroscopy"].split(",")
    assert {resonator, qubit} <= set(submitted["CheckRabi"].split(","))
    assert resonator in submitted["CheckT1"].split(",")


def test_each_task_reads_what_the_one_before_it_wrote_to_the_store(
    run: BringUp, cluster: FakeCluster
) -> None:
    readout_ghz = stored_value(run.store, "readout_frequency")
    qubit_ghz = stored_value(run.store, "qubit_frequency")
    assert readout_ghz == pytest.approx((RESONATOR_RF_HZ + RESONANCE_OFFSET_HZ) / 1e9, abs=2e-5)
    for name in ("pi_amplitude", "pi_scale", "rabi_amplitude", "t1"):
        assert stored_value(run.store, name) is not None
    assert (run.store.read_parameters(TARGET) or {})["readout_frequency"]["task_id"] == (
        run.history.final("CheckResonatorSpectroscopy").task_id
    )
    assert (run.store.read_parameters(TARGET) or {})["qubit_frequency"]["task_id"] == (
        run.history.final("CheckQubitSpectroscopy").task_id
    )

    def bound(task: str) -> dict[str, Any]:
        return {
            name: value for (_, name), value in run.scheduler.bound_inputs(run.op_ids[task]).items()
        }

    def history_input(task: str, name: str) -> Any:
        return run.history.final(task).input_parameters[name].value

    assert bound("CheckQubitSpectroscopy") == {"readout_frequency": readout_ghz}
    assert bound("CheckRabi") == {"readout_frequency": readout_ghz, "qubit_frequency": qubit_ghz}
    assert bound("CheckT1") == {"readout_frequency": readout_ghz}
    for task in ("CheckQubitSpectroscopy", "CheckRabi", "CheckT1"):
        assert history_input(task, "readout_frequency") == readout_ghz
    assert history_input("CheckRabi", "qubit_frequency") == qubit_ghz

    # The QUA programs were built for the stored frequencies, converted to Hz.
    spectroscopy, rabi, t1 = cluster.runs[1:]
    for request in (spectroscopy, rabi, t1):
        assert request.parameters["readout_frequency_hz"] == pytest.approx(readout_ghz * 1e9)
    assert rabi.parameters["qubit_frequency_hz"] == pytest.approx(qubit_ghz * 1e9)


# Core's event bus loads the spec module of every enabled ``qdash.plugins`` entry point before
# each task, so a Qubex plugin installed alongside would be imported by discovery alone. The
# script runs as a deployment that enables only the ``qm`` plugin, the way a QM lab runs.
BRING_UP_IN_A_QM_ONLY_DEPLOYMENT = """
import os
import sys
import tempfile
from importlib.metadata import entry_points
from pathlib import Path

others = sorted({ep.name for ep in entry_points(group="qdash.plugins")} - {"qm"})
with tempfile.TemporaryDirectory() as root:
    work = Path(root)
    (work / "config" / "app").mkdir(parents=True)
    (work / "config" / "app" / "plugins.yaml").write_text(
        "plugins: {" + ", ".join(f"{name}: {{enabled: false}}" for name in others) + "}\\n"
    )
    os.environ["QDASH_CONFIG_OVERRIDE_DIR"] = str(work / "config")

    from conftest import build_backend
    from fake_runner import FakeCluster
    from test_execution_integration import CHAIN, bring_up

    (work / "calib").mkdir()
    summary = bring_up(build_backend(FakeCluster()), work / "calib").summary
if summary.status_counts != {"succeeded": len(CHAIN)}:
    sys.exit(f"bring-up did not commit: {summary}")
"""


def test_a_qm_only_bring_up_imports_no_qubex_module() -> None:
    loaded = loaded_modules(BRING_UP_IN_A_QM_ONLY_DEPLOYMENT)

    assert "qdash.workflow.execution.session" in loaded
    assert "qdash_qm.backend" in loaded
    assert sorted(m for m in loaded if m.startswith(("qubex", "qdash_qubex"))) == []
