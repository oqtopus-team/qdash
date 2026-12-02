"""Tests for EF chevron execution and qubit metric persistence."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec, patch

import numpy as np
import plotly.graph_objects as go
import pytest
from qubex.contrib.experiment import estimate_ef_frequency_from_chevron_adaptive

from qdash.common.config.metrics import load_metrics_config
from qdash.datamodel.task import InputParameterModel
from qdash.workflow.calibtasks.active_protocols import generate_task_instances
from qdash.workflow.calibtasks.base import RunResult
from qdash.workflow.calibtasks.qubex.one_qubit_fine.check_adaptive_ef_chevron import (
    CheckAdaptiveEFChevron,
)
from qdash.workflow.engine.task.backend_saver import BackendSaver


def _task() -> CheckAdaptiveEFChevron:
    task = CheckAdaptiveEFChevron()
    for name, value in {
        "control_frequency": 5.001,
        "control_amplitude": 0.12,
        "hpi_amplitude": 0.1,
        "hpi_duration": 32.0,
        "readout_frequency": 6.1,
        "readout_amplitude": 0.031,
    }.items():
        task.input_parameters[name] = InputParameterModel(value=value)
    return task


def _backend() -> Any:
    return SimpleNamespace(
        get_instance=lambda: SimpleNamespace(
            get_qubit_label=lambda qid: f"Q{qid:02d}",
            ctx=SimpleNamespace(resolve_ef_label=lambda label: f"{label}-ef"),
        )
    )


def _result(frequency=4.72, ratio=8.5, figures=None) -> RunResult:
    return RunResult(
        raw_result=SimpleNamespace(
            data={
                "search_results": {"Q00-ef": {"omega_q": 4.7}},
                "resonant_frequencies": {"Q00-ef": frequency},
                "peak_background_rms_ratios": {"Q00-ef": ratio},
            },
            figures=figures or {},
        )
    )


def test_run_passes_ef_seed_sweeps_and_qubex_default_amplitude(monkeypatch) -> None:
    task = _task()
    exp = MagicMock()
    exp.get_qubit_label.return_value = "Q00"
    exp.quantum_system.get_qubit.return_value = SimpleNamespace(
        control_frequency_ef_value=4.72,
        anharmonicity_value=-0.9,
    )
    exp.ctx.resolve_ge_label.return_value = "Q00_ge"
    exp.ctx.resolve_ef_label.return_value = "Q00-ef"
    # Validation must not access backend-specific channel attributes.
    exp.targets = {"Q00_ge": object(), "Q00-ef": object()}
    exp.ctx.resolve_read_label.return_value = "Q00_read"
    exp.modified_frequencies.return_value = nullcontext()
    monkeypatch.setattr(task, "get_experiment", lambda backend: exp)
    estimate = create_autospec(
        estimate_ef_frequency_from_chevron_adaptive, return_value=_result().raw_result
    )
    with patch(
        "qdash.workflow.calibtasks.qubex.one_qubit_fine.check_adaptive_ef_chevron."
        "estimate_ef_frequency_from_chevron_adaptive",
        estimate,
    ):
        result = task.run(cast("Any", object()), "0")
    kwargs = estimate.call_args.kwargs
    assert kwargs["targets"] == ["Q00"]
    assert kwargs["frequencies"]["Q00"] == pytest.approx(4.72)
    assert kwargs["amplitudes"] == {"Q00": pytest.approx(0.12 / np.sqrt(2))}
    np.testing.assert_allclose(kwargs["final_detuning_range"], np.linspace(-0.05, 0.05, 41))
    assert list(kwargs["final_time_range"]) == list(range(0, 257, 8))
    assert kwargs["n_shots"] == 256
    assert kwargs["shot_interval"] == task.run_parameters["interval"].get_value()
    assert kwargs["plot"] is False and kwargs["save_image"] is False
    assert result.raw_result is estimate.return_value
    exp.params.control_amplitude.__setitem__.assert_called_once_with("Q00", 0.12)
    exp.params.readout_amplitude.__setitem__.assert_called_once_with("Q00", 0.031)
    exp.modified_frequencies.assert_called_once_with({"Q00_ge": 5.001, "Q00_read": 6.1})


def test_run_uses_qubex_missing_anharmonicity_default_when_ef_frequency_is_unset(
    monkeypatch,
) -> None:
    """Ignore a configured anharmonicity when no explicit EF frequency exists."""
    task = _task()
    exp = MagicMock()
    exp.get_qubit_label.return_value = "Q00"
    exp.quantum_system.get_qubit.return_value = SimpleNamespace(
        control_frequency_ef_value=None,
        anharmonicity_value=-0.9,
    )
    exp.ctx.resolve_ge_label.return_value = "Q00_ge"
    exp.ctx.resolve_ef_label.return_value = "Q00-ef"
    exp.targets = {"Q00_ge": object(), "Q00-ef": object()}
    exp.ctx.resolve_read_label.return_value = "Q00_read"
    exp.modified_frequencies.return_value = nullcontext()
    monkeypatch.setattr(task, "get_experiment", lambda backend: exp)
    estimate = create_autospec(
        estimate_ef_frequency_from_chevron_adaptive, return_value=_result().raw_result
    )

    with patch(
        "qdash.workflow.calibtasks.qubex.one_qubit_fine.check_adaptive_ef_chevron."
        "estimate_ef_frequency_from_chevron_adaptive",
        estimate,
    ):
        task.run(cast("Any", object()), "0")

    assert estimate.call_args.kwargs["frequencies"]["Q00"] == pytest.approx(5.001 * 18 / 19)


def test_ef_chevron_does_not_declare_qubit_anharmonicity_as_an_input() -> None:
    """Keep persisted qubit anharmonicity out of EF chevron seed selection."""
    assert {"qubit_anharmonicity", "anharmonicity"}.isdisjoint(CheckAdaptiveEFChevron.input_spec)


def test_run_rejects_missing_ef_target_before_measurement() -> None:
    exp = MagicMock()
    exp.get_qubit_label.return_value = "Q00"
    exp.ctx.resolve_ge_label.return_value = "Q00_ge"
    exp.ctx.resolve_ef_label.return_value = "Q00-ef"
    exp.targets = {"Q00_ge": SimpleNamespace(channel=SimpleNamespace(id="ctrl:0"))}
    backend = SimpleNamespace(get_instance=lambda: exp)
    with (
        patch(
            "qdash.workflow.calibtasks.qubex.one_qubit_fine.check_adaptive_ef_chevron."
            "estimate_ef_frequency_from_chevron_adaptive"
        ) as estimate,
        pytest.raises(ValueError, match="EF-capable configuration_mode"),
    ):
        _task().run(cast("Any", backend), "0")
    estimate.assert_not_called()
    exp.modified_frequencies.assert_not_called()


def test_postprocess_uses_final_frequency_and_prioritizes_final_chevron_figure() -> None:
    figures = {
        "Q00-ef_search_measurement": go.Figure(),
        "Q00-ef_search_transform": go.Figure(),
        "Q00-ef_measurement": go.Figure(),
        "Q00-ef_transform": go.Figure(),
    }
    result = _task().postprocess(_backend(), "exec-1", _result(figures=figures), "0")
    assert result.validation_error is None
    assert result.output_parameters["ef_frequency"].value == 4.72
    assert result.output_parameters["qubit_anharmonicity"].value == pytest.approx(-281.0)
    assert result.output_parameters["qubit_anharmonicity"].unit == "MHz"
    assert all(
        p.unit == "GHz"
        for name, p in result.output_parameters.items()
        if name != "qubit_anharmonicity"
    )
    assert all(p.execution_id == "exec-1" for p in result.output_parameters.values())
    expected_keys = [
        "Q00-ef_measurement",
        "Q00-ef_transform",
        "Q00-ef_search_measurement",
        "Q00-ef_search_transform",
    ]
    assert len(result.figures) == len(expected_keys)
    assert all(
        figure is figures[key] for figure, key in zip(result.figures, expected_keys, strict=True)
    )


@pytest.mark.parametrize(
    "frequency,ratio",
    [(None, 8.5), (np.nan, 8.5), (np.inf, 8.5), (5.01, 8.5), (4.72, None), (4.72, 4.99)],
)
def test_postprocess_rejects_invalid_measurements(frequency, ratio) -> None:
    result = _task().postprocess(_backend(), "exec-1", _result(frequency, ratio), "0")
    assert result.validation_error is not None


def test_registered_task_saves_both_qubit_metrics() -> None:
    task = generate_task_instances(
        ["CheckAdaptiveEFChevron"], {"CheckAdaptiveEFChevron": {}}, "qubex"
    )["CheckAdaptiveEFChevron"]
    task.input_parameters["control_frequency"] = InputParameterModel(value=5.001)
    output = task.postprocess(_backend(), "exec-1", _result(), "0").output_parameters
    state_manager = MagicMock()
    state_manager.get_task.return_value = SimpleNamespace(output_parameters=output)
    execution = SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1")
    backend = MagicMock()
    backend.name = "qubex"
    saver = BackendSaver(state_manager, "alice", "/tmp/calib", "tm-1")
    with patch("qdash.repository.MongoQubitCalibrationRepository") as repository:
        repository.return_value.get_calibration_data_for_update.return_value = {}
        saver.save(task, cast("Any", execution), "0", backend, success=True)
    saved = repository.return_value.update_calib_data.call_args.kwargs
    assert saved["qid"] == "0" and saved["project_id"] == "proj-1"
    assert saved["output_parameters"]["ef_frequency"]["value"] == 4.72
    assert saved["output_parameters"]["control_frequency_ef"]["value"] == 4.72
    assert saved["output_parameters"]["qubit_anharmonicity"].value == pytest.approx(-281.0)
    assert saved["output_parameters"]["qubit_anharmonicity"].unit == "MHz"
    metrics = load_metrics_config().qubit_metrics
    assert metrics["ef_frequency"].unit == "GHz" and metrics["ef_frequency"].scale == 1
    assert metrics["qubit_anharmonicity"].unit == "MHz"
    assert metrics["qubit_anharmonicity"].scale == 1


def test_legacy_task_name_is_not_registered() -> None:
    with pytest.raises(ValueError, match="CheckEFChevron"):
        generate_task_instances(["CheckEFChevron"], {"CheckEFChevron": {}}, "qubex")
