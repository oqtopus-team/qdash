"""Batch execution of CheckQubitSpectroscopy with and without qubit multiplexing."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import RunParameterModel
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash_qubex.tasks._runtime import batch_inputs
from qdash_qubex.tasks.cw import check_qubit_spectroscopy
from qdash_qubex.tasks.cw._qubit_spectroscopy import (
    analysis as qubit_spectroscopy_analysis,
)
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

BOX_RANGE = (3.0, 5.75, 0.005)


class FakeExperiment:
    def __init__(self) -> None:
        self.calib_note = SimpleNamespace(save=lambda: None)
        box = SimpleNamespace(traits=SimpleNamespace(default_control_frequency_range=BOX_RANGE))
        self.ctx = SimpleNamespace(
            experiment_system=SimpleNamespace(get_control_box_for_qubit=lambda _label: box)
        )
        self.spectroscopy_calls: list[dict[str, Any]] = []

    def get_qubit_label(self, qid: int) -> str:
        return f"Q{qid:02d}"

    def qubit_spectroscopy(self, label: str, **kwargs: Any) -> dict[str, Any]:
        self.spectroscopy_calls.append({"label": label, **kwargs})
        return {"fig": go.Figure()}


class FakeBackend:
    def __init__(self, exp: FakeExperiment, mapping: MuxMapping | None = None) -> None:
        self.exp = exp
        self.mapping = mapping or MuxMapping.legacy()
        self.config: dict[str, Any] = {}

    def get_instance(self) -> FakeExperiment:
        return self.exp

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        return self.mapping


def _calibration(qid: str) -> dict[str, Any]:
    index = int(qid)
    return {
        "readout_frequency": {"value": 10.0 + 0.05 * index, "unit": "GHz"},
        "readout_amplitude": {"value": 0.01 * (index + 1), "unit": "a.u."},
        "qubit_frequency_window_min": {"value": 4.0 + 0.1 * index, "unit": "GHz"},
        "qubit_frequency_window_max": {"value": 4.4 + 0.1 * index, "unit": "GHz"},
    }


def _task(monkeypatch: pytest.MonkeyPatch, *, multiplex: bool = True):
    task = CheckQubitSpectroscopy()
    task.run_parameters["multiplex_qubits"] = RunParameterModel(value=multiplex, value_type="bool")
    calibrations = {qid: _calibration(qid) for qid in ("0", "1", "2", "3", "4")}
    monkeypatch.setattr(
        batch_inputs, "stored_calibration", lambda _backend, qid: calibrations.get(qid, {})
    )
    return task, calibrations


def _fake_shim(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def run(exp: Any, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append({"exp": exp, "targets": list(targets), **kwargs})
        return {label: {"fig": go.Figure()} for label in targets}

    monkeypatch.setattr(check_qubit_spectroscopy, "multiplexed_multi_qubit_spectroscopy", run)
    return calls


def _run(task: CheckQubitSpectroscopy, backend: Any, qids: list[str]) -> Any:
    """Resolve each qid's inputs and run parameters, then run the batch, as the executor does."""
    for qid in qids:
        task.prepare_batch_inputs(cast("QubexBackend", backend), qid)
        task.resolve_run_parameters(cast("QubexBackend", backend), qid)
    return task.batch_run(cast("QubexBackend", backend), qids)


def test_multiplexing_is_off_by_default() -> None:
    spec = CheckQubitSpectroscopy.run_spec
    assert spec["multiplex_qubits"].default is False
    assert spec["max_readout_span_ghz"].default is None
    assert spec["allow_adjacent_multiplex"].default is False


def test_batch_run_scans_each_mux_with_its_own_inputs(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch)
    calibrations["2"]["resonator_frequency"] = calibrations["2"].pop("readout_frequency")
    calls = _fake_shim(monkeypatch)
    exp = FakeExperiment()
    monkeypatch.setattr(task, "_recover_f01", lambda _exp, _qid, _label, result, **_kw: result)

    result = _run(task, FakeBackend(exp), ["0", "1", "2", "3", "4"])

    assert [call["targets"] for call in calls] == [["Q00", "Q01", "Q02", "Q03"], ["Q04"]]
    call = calls[0]
    assert call["exp"] is exp
    assert call["readout_frequencies"] == pytest.approx(
        {"Q00": 10.0, "Q01": 10.05, "Q02": 10.1, "Q03": 10.15}
    )
    assert call["readout_amplitudes"]["Q03"] == pytest.approx(0.04)
    assert call["mux_slots"] == {"Q00": 0, "Q01": 1, "Q02": 2, "Q03": 3}
    assert calls[1]["mux_slots"] == {"Q04": 0}
    # Each sweep is its own window snapped to the control box grid.
    np.testing.assert_allclose(call["frequency_ranges"]["Q00"], np.arange(4.0, 4.4, 0.005))
    np.testing.assert_allclose(call["frequency_ranges"]["Q03"], np.arange(4.3, 4.7, 0.005))
    assert task._resolved_frequency_ranges["3"] == pytest.approx((4.3, 4.7, 0.005))
    np.testing.assert_allclose(call["power_range"], np.arange(-60, 0, 5))
    assert call["shots"] == 1024
    assert call["interval"] == pytest.approx(1024.0)
    assert call["simultaneous_drive"] is True
    assert call["max_readout_span_ghz"] == pytest.approx(0.375)
    assert call["allow_adjacent"] is False
    assert exp.spectroscopy_calls == []
    assert set(result.raw_result) == {"Q00", "Q01", "Q02", "Q03", "Q04"}


def test_qubit_without_window_scans_the_control_box_default(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch)
    del calibrations["1"]["qubit_frequency_window_min"]
    calls = _fake_shim(monkeypatch)

    _run(task, FakeBackend(FakeExperiment()), ["0", "1"])

    np.testing.assert_allclose(calls[0]["frequency_ranges"]["Q01"], np.arange(*BOX_RANGE))
    assert task._search_window("1") == pytest.approx((3.0, 5.745))


def test_explicit_frequency_range_is_scanned_for_every_qubit(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    task.run_parameters["frequency_range"].value = (4.5, 4.6, 0.01)
    calls = _fake_shim(monkeypatch)

    _run(task, FakeBackend(FakeExperiment()), ["0", "1"])

    for label in ("Q00", "Q01"):
        np.testing.assert_allclose(calls[0]["frequency_ranges"][label], np.arange(4.5, 4.6, 0.01))
    assert task._resolved_frequency_ranges == {}


def test_drive_context_isolates_quel3_ports_only_on_quel3(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    calls = _fake_shim(monkeypatch)

    _run(task, FakeBackend(FakeExperiment()), ["0", "3"])

    # A non-QuEL-3 experiment leaves the ports untouched.
    with calls[0]["drive_context"](["Q00", "Q03"]):
        pass


def _f01(frequency: float) -> SimpleNamespace:
    return SimpleNamespace(
        f01=SimpleNamespace(frequency=frequency, repr_db=-20.0, quality_level=4),
        f12=None,
        anharmonicity=None,
    )


def test_postprocess_uses_each_qubits_window(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    _fake_shim(monkeypatch)
    monkeypatch.setattr(
        qubit_spectroscopy_analysis,
        "estimate_qubit_frequency_from_figure",
        lambda *_args, **_kwargs: _f01(4.401),
    )
    monkeypatch.setattr(
        qubit_spectroscopy_analysis,
        "create_qubit_marked_figure",
        lambda *_args, **_kwargs: go.Figure(),
    )
    backend = FakeBackend(FakeExperiment())
    run_result = _run(task, backend, ["0", "1"])

    # 4.401 GHz sits at the edge of Q00's [4.0, 4.4] window, inside Q01's [4.1, 4.5].
    q00 = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "0")
    q01 = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "1")

    assert q00.validation_error is None
    assert q00.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.401)
    assert [warning.code for warning in q00.warnings] == ["frequency_near_window_edge"]
    assert "[4, 4.4]" in q00.warnings[0].message
    assert q01.warnings == []


def test_qubit_without_inputs_fails_alone(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch)
    del calibrations["1"]["readout_amplitude"]
    calls = _fake_shim(monkeypatch)
    monkeypatch.setattr(
        qubit_spectroscopy_analysis,
        "estimate_qubit_frequency_from_figure",
        lambda *_args, **_kwargs: _f01(4.2),
    )
    monkeypatch.setattr(
        qubit_spectroscopy_analysis,
        "create_qubit_marked_figure",
        lambda *_args, **_kwargs: go.Figure(),
    )
    backend = FakeBackend(FakeExperiment())

    run_result = _run(task, backend, ["0", "1", "2"])

    assert [call["targets"] for call in calls] == [["Q00", "Q02"]]
    failed = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "1")
    assert failed.validation_error is not None
    assert "readout_amplitude" in failed.validation_error
    assert failed.output_parameters == {}
    assert failed.figures == []
    passed = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "2")
    assert passed.validation_error is None


def test_snapshot_inputs_cannot_be_replayed_as_a_batch(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    task.input_parameters_from_snapshot = True
    calls = _fake_shim(monkeypatch)
    backend = FakeBackend(FakeExperiment())

    run_result = _run(task, backend, ["0", "1"])

    assert calls == []
    assert run_result.raw_result == {}
    failed = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "0")
    assert failed.validation_error is not None
    assert "snapshot" in failed.validation_error


def test_batch_without_multiplexing_keeps_the_sequential_qubex_path(monkeypatch) -> None:
    task, _ = _task(monkeypatch, multiplex=False)
    task.input_parameters["readout_amplitude"].value = 0.07
    calls = _fake_shim(monkeypatch)
    exp = FakeExperiment()
    monkeypatch.setattr(task, "_recover_f01", lambda _exp, _qid, _label, result, **_kw: result)

    result = _run(task, FakeBackend(exp), ["0", "1"])

    assert calls == []
    assert [call["label"] for call in exp.spectroscopy_calls] == ["Q00", "Q01"]
    assert exp.spectroscopy_calls[0]["readout_amplitude"] == pytest.approx(0.07)
    np.testing.assert_allclose(exp.spectroscopy_calls[1]["frequency_range"], np.arange(*BOX_RANGE))
    assert set(result.raw_result) == {"Q00", "Q01"}


def test_executor_records_each_qubits_own_window_sweep(monkeypatch) -> None:
    """The run parameters recorded per qid are the window sweeps the batch measures."""
    task, _ = _task(monkeypatch)
    calls = _fake_shim(monkeypatch)
    monkeypatch.setattr(
        qubit_spectroscopy_analysis,
        "estimate_qubit_frequency_from_figure",
        lambda *_args, **_kwargs: _f01(4.2),
    )
    monkeypatch.setattr(
        qubit_spectroscopy_analysis,
        "create_qubit_marked_figure",
        lambda *_args, **_kwargs: go.Figure(),
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = QubitTaskModel(
        name="CheckQubitSpectroscopy", qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
    )
    result_processor = MagicMock()
    result_processor.process_output_parameters.return_value = {}
    data_saver = MagicMock()
    data_saver.save_figures.return_value = ([], [])
    executor = TaskExecutor(
        state_manager=state_manager,
        calib_dir="/tmp/calib",
        execution_id="exec-001",
        task_manager_id="tm-001",
        result_processor=result_processor,
        data_saver=data_saver,
    )

    _, results = executor.execute_batch(
        task, cast("Any", FakeBackend(FakeExperiment())), ["0", "1"]
    )

    assert all(result.success for result in results.values())
    recorded = {
        call.args[3]: tuple(call.args[1]["frequency_range"]["value"])
        for call in state_manager.put_run_parameters.call_args_list
    }
    # Q00's window is [4.0, 4.4] GHz and Q01's [4.1, 4.5] GHz.
    assert recorded == {
        "0": pytest.approx((4.0, 4.4, 0.005)),
        "1": pytest.approx((4.1, 4.5, 0.005)),
    }
    (call,) = calls
    for qid, label in (("0", "Q00"), ("1", "Q01")):
        np.testing.assert_allclose(call["frequency_ranges"][label], np.arange(*recorded[qid]))


def test_batch_inputs_hook_is_a_no_op_without_multiplexing(monkeypatch) -> None:
    task, _ = _task(monkeypatch, multiplex=False)
    backend = cast("QubexBackend", FakeBackend(FakeExperiment()))

    task.prepare_batch_inputs(backend, "0")
    task.resolve_run_parameters(backend, "0")

    # Without multiplexing the sweep resolves from the shared inputs, as before.
    assert task.run_parameters["frequency_range"].value == BOX_RANGE
    assert task._batch_qubit_inputs == {}
