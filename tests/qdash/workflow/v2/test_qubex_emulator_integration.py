"""Real Qubex tasks on the Qubex emulator backend, run through the V2 ``Runner``.

Only this test module imports the Qubex plugins; the V2 core never does. A core-only
environment without them skips the module.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

pytest.importorskip("qdash_qubex")
pytest.importorskip("qdash_qubex_emulator")

from qdash.plugin_sdk.wiring import wiring_rows_to_ir
from qdash.workflow.v2 import (
    BatchPolicy,
    Device,
    HardwareProfile,
    PlanBuilder,
    Runner,
    RunObserver,
    TaskCall,
    TaskRun,
    WavefrontPolicy,
    device_from_backend,
    plan_from_calls,
    task_spec_from_base_task,
)
from qdash_qubex.tasks.registry import ALL_TASKS as QUBEX_TASKS
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.tasks.registry import ALL_TASKS as EMULATOR_TASKS

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from qdash.plugin_sdk import BaseTask, PostProcessResult
    from qdash.workflow.v2.model import Batch, ParamKey

REGISTRY: dict[str, type[BaseTask]] = {task.name: task for task in (*QUBEX_TASKS, *EMULATOR_TASKS)}
CHAIN = (
    "QubexEmulatorBringUp",
    "CheckChevron",
    "CheckRabi",
    "CreateHPIPulse",
    "CreatePIPulse",
    "CheckT1",
    "CheckT2Echo",
    "CheckRamsey",
)
CALIBRATED = (
    "qubit_frequency",
    "rabi_frequency",
    "hpi_amplitude",
    "pi_amplitude",
    "t1",
    "t2_echo",
    "t2_star",
)


@pytest.fixture(autouse=True)
def _no_figure_rendering(monkeypatch: pytest.MonkeyPatch) -> None:
    # Qubex fitting calls fig.show(); a discoverable browser renderer would block.
    import plotly.io

    monkeypatch.setattr(plotly.io.renderers, "default", "")


def emulator(qids: list[str], tmp_path: Path) -> QubexEmulatorBackend:
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": qids,
            "chip_id": "16Q",
            "project_id": "demo",
            "note_path": str(tmp_path / "calib_note.json"),
            "classifier_dir": str(tmp_path / "classifier"),
        }
    )
    backend.connect()
    return backend


class Recorder(RunObserver):
    def __init__(self) -> None:
        self.batches: list[tuple[str, ...]] = []
        self.results: list[tuple[str, int, dict[ParamKey, Any]]] = []
        self.errors: list[str] = []

    @override
    def on_batch_start(self, batch: Batch, now: float) -> None:
        self.batches.append(batch.op_ids)

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        self.results.append((op.op_id, len(result.figures), dict(committed)))

    @override
    def on_task_error(
        self, op: TaskRun, target: str, error: str, *, ambiguous: bool, now: float
    ) -> None:
        self.errors.append(f"{op.op_id}: {error}")


def test_the_full_one_qubit_chain_calibrates_two_qubits(tmp_path: Path) -> None:
    qids = ["0", "1"]
    backend = emulator(qids, tmp_path)
    recorder = Recorder()
    runner = Runner(
        device_from_backend(backend, {"0": 0, "1": 0}, chip_id="16Q"),
        backend,
        REGISTRY,
        policy=WavefrontPolicy(),
        observers=[recorder],
    )
    plan = plan_from_calls(qids, [TaskCall(name) for name in CHAIN], REGISTRY, backend=backend)
    summary = runner.run(plan)
    assert summary.status_counts == {"committed": 16}, summary.errors
    assert summary.failed_ops == ()
    assert recorder.errors == []
    for qid in qids:
        for name in CALIBRATED:
            value = summary.final_values[(qid, name)]
            assert isinstance(value, int | float) and math.isfinite(value), (qid, name, value)
    assert len(recorder.batches) == summary.batches_executed == 16
    assert len(recorder.results) == 16
    assert all(committed for _op, _figures, committed in recorder.results)
    assert any(figures > 0 for _op, figures, _committed in recorder.results)
    chevron = runner.store.current(("0", "qubit_frequency"))
    assert chevron is not None and chevron.invalidated_by is None


def test_fused_batches_span_two_muxes(tmp_path: Path) -> None:
    qids = ["0", "1", "4", "5"]
    backend = emulator(qids, tmp_path)
    wiring = wiring_rows_to_ir(
        [
            {"mux": 0, "read_out": "R21B-1", "ctrl": ["Q73A-1"]},
            {"mux": 1, "read_out": "R22B-1", "ctrl": ["Q74A-1"]},
        ]
    )
    device = Device.from_wiring_ir(wiring, {"0": 0, "1": 0, "4": 1, "5": 1})
    names = ("QubexEmulatorBringUp", "CheckChevron", "CheckRabi", "CreateHPIPulse")
    builder = PlanBuilder("fused")
    for name in names:
        builder.add_1q(name.lower(), qids, [TaskCall(name)])
    plan = builder.build({name: task_spec_from_base_task(REGISTRY[name]) for name in names})
    runner = Runner(
        device,
        backend,
        REGISTRY,
        profile=HardwareProfile("emu", max_batch_size=8),
        policy=BatchPolicy(),
    )
    summary = runner.run(plan)
    assert summary.status_counts == {"committed": 16}, summary.errors
    assert summary.batches_executed < len(plan.ops)
    engine = runner.engine
    assert engine is not None
    fused = [e.op_ids for e in engine.events.of_kind("admit") if len(e.op_ids) > 1]
    assert {tuple(i.split(":")[0] for i in ids) for ids in fused} == {
        ("checkrabi",) * 4,
        ("createhpipulse",) * 4,
    }
    for qid in qids:
        assert math.isfinite(summary.final_values[(qid, "hpi_amplitude")])


def test_a_probe_call_measures_without_storing(tmp_path: Path) -> None:
    backend = emulator(["0"], tmp_path)
    recorder = Recorder()
    runner = Runner(
        device_from_backend(backend, {"0": 0}),
        backend,
        REGISTRY,
        observers=[recorder],
    )
    runner.run(plan_from_calls(["0"], [TaskCall("QubexEmulatorBringUp")], REGISTRY))
    before = runner.store.values()
    probe = TaskCall("CheckChevron", update_params=False)
    summary = runner.run(plan_from_calls(["0"], [probe], REGISTRY, step_id="probe"))
    assert summary.status_counts == {"committed": 1}
    assert runner.store.values() == before
    op_id, _figures, committed = recorder.results[-1]
    assert (op_id, committed) == ("probe:CheckChevron@0", {})
    assert math.isfinite(summary.measured["probe:CheckChevron@0"]["qubit_frequency"])
