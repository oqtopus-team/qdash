import copy
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.plugin_sdk import PostProcessResult, RunResult
from qdash_qubex.tasks._runtime import batch_inputs
from qdash_qubex.tasks.cw._qubit_spectroscopy.analysis import F01Estimate
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any


def test_qubit_spectroscopy_publishes_coarse_frequency_as_operational_seed() -> None:
    publish_targets = CheckQubitSpectroscopy.output_spec["coarse_qubit_frequency"].publish_targets

    assert publish_targets == ("coarse_qubit_frequency", "control_frequency")


def test_qubit_spectroscopy_does_not_declare_qubit_anharmonicity_output() -> None:
    """Keep spectroscopy-derived anharmonicity out of calibration state."""
    assert {"qubit_anharmonicity", "anharmonicity"}.isdisjoint(CheckQubitSpectroscopy.output_spec)


def test_check_qubit_spectroscopy_outputs_uplifted_coarse_control_amplitude_and_marks_it(
    monkeypatch,
) -> None:
    """Verify spectroscopy outputs and marks the uplifted coarse control amplitude."""
    task = CheckQubitSpectroscopy()
    raw_fig = go.Figure(go.Heatmap(x=[4.0, 4.1], y=[-20.0, -10.0], z=[[0.0, 1.0], [1.0, 0.0]]))
    marked_fig = go.Figure(raw_fig)
    freq_result = SimpleNamespace(
        f01=SimpleNamespace(
            frequency=4.321,
            repr_db=-20.0,
            quality_level=4,
        ),
        f12=SimpleNamespace(frequency=4.021),
        anharmonicity=-0.3,
    )

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.estimate_qubit_frequency_from_figure",
        lambda *_args, **_kwargs: freq_result,
    )
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.create_qubit_marked_figure",
        lambda *_args, **_kwargs: marked_fig,
    )

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"fig": raw_fig}}),
    )

    assert result.output_parameters["coarse_qubit_frequency"].value == 4.321
    assert {"qubit_anharmonicity", "anharmonicity"}.isdisjoint(result.output_parameters)
    assert result.output_parameters["f01_repr_db"].value == -20.0
    assert result.output_parameters["coarse_control_amplitude"].value == pytest.approx(
        10 ** (-10 / 20)
    )
    assert len(result.figures[0].layout.shapes) == 1
    assert result.figures[0].layout.shapes[-1]["y0"] == pytest.approx(-10.0)
    assert result.figures[0].layout.shapes[-1]["y1"] == pytest.approx(-10.0)


def test_check_qubit_spectroscopy_does_not_output_invalid_frequency(monkeypatch) -> None:
    """Verify spectroscopy omits invalid frequency estimates from its outputs."""
    task = CheckQubitSpectroscopy()
    raw_fig = go.Figure(go.Heatmap(x=[4.0, 4.1], y=[-20.0, -10.0], z=[[0.0, 1.0], [1.0, 0.0]]))
    marked_fig = go.Figure(raw_fig)
    freq_result = SimpleNamespace(
        f01=SimpleNamespace(
            frequency=0.0,
            repr_db=-20.0,
            quality_level=1,
        ),
        f12=None,
        anharmonicity=None,
    )

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.estimate_qubit_frequency_from_figure",
        lambda *_args, **_kwargs: freq_result,
    )
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.create_qubit_marked_figure",
        lambda *_args, **_kwargs: marked_fig,
    )

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"fig": raw_fig}}),
    )

    assert result.output_parameters == {}
    assert result.validation_error is not None


def _postprocess_estimate(monkeypatch, estimate: F01Estimate) -> PostProcessResult:
    task = CheckQubitSpectroscopy()
    raw_fig = go.Figure(go.Heatmap(x=[4.0, 4.1], y=[-20.0, -10.0], z=[[0.0, 1.0], [1.0, 0.0]]))
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "_estimate_f01", lambda _fig, _qid: estimate)
    return task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"fig": raw_fig}}),
    )


def test_an_f01_without_its_power_stores_only_the_frequency(monkeypatch) -> None:
    """Outputs the estimate lacks are omitted instead of stored at their declared 0."""
    result = _postprocess_estimate(
        monkeypatch,
        F01Estimate(marked_fig=None, frequency=4.321, repr_db=None, quality_level=None),
    )

    assert result.validation_error is None
    assert {name: param.value for name, param in result.output_parameters.items()} == {
        "coarse_qubit_frequency": 4.321
    }


def test_an_f01_measured_at_zero_db_keeps_its_power(monkeypatch) -> None:
    """A measured 0 dB is a value, so it is stored along with the amplitude it implies."""
    result = _postprocess_estimate(
        monkeypatch,
        F01Estimate(marked_fig=None, frequency=4.321, repr_db=0.0, quality_level=None),
    )

    assert result.validation_error is None
    outputs = result.output_parameters
    assert set(outputs) == {"coarse_qubit_frequency", "f01_repr_db", "coarse_control_amplitude"}
    assert outputs["f01_repr_db"].value == 0.0


def test_check_qubit_spectroscopy_enables_trim_retry(monkeypatch) -> None:
    """Verify spectroscopy enables the configured trimmed-data retry."""
    task = CheckQubitSpectroscopy()
    raw_fig = go.Figure(go.Heatmap(x=[4.0, 4.1], y=[-20.0, -10.0], z=[[0.0, 1.0], [1.0, 0.0]]))
    marked_fig = go.Figure(raw_fig)
    freq_result = SimpleNamespace(f01=None, f12=None, anharmonicity=None)
    estimate = MagicMock(return_value=freq_result)

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.estimate_qubit_frequency_from_figure",
        estimate,
    )
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.create_qubit_marked_figure",
        lambda *_args, **_kwargs: marked_fig,
    )

    task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"fig": raw_fig}}),
    )

    estimate.assert_called_once_with(raw_fig, task._analysis_config, retry_with_trim=True)


def test_frequency_range_is_resolved_from_control_box_when_unset(monkeypatch) -> None:
    """Verify an unset frequency range is resolved from the connected control box."""
    task = CheckQubitSpectroscopy()
    backend = cast("QubexBackend", object())
    exp = MagicMock()
    exp.ctx.experiment_system.get_control_box_for_qubit.return_value = SimpleNamespace(
        traits=SimpleNamespace(default_control_frequency_range=(3.0, 5.75, 0.005))
    )
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    task.resolve_run_parameters(backend, "0")

    assert task.run_parameters["frequency_range"].value == (3.0, 5.75, 0.005)
    exp.ctx.experiment_system.get_control_box_for_qubit.assert_called_once_with("Q00")


def test_run_parameters_only_expose_measurement_settings() -> None:
    """Verify the task exposes only non-calibration measurement settings for a run."""
    assert set(CheckQubitSpectroscopy.run_spec) == {
        "frequency_range",
        "power_range",
        "simultaneous_drive",
        "shots",
        "interval",
        "retry_readout_power_offset_db",
        "retry_full_band_on_window_miss",
        "multiplex_qubits",
        "max_readout_span_ghz",
        "allow_adjacent_multiplex",
    }


def test_power_range_has_qdash_default() -> None:
    """Verify QDash provides a usable default power sweep."""
    task = CheckQubitSpectroscopy()

    assert list(task.run_parameters["power_range"].get_value()) == pytest.approx(
        [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0, -20.0, -15.0, -10.0, -5.0]
    )


@pytest.mark.parametrize("simultaneous_drive", [None, True, False])
@pytest.mark.parametrize("batch", [False, True])
def test_measurement_settings_are_forwarded_to_qubex(
    monkeypatch, simultaneous_drive, batch
) -> None:
    """Verify the resolved power range is forwarded to the qubex experiment."""
    task = CheckQubitSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    task.run_parameters["power_range"].value = (-40.0, -19.0, 10.0)
    task.run_parameters["shots"].value = 321
    task.run_parameters["interval"].value = 654.0
    task.input_parameters["readout_frequency"].value = 6.0
    task.input_parameters["readout_amplitude"].value = 0.04
    backend = cast("QubexBackend", object())
    exp = MagicMock()
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(
        task, "_modified_qubit_readout_frequencies", lambda *args, **kwargs: nullcontext()
    )
    monkeypatch.setattr(task, "_recover_f01", lambda _exp, _qid, _label, result, **_kw: result)
    # A batch reads each qubit's stored calibration and its explicit sweep.
    stored = {
        "readout_frequency": {"value": 6.0, "unit": "GHz"},
        "readout_amplitude": {"value": 0.04, "unit": "a.u."},
    }
    monkeypatch.setattr(batch_inputs, "stored_calibration", lambda _backend, _qid: stored)
    task.run_parameters["frequency_range"].value = (4.0, 4.1, 0.01)

    if simultaneous_drive is not None:
        task.run_parameters["simultaneous_drive"].value = simultaneous_drive

    if batch:
        task.batch_runner.run(backend, ["0", "1"])
    else:
        task.run(backend, "0")

    assert exp.qubit_spectroscopy.call_count == (2 if batch else 1)
    for call in exp.qubit_spectroscopy.call_args_list:
        assert call.kwargs["n_shots"] == 321
        assert call.kwargs["shot_interval"] == 654.0
        assert call.kwargs["simultaneous_drive"] is (
            True if simultaneous_drive is None else simultaneous_drive
        )

    assert list(exp.qubit_spectroscopy.call_args.kwargs["power_range"]) == pytest.approx(
        [-40.0, -30.0, -20.0]
    )
    assert exp.qubit_spectroscopy.call_args.kwargs["readout_amplitude"] == 0.04


def test_frequency_range_can_be_overridden_per_task() -> None:
    """Verify a task-level frequency range override is honored."""
    task = CheckQubitSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    task.run_parameters["frequency_range"].value = (3.0, 3.3, 0.1)

    assert list(task._frequency_range()) == pytest.approx([3.0, 3.1, 3.2])


def test_explicit_frequency_range_is_not_resolved_from_control_box() -> None:
    """Verify an explicit frequency range does not query the control box default."""
    task = CheckQubitSpectroscopy()
    task.run_parameters["frequency_range"].value = (3.0, 3.3, 0.1)
    backend = cast("QubexBackend", MagicMock())

    with patch.object(task, "get_experiment") as get_experiment:
        task.resolve_run_parameters(backend, "0")

    get_experiment.assert_not_called()


def _execute_spectroscopy(
    monkeypatch: pytest.MonkeyPatch,
    task: CheckQubitSpectroscopy,
    db_inputs: dict[str, float],
) -> tuple[MagicMock, MagicMock]:
    """Run the task through TaskExecutor.execute() with a stubbed DB and Qubex session.

    Returns the Qubex experiment mock and the executor's state manager.
    """
    from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
    from qdash.workflow.engine.task.executor import TaskExecutor

    exp = MagicMock()
    exp.ctx.experiment_system.get_control_box_for_qubit.return_value = SimpleNamespace(
        traits=SimpleNamespace(default_control_frequency_range=(3.0, 5.75, 0.005))
    )

    def load_from_db(_backend: object, _qid: str) -> None:
        for name, value in db_inputs.items():
            task.input_parameters[name].value = value

    monkeypatch.setattr(task, "_load_parameters_from_db", load_from_db)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "_restore_calibration_context", lambda _backend, _qid: None)
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(
        task, "_modified_qubit_readout_frequencies", lambda *args, **kwargs: nullcontext()
    )
    monkeypatch.setattr(task, "extract_raw_data", lambda _backend, _qid, _run_result: [])
    monkeypatch.setattr(
        task,
        "postprocess",
        lambda *_args, **_kwargs: PostProcessResult(output_parameters={}),
    )
    monkeypatch.setattr(task, "_recover_f01", lambda _exp, _qid, _label, result, **_kw: result)

    state_manager = MagicMock()
    state_manager.get_task.return_value = QubitTaskModel(
        name=task.name, qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
    )
    executor = TaskExecutor(
        state_manager=state_manager,
        calib_dir="/tmp/calib",
        execution_id="exec-1",
        task_manager_id="tm-1",
        result_processor=MagicMock(),
        data_saver=MagicMock(),
    )
    executor.execute(task, cast("Any", object()), "0")
    return exp, state_manager


_CALIBRATED_READOUT = {"readout_frequency": 6.0, "readout_amplitude": 0.04}


def _recorded_sweep(exp: MagicMock, state_manager: MagicMock) -> Any:
    swept = list(exp.qubit_spectroscopy.call_args.kwargs["frequency_range"])
    recorded = state_manager.put_run_parameters.call_args.args[1]["frequency_range"]["value"]
    # The executed sweep must be exactly the recorded one, not a re-derived range.
    assert swept == pytest.approx(list(np.arange(*recorded)))
    return recorded


def test_execute_narrows_sweep_to_database_frequency_window(monkeypatch) -> None:
    """A window published by CheckQubitFrequencyWindow narrows the executed sweep."""
    task = CheckQubitSpectroscopy()

    exp, state_manager = _execute_spectroscopy(
        monkeypatch,
        task,
        {
            **_CALIBRATED_READOUT,
            "qubit_frequency_window_min": 4.8,
            "qubit_frequency_window_max": 4.9013,
        },
    )

    assert _recorded_sweep(exp, state_manager) == (4.8, 4.905, 0.005)


def test_execute_narrows_sweep_to_overridden_frequency_window(monkeypatch) -> None:
    """Explicit window input overrides replace the database window before resolution."""
    task = CheckQubitSpectroscopy(
        {"input": {"qubit_frequency_window_min": 5.0, "qubit_frequency_window_max": 5.2}}
    )

    exp, state_manager = _execute_spectroscopy(
        monkeypatch,
        task,
        {
            **_CALIBRATED_READOUT,
            "qubit_frequency_window_min": 4.0,
            "qubit_frequency_window_max": 4.6,
        },
    )

    assert _recorded_sweep(exp, state_manager) == (5.0, 5.2, 0.005)


def test_execute_keeps_explicit_frequency_range_over_window(monkeypatch) -> None:
    """An explicit frequency_range run parameter is never replaced by the window."""
    task = CheckQubitSpectroscopy({"run": {"frequency_range": [3.0, 3.3, 0.1]}})

    exp, state_manager = _execute_spectroscopy(
        monkeypatch,
        task,
        {
            **_CALIBRATED_READOUT,
            "qubit_frequency_window_min": 4.8,
            "qubit_frequency_window_max": 4.9,
        },
    )

    assert _recorded_sweep(exp, state_manager) == (3.0, 3.3, 0.1)
    exp.ctx.experiment_system.get_control_box_for_qubit.assert_not_called()


@pytest.mark.parametrize(
    "window",
    [
        {},
        {"qubit_frequency_window_min": 4.9, "qubit_frequency_window_max": 4.8},
    ],
    ids=["absent", "inverted"],
)
def test_execute_uses_control_box_default_without_valid_window(monkeypatch, window) -> None:
    """A missing or unusable window falls back to the control box default sweep."""
    task = CheckQubitSpectroscopy()

    exp, state_manager = _execute_spectroscopy(monkeypatch, task, {**_CALIBRATED_READOUT, **window})

    assert _recorded_sweep(exp, state_manager) == (3.0, 5.75, 0.005)


@pytest.mark.parametrize(
    ("window_min", "window_max", "expected"),
    [
        (4.8, 4.9, (4.8, 4.9, 0.005)),
        (4.8, 4.805000001, (4.8, 4.81, 0.005)),
        (4.799999999, 4.9, (4.795, 4.9, 0.005)),
    ],
    ids=["exact-grid", "tiny-offset-above-stop", "tiny-offset-below-start"],
)
def test_window_snapping_keeps_exact_grid_points_and_real_offsets(
    monkeypatch, window_min, window_max, expected
) -> None:
    """Grid snapping absorbs float error but never discards a genuine offset."""
    task = CheckQubitSpectroscopy()

    exp, state_manager = _execute_spectroscopy(
        monkeypatch,
        task,
        {
            **_CALIBRATED_READOUT,
            "qubit_frequency_window_min": window_min,
            "qubit_frequency_window_max": window_max,
        },
    )

    assert _recorded_sweep(exp, state_manager) == expected


def test_snapshot_reexecution_keeps_recorded_frequency_range_over_window(monkeypatch) -> None:
    """A re-execution sweeps the recorded range even when window inputs are present."""
    from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
    from qdash.workflow.engine.task.executor import TaskExecutor

    recorded_range = (4.5, 4.7, 0.005)
    snapshot_loader = MagicMock()
    snapshot_loader.requires_snapshot.return_value = True
    snapshot_loader.get_snapshot.return_value = (
        {
            "readout_frequency": {"value": 6.0},
            "readout_amplitude": {"value": 0.04},
            "qubit_frequency_window_min": {"value": 4.8},
            "qubit_frequency_window_max": {"value": 4.9},
        },
        {
            # A snapshot replaces every run parameter, so it carries the full recorded set.
            **{
                name: param.model_dump()
                for name, param in CheckQubitSpectroscopy().run_parameters.items()
            },
            "frequency_range": {"value": recorded_range, "value_type": "np.arange"},
        },
    )
    task = CheckQubitSpectroscopy()
    exp = MagicMock()
    load_from_db = MagicMock(side_effect=AssertionError("a snapshot must not reload the database"))
    monkeypatch.setattr(task, "_load_parameters_from_db", load_from_db)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "_restore_calibration_context", lambda _backend, _qid: None)
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(
        task, "_modified_qubit_readout_frequencies", lambda *args, **kwargs: nullcontext()
    )
    monkeypatch.setattr(task, "extract_raw_data", lambda _backend, _qid, _run_result: [])
    monkeypatch.setattr(
        task,
        "postprocess",
        lambda *_args, **_kwargs: PostProcessResult(output_parameters={}),
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = QubitTaskModel(
        name=task.name, qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
    )
    executor = TaskExecutor(
        state_manager=state_manager,
        calib_dir="/tmp/calib",
        execution_id="exec-1",
        task_manager_id="tm-1",
        result_processor=MagicMock(),
        data_saver=MagicMock(),
        snapshot_loader=snapshot_loader,
    )

    executor.execute(task, cast("Any", object()), "0")

    assert _recorded_sweep(exp, state_manager) == recorded_range
    load_from_db.assert_not_called()
    exp.ctx.experiment_system.get_control_box_for_qubit.assert_not_called()


def _postprocess_f01(
    task: CheckQubitSpectroscopy, monkeypatch, *, frequency: float, quality_level: int
) -> PostProcessResult:
    raw_fig = go.Figure(go.Heatmap(x=[6.5, 7.2], y=[-20.0, -10.0], z=[[0.0, 1.0], [1.0, 0.0]]))
    freq_result = SimpleNamespace(
        f01=SimpleNamespace(frequency=frequency, repr_db=-20.0, quality_level=quality_level),
        f12=None,
        anharmonicity=None,
    )
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.estimate_qubit_frequency_from_figure",
        lambda *_args, **_kwargs: freq_result,
    )
    monkeypatch.setattr(
        "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis.create_qubit_marked_figure",
        lambda fig, *_args, **_kwargs: go.Figure(fig),
    )
    return task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"fig": raw_fig}}),
    )


def _with_window(low: float, high: float) -> CheckQubitSpectroscopy:
    from qdash.plugin_sdk import InputParameterModel

    task = CheckQubitSpectroscopy()
    task.input_parameters = copy.deepcopy(task.input_parameters)
    task.input_parameters["qubit_frequency_window_min"] = InputParameterModel(value=low, unit="GHz")
    task.input_parameters["qubit_frequency_window_max"] = InputParameterModel(
        value=high, unit="GHz"
    )
    return task


class TestQualityWarnings:
    def test_a_weak_peak_at_the_window_edge_is_accepted_with_two_warnings(self, monkeypatch):
        result = _postprocess_f01(
            _with_window(6.5, 7.2), monkeypatch, frequency=6.5, quality_level=1
        )

        assert result.validation_error is None
        assert result.output_parameters["coarse_qubit_frequency"].value == 6.5
        assert [(w.code, w.message) for w in result.warnings] == [
            ("low_quality_level", "f01_quality_level=1 (<= 2)"),
            (
                "frequency_near_window_edge",
                "coarse_qubit_frequency=6.5 GHz is 0.0 MHz from the window [6.5, 7.2] GHz",
            ),
        ]

    @pytest.mark.parametrize(
        ("frequency", "warned"), [(7.195, True), (7.2049, True), (7.19, False), (6.85, False)]
    )
    def test_the_window_edge_is_5_mhz_from_either_bound(self, monkeypatch, frequency, warned):
        result = _postprocess_f01(
            _with_window(6.5, 7.2), monkeypatch, frequency=frequency, quality_level=4
        )

        codes = [warning.code for warning in result.warnings]
        assert codes == (["frequency_near_window_edge"] if warned else [])

    def test_without_window_inputs_the_sweep_bounds_are_the_window(self, monkeypatch):
        task = CheckQubitSpectroscopy()
        task.run_parameters = copy.deepcopy(task.run_parameters)
        task.run_parameters["frequency_range"].value = (6.0, 7.0, 0.005)

        result = _postprocess_f01(task, monkeypatch, frequency=6.99, quality_level=3)

        [warning] = result.warnings
        assert warning.code == "frequency_near_window_edge"
        assert "from the window [6, 6.995] GHz" in warning.message

    def test_an_explicit_sweep_narrower_than_the_window_sets_the_edges(self, monkeypatch):
        task = _with_window(6.5, 7.2)
        task.run_parameters = copy.deepcopy(task.run_parameters)
        task.run_parameters["frequency_range"].value = (6.6, 7.0, 0.005)

        result = _postprocess_f01(task, monkeypatch, frequency=6.6, quality_level=4)

        [warning] = result.warnings
        assert warning.code == "frequency_near_window_edge"
        assert "0.0 MHz from the window [6.6, 7] GHz" in warning.message

    def test_a_sweep_resolved_from_the_window_keeps_the_window_bounds(self, monkeypatch):
        task = _with_window(6.5, 7.2)
        # resolve_run_parameters snapped the window to the control box grid.
        task._resolved_frequency_ranges["0"] = (6.5, 7.2, 0.005)

        result = _postprocess_f01(task, monkeypatch, frequency=7.2, quality_level=4)

        [warning] = result.warnings
        assert "from the window [6.5, 7.2] GHz" in warning.message

    def test_a_clean_peak_has_no_warnings(self, monkeypatch):
        result = _postprocess_f01(
            _with_window(6.5, 7.2), monkeypatch, frequency=6.85, quality_level=3
        )

        assert result.warnings == []

    def test_a_rejected_frequency_reports_no_warnings(self, monkeypatch):
        result = _postprocess_f01(
            _with_window(0.0, 7.2), monkeypatch, frequency=0.0, quality_level=1
        )

        assert result.validation_error is not None
        assert result.warnings == []
