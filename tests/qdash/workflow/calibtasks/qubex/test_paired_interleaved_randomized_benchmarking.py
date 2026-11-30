"""Tests for paired IRB task parameters, artifacts, and fidelity outputs."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, Mock

import numpy as np
import plotly.graph_objects as go
import pytest
from qubex.experiment.models import Result

from qdash.common.config.backend import get_tasks
from qdash.common.config.metrics import load_metrics_config
from qdash.workflow.calibtasks.base import BaseTask
from qdash.workflow.calibtasks.qubex.benchmark import (
    paired_interleaved_randomized_benchmarking as irb,
)
from qdash.workflow.calibtasks.qubex.benchmark.x90_interleaved_randomized_benchmarking_v2 import (
    X90InterleavedRandomizedBenchmarkingV2,
)
from qdash.workflow.calibtasks.qubex.benchmark.x180_interleaved_randomized_benchmarking_v2 import (
    X180InterleavedRandomizedBenchmarkingV2,
)
from qdash.workflow.calibtasks.qubex.benchmark.zx90_interleaved_randomized_benchmarking_v2 import (
    ZX90InterleavedRandomizedBenchmarkingV2,
)
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.result_processor import R2ValidationError, TaskResultProcessor

if TYPE_CHECKING:
    from qdash.workflow.engine.backend.qubex import QubexBackend


@pytest.fixture
def experiment() -> Any:
    targets = {
        "Q00": SimpleNamespace(frequency=5.0),
        "readout-Q00": SimpleNamespace(frequency=7.0),
    }

    @contextmanager
    def modified_frequencies(overrides: dict[str, float]) -> Iterator[None]:
        originals = {label: targets[label].frequency for label in overrides}
        try:
            for label, frequency in overrides.items():
                targets[label].frequency = frequency
            yield
        finally:
            for label, frequency in originals.items():
                targets[label].frequency = frequency

    return SimpleNamespace(
        get_qubit_label=lambda qid: f"Q{qid:02d}",
        experiment_system=SimpleNamespace(
            resolve_ge_label=lambda label: label,
            resolve_read_label=lambda label: f"readout-{label}",
            get_target=targets.__getitem__,
        ),
        modified_frequencies=Mock(side_effect=modified_frequencies),
        params=SimpleNamespace(readout_amplitude={}),
        drag_hpi_pulse={"Q00": object(), "Q01": object()},
        drag_pi_pulse={"Q00": object()},
        zx90=Mock(return_value=object()),
        calib_note=SimpleNamespace(save=Mock()),
    )


def _set_single_qubit_inputs(
    task: irb.PairedIRBTask, control: float = 5.0, readout: float = 7.0
) -> None:
    task.input_parameters["control_frequency"].value = control
    task.input_parameters["readout_frequency"].value = readout
    task.input_parameters["readout_amplitude"].value = 0.2


@pytest.fixture
def backend(experiment: Any) -> "QubexBackend":
    return cast("QubexBackend", SimpleNamespace(get_instance=lambda: experiment))


def _result(label: str, **overrides: Any) -> Result:
    return Result(
        data={
            label: {
                "gate_fidelity": 0.992,
                "gate_fidelity_err": 0.002,
                "uncertainty_method": "paired_bootstrap",
                "reference": {"fit": {"r_squared": 0.98}, "trials": np.array([[0.98, 0.97]])},
                "interleaved": {"fit": {"r_squared": 0.85}, "trials": np.array([[0.96, 0.95]])},
                "acquisition": {"n_cliffords": np.array([0]), "seeds": np.array([[1, 2]])},
                "diagnostics": {"warnings": ("Example diagnostic",)},
                **overrides,
            }
        },
        figures={label: go.Figure()},
    )


@pytest.mark.parametrize(
    ("gate", "task_class", "qid", "label"),
    [
        ("X90", X90InterleavedRandomizedBenchmarkingV2, "0", "Q00"),
        ("X180", X180InterleavedRandomizedBenchmarkingV2, "0", "Q00"),
        ("ZX90", ZX90InterleavedRandomizedBenchmarkingV2, "0-1", "Q00-Q01"),
    ],
)
def test_paired_irb_uses_calibrated_pulses_and_publishes_v2_fidelity(
    experiment: Any,
    backend: "QubexBackend",
    monkeypatch: pytest.MonkeyPatch,
    gate: str,
    task_class: type[irb.PairedIRBTask],
    qid: str,
    label: str,
) -> None:
    clifford_range = [0, 2, 8, 16]
    task = task_class(params={"run": {"n_cliffords_range": clifford_range}})
    result = _result(label)
    paired_irb = Mock(return_value=result)
    monkeypatch.setattr(irb, "paired_interleaved_randomized_benchmarking", paired_irb)
    task.run_parameters["shots"].value = 800
    task.run_parameters["interval"].value = 40_000

    cr_parameters = {
        "cr_duration": 128.0,
        "cr_ramptime": 16.0,
        "cr_amplitude": 0.27,
        "cr_phase": 0.12,
        "cr_beta": 0.013,
        "cancel_amplitude": 0.031,
        "cancel_phase": 0.4,
        "cancel_beta": 0.05,
        "rotary_amplitude": 0.06,
    }
    if gate == "ZX90":
        for name, value in cr_parameters.items():
            task.input_parameters[name].value = value
    else:
        _set_single_qubit_inputs(task)

    run_result = task.run(backend, qid)
    postprocess = task.postprocess(backend, "exec-1", run_result, qid)

    key = f"{gate.lower()}_gate_fidelity_v2"
    config = load_metrics_config()
    metrics = config.coupling_metrics if gate == "ZX90" else config.qubit_metrics
    assert key in metrics
    assert task.name in get_tasks("qubex")
    assert BaseTask.registry["qubex"][task.name] is task_class
    assert run_result.r2 == {qid: 0.85}
    assert postprocess.validation_error is None
    assert list(postprocess.output_parameters) == [key]
    assert postprocess.output_parameters[key].value == 0.992
    assert postprocess.output_parameters[key].error == 0.002
    assert postprocess.output_parameters[key].execution_id == "exec-1"
    assert postprocess.figures[0] is result.get_figure(label)

    arguments = paired_irb.call_args.kwargs
    assert paired_irb.call_args.args == (experiment,)
    assert arguments["targets"] == label
    assert arguments["interleaved_clifford"] == gate
    assert arguments["auto_range"] is False
    assert arguments["n_cliffords_range"] == clifford_range
    assert "auto_range" not in task.run_parameters
    assert arguments["n_trials"] == 30
    assert arguments["n_shots"] == 800
    assert arguments["shot_interval"] == 40_000
    assert arguments["plot"] is False
    assert arguments["save_image"] is False
    experiment.calib_note.save.assert_called_once_with()
    experiment.modified_frequencies.assert_not_called()

    if gate == "ZX90":
        assert {"control_rabi_r2", "target_rabi_r2", "zx90_gate_time"}.isdisjoint(task.input_spec)
        experiment.zx90.assert_called_once_with(
            "Q00", "Q01", x180={"Q00": experiment.drag_pi_pulse["Q00"]}, **cr_parameters
        )
        assert arguments["x90"] == experiment.drag_hpi_pulse
        assert (
            arguments["zx90"] is arguments["interleaved_waveform"] is experiment.zx90.return_value
        )
        assert postprocess.output_parameters[key].qid_role == "coupling"
    else:
        pulse = experiment.drag_hpi_pulse if gate == "X90" else experiment.drag_pi_pulse
        assert arguments["interleaved_waveform"] is pulse["Q00"]
        assert arguments["x90"] == {"Q00": experiment.drag_hpi_pulse["Q00"]}
        assert "Q00" not in experiment.params.readout_amplitude


@pytest.mark.parametrize(
    ("task_class", "control", "readout", "overrides", "fails"),
    [
        (X90InterleavedRandomizedBenchmarkingV2, 5.1, 7.0, {"Q00": 5.1}, False),
        (X180InterleavedRandomizedBenchmarkingV2, 5.0, 7.1, {"readout-Q00": 7.1}, False),
        (
            X180InterleavedRandomizedBenchmarkingV2,
            5.1,
            7.1,
            {"Q00": 5.1, "readout-Q00": 7.1},
            True,
        ),
    ],
)
def test_paired_irb_scopes_frequency_changes_to_pulse_generation_and_acquisition(
    experiment: Any,
    backend: "QubexBackend",
    monkeypatch: pytest.MonkeyPatch,
    task_class: type[irb.PairedIRBTask],
    control: float,
    readout: float,
    overrides: dict[str, float],
    fails: bool,
) -> None:
    task = task_class()
    _set_single_qubit_inputs(task, control, readout)
    experiment.params.readout_amplitude["Q00"] = 0.12
    system = experiment.experiment_system

    def frequencies() -> tuple[float, float]:
        return system.get_target("Q00").frequency, system.get_target("readout-Q00").frequency

    def pulse(label: str) -> object:
        assert label == "Q00"
        assert frequencies() == (control, readout)
        return object()

    def acquire(*args: Any, **kwargs: Any) -> Result:
        assert frequencies() == (control, readout)
        assert experiment.params.readout_amplitude["Q00"] == 0.2
        if fails:
            raise RuntimeError("measurement failed")
        return _result("Q00")

    experiment.drag_hpi_pulse = MagicMock()
    experiment.drag_hpi_pulse.__getitem__.side_effect = pulse
    experiment.drag_pi_pulse = MagicMock()
    experiment.drag_pi_pulse.__getitem__.side_effect = pulse
    paired_irb = Mock(side_effect=acquire)
    monkeypatch.setattr(irb, "paired_interleaved_randomized_benchmarking", paired_irb)

    if fails:
        with pytest.raises(RuntimeError, match="measurement failed"):
            task.run(backend, "0")
    else:
        task.run(backend, "0")

    experiment.modified_frequencies.assert_called_once_with(overrides)
    paired_irb.assert_called_once()
    assert frequencies() == (5.0, 7.0)
    assert experiment.params.readout_amplitude["Q00"] == 0.12


@pytest.mark.parametrize(
    ("task_class", "name", "value", "message"),
    [
        (X90InterleavedRandomizedBenchmarkingV2, "control_frequency", 0.0, "greater than"),
        (X90InterleavedRandomizedBenchmarkingV2, "readout_frequency", float("nan"), "finite"),
        (X180InterleavedRandomizedBenchmarkingV2, "control_frequency", float("inf"), "finite"),
        (X180InterleavedRandomizedBenchmarkingV2, "readout_frequency", -1.0, "greater than"),
    ],
)
def test_paired_irb_rejects_invalid_effective_frequency(
    task_class: type[irb.PairedIRBTask], name: str, value: float, message: str
) -> None:
    task = task_class()
    for parameter in task.input_parameters.values():
        parameter.value = 1.0
    task.input_parameters[name].value = value

    with pytest.raises(ValueError, match=f"{name}.*{message}"):
        TaskExecutor._validate_effective_inputs(task)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"gate_fidelity": 1.001}, "outside [0, 1]"),
        ({"gate_fidelity": -0.01}, "outside [0, 1]"),
        ({"gate_fidelity_err": None, "uncertainty_method": "unavailable"}, "uncertainty"),
        ({"reference": {"fit": {"r_squared": None}}}, "finite R²"),
        ({"interleaved": {"fit": {"r_squared": float("nan")}}}, "finite R²"),
    ],
)
def test_invalid_paired_irb_keeps_diagnostics_and_withholds_metrics(
    backend: "QubexBackend",
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, Any],
    reason: str,
) -> None:
    task = X90InterleavedRandomizedBenchmarkingV2()
    _set_single_qubit_inputs(task)
    result = _result("Q00", **overrides)
    paired_irb = Mock(return_value=result)
    monkeypatch.setattr(irb, "paired_interleaved_randomized_benchmarking", paired_irb)
    run_result = task.run(backend, "0")
    postprocess = task.postprocess(backend, "exec-1", run_result, "0")

    assert paired_irb.call_args.kwargs["n_cliffords_range"] is None
    assert postprocess.output_parameters == {}
    assert postprocess.validation_error is not None
    assert reason in postprocess.validation_error
    assert postprocess.figures[0] is result.get_figure("Q00")
    (data,) = task.extract_raw_data(run_result)
    assert data.payload["diagnostics"]["warnings"] == ("Example diagnostic",)


def test_paired_irb_stores_trials_and_uses_the_weaker_fit_for_r2_validation(
    backend: "QubexBackend", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    task = X90InterleavedRandomizedBenchmarkingV2()
    _set_single_qubit_inputs(task)
    result = _result(
        "Q00", interleaved={"fit": {"r_squared": 0.6}, "trials": np.array([[0.96, 0.95]])}
    )
    monkeypatch.setattr(
        irb, "paired_interleaved_randomized_benchmarking", Mock(return_value=result)
    )
    run_result = task.run(backend, "0")

    with pytest.raises(R2ValidationError, match=r"0\.6000"):
        TaskResultProcessor().validate_r2(run_result.r2, "0", task.r2_threshold)

    (data,) = task.extract_raw_data(run_result)
    loaded = irb.PairedIRBData.load_netcdf(data.save_netcdf(tmp_path / "paired-irb.nc"))
    assert loaded.target == "Q00"
    np.testing.assert_array_equal(loaded.payload["reference"]["trials"], [[0.98, 0.97]])
    np.testing.assert_array_equal(loaded.payload["interleaved"]["trials"], [[0.96, 0.95]])
    np.testing.assert_array_equal(loaded.payload["acquisition"]["seeds"], [[1, 2]])
    assert loaded.payload["interleaved"]["fit"]["r_squared"] == 0.6


def test_paired_irb_rejects_too_few_trials_before_measurement(
    backend: "QubexBackend", monkeypatch: pytest.MonkeyPatch
) -> None:
    task = X90InterleavedRandomizedBenchmarkingV2(params={"run": {"n_trials": 3}})
    _set_single_qubit_inputs(task)
    paired_irb = Mock()
    monkeypatch.setattr(irb, "paired_interleaved_randomized_benchmarking", paired_irb)

    with pytest.raises(ValueError, match="at least four trials"):
        task.run(backend, "0")

    paired_irb.assert_not_called()
