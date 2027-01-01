"""The real Qubex backends batch as their ``BatchCapability`` says, through the workflow engine.

The capability a backend instance reports is the one the engine sizes batches by, so an
instance that drops its class's ``BatchCapability`` silently runs every target alone. These
tests read it from real ``QubexBackend`` and ``QubexEmulatorBackend`` instances, then run a
``CheckRabi`` step on the in-process simulator through the engine as a run does: the backend's
capability, ``lower_calibration_spec``, the engine's batches, and V1's task runner. Qubits
sit on four different MUXes, as Qubex's runners measure at most one qubit per MUX per call.

A last test runs a Ramsey between a pulse calibration and a measurement with that pulse.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import BatchCapability, ChipSetupRequest, TaskTypes
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.inmemory.task_result_history import InMemoryTaskResultHistoryRepository
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.session import (
    ExecutionSession,
    HistoryTaskResultProvider,
    RunSummary,
)
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.planning.graph import (
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.config import paths as qubex_paths
from qdash_qubex.config.chip_setup import QubexChipSetup
from qdash_qubex.tasks._multiplexed.two_qubit import TwoQubitBatchRunner
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.device import (
    EMULATOR_QUBIT_FREQUENCIES,
    EMULATOR_READOUT_FREQUENCIES,
    emulator_device_value,
)
from qdash_qubex_emulator.manifest import EMULATOR_PRESET

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import BaseBackend

CHIP, PROJECT, USER = "emu-16q", "project", "alice"
QIDS = ("0", "4", "8", "12")
"""One qubit on each MUX of the 16-qubit emulator device (four qubits per MUX)."""
QUBEX_BATCHES = BatchCapability(
    max_one_qubit_batch=16, max_two_qubit_batch=8, auto_batch_modes=frozenset()
)


class History(InMemoryTaskResultHistoryRepository):
    """The in-memory task history, with the source lookup the engine never uses.

    It also serves the saved results by task ID: a pulse calibration checks the readout
    duration of the Rabi result it normalizes with.
    """

    def __init__(self) -> None:
        super().__init__()
        self.saved: dict[str, BaseTaskResultModel] = {}

    @override
    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        super().save(task, execution_model)
        self.saved[task.task_id] = task

    def find_by_task_id(self, *, project_id: str, task_id: str) -> Any:
        return self.saved.get(task_id)

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not used by these runs."""


@pytest.mark.parametrize(
    "backend",
    [
        QubexBackend({}),
        QubexEmulatorBackend({"task_type": "qubit", "qids": list(QIDS), "chip_id": CHIP}),
    ],
    ids=["qubex", "qubex_emulator"],
)
def test_a_backend_instance_keeps_every_capability_its_class_declares(
    backend: BaseBackend,
) -> None:
    assert backend.get_capability(BatchCapability) == QUBEX_BATCHES
    found = backend.get_capabilities()
    for declared in type(backend).capabilities:
        assert any(isinstance(capability, type(declared)) for capability in found), declared


def test_a_qubex_two_qubit_runner_measures_its_couplings_one_after_another() -> None:
    runners = []
    for task_cls in dict(backend_tasks("qubex")).values():
        if task_cls.task_type != TaskTypes.COUPLING or not task_cls.supports_batch_run():
            continue
        runner = task_cls().batch_runner
        if isinstance(runner, TwoQubitBatchRunner) and runner.measures_each_qubit:
            runners.append((task_cls.name, runner.batch_spec))

    assert runners, "no Qubex coupling task batches its couplings"
    for name, spec in runners:
        # Measured in turn in one session: never taken for one simultaneous acquisition.
        assert (spec.mode, spec.target_kind) == ("session_sequential", "two_qubit"), name


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_rabi_measures_its_qubits_in_one_simultaneous_acquisition(backend: str) -> None:
    runner = dict(backend_tasks(backend))["CheckRabi"]().batch_runner

    assert runner is not None
    spec = runner.batch_spec
    assert (spec.mode, spec.target_kind) == ("simultaneous", "one_qubit")


TWO_QUBIT_BATCHED = (
    "CheckBellState",
    "CheckBellStateTomography",
    "CheckJAZZ",
    "CheckZX90",
    "ZX90InterleavedRandomizedBenchmarking",
)
"""The Qubex coupling tasks that batch their couplings, measured one after another."""


@pytest.mark.parametrize("name", TWO_QUBIT_BATCHED)
def test_a_two_qubit_task_measures_its_couplings_one_after_another(name: str) -> None:
    runner = dict(backend_tasks("qubex"))[name]().batch_runner

    assert runner is not None
    spec = runner.batch_spec
    # Measured in turn in one session: never taken for one simultaneous acquisition.
    assert (spec.mode, spec.target_kind) == ("session_sequential", "two_qubit")


@pytest.fixture
def emulator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[QubexEmulatorBackend]:
    """A connected emulator on a 16-qubit device whose configuration tree, wiring included,
    is the emulator preset's, as creating the chip writes it."""
    root = tmp_path / "qubex-config"
    (root / CHIP).mkdir(parents=True)
    request = ChipSetupRequest(chip_id=CHIP, n_qubits=16, backend_label="Qubex emulator")
    QubexChipSetup().write_preset(root / CHIP, request, EMULATOR_PRESET)
    monkeypatch.setattr(
        qubex_paths, "_default_qubex_paths", qubex_paths.QubexPaths(config_base=root)
    )
    backend = QubexEmulatorBackend(
        {"task_type": "qubit", "qids": list(QIDS), "chip_id": CHIP, "project_id": PROJECT}
    )
    backend.connect()
    try:
        yield backend
    finally:
        backend.disconnect()


def run_rabi(backend: QubexEmulatorBackend, tmp_path: Path, batch: bool | None) -> RunSummary:
    """Run a CheckRabi step on ``QIDS`` through the engine, ``batch`` as the step sets it."""
    summary, _ = run_tasks(backend, tmp_path, ["CheckRabi"], batch)
    return summary


def run_tasks(
    backend: QubexEmulatorBackend, tmp_path: Path, tasks: list[str], batch: bool | None = None
) -> tuple[RunSummary, ExecutionSession]:
    """Run a step of ``tasks`` on ``QIDS`` through the engine, on a session of its own."""
    registry = dict(backend_tasks("qubex_emulator"))
    qid_to_mux = {qid: int(qid) // 4 for qid in QIDS}
    step: dict[str, Any] = {
        "type": "OneQubit",
        "step_id": "step",
        "tasks": [{"name": name} for name in tasks],
    }
    if batch is not None:
        step["batch"] = batch
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(QIDS)}, "steps": [step]}
    )
    planning = PlanningContext(
        chip_id=CHIP,
        candidate_qids=frozenset(QIDS),
        qid_to_mux=qid_to_mux,
        calibration_state={},
        backend=type(backend),
    )
    segments = lower_calibration_spec(
        spec, step_targets={}, task_registry=registry, backend=backend, planning=planning
    )
    [segment] = [s for s in segments if isinstance(s, CalibrationSegment)]
    store = InMemoryCalibrationStateStore()
    for qid in QIDS:
        index = int(qid)
        frequency = emulator_device_value(EMULATOR_QUBIT_FREQUENCIES, index)
        readout = emulator_device_value(EMULATOR_READOUT_FREQUENCIES, index)
        store.seed(
            CalibrationTarget(PROJECT, CHIP, qid, "qubit"),
            {
                "control_frequency": {"value": frequency, "unit": "GHz"},
                "readout_frequency": {"value": readout, "unit": "GHz"},
                "readout_amplitude": {"value": 0.1, "unit": "a.u."},
            },
        )
    history = History()
    session = ExecutionSession(
        backend,
        state_store=store,
        history=TaskHistoryRecorder(history, InMemoryChipHistoryRepository(), None),
        username=USER,
        chip_id=CHIP,
        calib_dir=str(tmp_path),
        task_registry=registry,
        qid_to_mux=qid_to_mux,
        task_result_provider=HistoryTaskResultProvider(history, PROJECT),
    )
    # The session sizes its batches by the backend instance's own capability.
    assert session.profile.max_one_qubit_batch == 16
    assert session.profile.max_two_qubit_batch == 8
    record = ExecutionRecord.create(
        username=USER,
        execution_id="20261231-001",
        calib_data_path=str(tmp_path),
        chip_id=CHIP,
        project_id=PROJECT,
        repository=InMemoryExecutionRepository(),
    )
    record.save()
    return session.run(segment.plan, execution_record=record), session


@pytest.mark.parametrize(
    ("batch", "calls"),
    [(True, 1), (False, 4), (None, 4)],
    ids=["batch-true", "batch-false", "batch-unset"],
)
def test_the_emulator_batches_a_step_only_when_it_asks(
    emulator: QubexEmulatorBackend, tmp_path: Path, batch: bool | None, calls: int
) -> None:
    summary = run_rabi(emulator, tmp_path, batch)

    assert summary.status_counts == {"succeeded": len(QIDS)}, summary.errors
    # batch=true: the four qubits, on four MUXes, share one call; otherwise one call each
    # (Qubex batches nothing unasked).
    assert summary.batches_executed == calls


def test_an_echo_runs_after_the_ramsey_that_refined_the_frequency_of_its_pulse(
    emulator: QubexEmulatorBackend, tmp_path: Path
) -> None:
    tasks = ["CheckRabi", "CreatePIPulse", "CreateHPIPulse", "CheckRamsey", "CheckT2Echo"]

    summary, session = run_tasks(emulator, tmp_path, tasks)

    assert summary.ok, summary.errors
    assert summary.status_counts == {"succeeded": len(tasks) * len(QIDS)}
    for qid in QIDS:
        pulse = session.store.current((qid, "hpi_amplitude"))
        frequency = session.store.current((qid, "control_frequency"))
        assert pulse is not None and frequency is not None
        # The Ramsey moved the frequency on; the pulse still records the one it was made at.
        assert frequency.source_op_id == f"step:CheckRamsey@{qid}"
        assert pulse.dependency_versions[qid, "control_frequency"] == frequency.version - 1
        assert pulse.invalidated_by is None
