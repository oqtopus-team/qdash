import copy
from typing import Any
from unittest.mock import MagicMock, patch

import plotly.graph_objs as go
import pytest

from qdash.plugin_sdk import RunResult
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency import Peak, Resonance
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import (
    CheckResonatorSpectroscopy,
    _guess_sorted_slots_for_partial_mux,
)


def test_postprocess_outputs_optimal_power_from_resonator_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=6, prominence=1.0))
        for i in range(4)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2, 6.3]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "1",
        )

    assert result.output_parameters["resonator_frequency"].value == 6.3
    assert result.output_parameters["optimal_power"].value == -35.0
    assert result.output_parameters["readout_amplitude"].value == 10 ** (-35.0 / 20)
    assert result.output_parameters["optimal_power"].execution_id == "exec-1"
    assert result.output_parameters["readout_amplitude"].execution_id == "exec-1"


def test_postprocess_caps_unresolved_local_boundary_to_global_low_power(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    # Peaks in the top power row leave no high-power region, so no local bare
    # shift is resolved and the global boundary (-30 dB) must cap the power.
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=7, prominence=1.0))
        for i in range(4)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2, 6.3]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "1",
        )

    assert task._analysis_config.low_power == -30.0
    assert result.output_parameters["optimal_power"].value == -35.0


def test_postprocess_uses_custom_resonator_assignment_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    task.run_parameters["resonator_assignment_order"].value = [0, 3, 1, 2]
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=6, prominence=1.0))
        for i in range(4)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2, 6.3]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "1",
        )

    assert result.validation_error is None
    assert result.output_parameters["resonator_frequency"].value == 6.2


def test_postprocess_rejects_invalid_resonator_result_without_outputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=6, prominence=1.0))
        for i in range(3)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "1",
        )

    assert result.output_parameters == {}
    assert result.validation_error is not None
    assert "assignment_order=[3, 0, 2, 1]" in result.validation_error
    assert "detected_slots=[0, 1, 2]" in result.validation_error


def test_postprocess_allows_partial_mux_success_when_qid_slot_is_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=6, prominence=1.0))
        for i in range(3)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "0",
        )

    assert result.validation_error is None
    assert result.output_parameters["resonator_frequency"].value == 6.1
    assert result.output_parameters["optimal_power"].value == -35.0


def test_postprocess_rejects_partial_mux_when_qid_slot_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=6, prominence=1.0))
        for i in range(3)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "1",
        )

    assert result.output_parameters == {}
    assert result.validation_error is not None
    assert "assigned_slot=3" in result.validation_error
    assert "detected_slots=[0, 1, 2]" in result.validation_error


def test_postprocess_preserves_analysis_exception_in_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(go.Heatmap(x=[6.0, 6.1], y=[-30.0], z=[[1.0, 2.0]]))

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            side_effect=ValueError("peak grouping failed"),
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "4",
        )

    assert result.output_parameters == {}
    assert result.validation_error == (
        "Resonator analysis failed for qid=4: ValueError: peak grouping failed"
    )


def test_guess_sorted_slots_for_partial_mux_prefers_left_edge_missing_for_right_cluster() -> None:
    sorted_slots, mode = _guess_sorted_slots_for_partial_mux(
        xs=[6.0, 6.1, 6.2, 6.3],
        frequencies=[6.1, 6.2, 6.3],
    )

    assert sorted_slots == [1, 2, 3]
    assert mode == "left-edge-missing-cluster-right"


def test_postprocess_allows_left_edge_missing_partial_mux_when_qid_slot_is_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i + 1, y=6, prominence=1.0))
        for i in range(3)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.1, 6.2, 6.3]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "1",
        )

    assert result.validation_error is None
    assert result.output_parameters["resonator_frequency"].value == 6.3
    annotations = result.figures[0].layout.annotations
    texts = [annotation["text"] for annotation in annotations]
    assert "left-edge-missing-cluster-right" in texts
    assert "Q00 / s1" in texts
    assert "Q02 / s2" in texts
    assert "Q01 / s3" in texts


def test_postprocess_rejects_left_edge_missing_partial_mux_when_qid_slot_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i + 1, y=6, prominence=1.0))
        for i in range(3)
    ]

    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy."
            "estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.1, 6.2, 6.3]),
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.estimate_minimum_usable_power",
            return_value=-40.0,
        ),
        patch(
            "qdash_qubex.tasks.cw.check_resonator_spectroscopy.create_marked_figure",
            return_value=raw_fig,
        ),
    ):
        result = task.postprocess(
            MagicMock(),
            "exec-1",
            RunResult(raw_result={"fig": raw_fig}),
            "3",
        )

    assert result.output_parameters == {}
    assert result.validation_error is not None
    assert "assigned_slot=0" in result.validation_error
    assert "detected_slots=[1, 2, 3]" in result.validation_error


def test_frequency_range_is_resolved_from_readout_box_when_unset(monkeypatch) -> None:
    task = CheckResonatorSpectroscopy()
    backend = MagicMock()
    exp = MagicMock()
    readout_box = exp.ctx.experiment_system.get_readout_box_for_qubit.return_value
    readout_box.traits.default_readout_frequency_range = (5.75, 6.75, 0.002)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    task.resolve_run_parameters(backend, "0")

    assert task.run_parameters["frequency_range"].value == (5.75, 6.75, 0.002)
    exp.ctx.experiment_system.get_readout_box_for_qubit.assert_called_once_with("Q00")


_LOW_BAND = (5.75, 6.75, 0.25)
_HIGH_BAND = (9.75, 10.75, 0.25)


def _mixed_band_task(monkeypatch) -> tuple[CheckResonatorSpectroscopy, MagicMock, list[Any]]:
    """A task resolved for qid 0 on a low-band box and qid 4 on a high-band box."""
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    exp = MagicMock()
    bands = {"Q00": _LOW_BAND, "Q04": _HIGH_BAND}

    def readout_box(label: str) -> MagicMock:
        return MagicMock(traits=MagicMock(default_readout_frequency_range=bands[label]))

    exp.ctx.experiment_system.get_readout_box_for_qubit.side_effect = readout_box
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    recorded: list[Any] = []
    for qid in ("0", "4"):
        task.resolve_run_parameters(MagicMock(), qid)
        recorded.append(task.run_parameters["frequency_range"].value)
    return task, exp, recorded


def test_a_batch_resolves_each_qids_own_readout_band(monkeypatch) -> None:
    _, _, recorded = _mixed_band_task(monkeypatch)

    # Each qid's recorded run parameters carry its own box's band.
    assert recorded == [_LOW_BAND, _HIGH_BAND]


def test_mixed_band_muxes_each_sweep_their_own_band(monkeypatch) -> None:
    from qdash_qubex.tasks.cw import check_resonator_spectroscopy as module

    task, _, _ = _mixed_band_task(monkeypatch)
    captured: dict[str, list[float]] = {}

    def multi_mux(_exp, labels, *, frequency_range, **_kwargs):
        captured.update({label: list(frequency_range[label]) for label in labels})
        return {label: {} for label in labels}

    monkeypatch.setattr(module, "supports_multi_mux_sweep", lambda _exp: True)
    monkeypatch.setattr(module, "centered_multi_mux_resonator_spectroscopy", multi_mux)

    task.batch_strategy.run(MagicMock(), ["0", "4"])

    assert captured["Q00"] == pytest.approx([5.75, 6.0, 6.25, 6.5])
    assert captured["Q04"] == pytest.approx([9.75, 10.0, 10.25, 10.5])


def test_mixed_band_muxes_swept_in_turn_each_use_their_own_band(monkeypatch) -> None:
    from qdash_qubex.tasks.cw import check_resonator_spectroscopy as module

    task, exp, _ = _mixed_band_task(monkeypatch)
    monkeypatch.setattr(module, "supports_multi_mux_sweep", lambda _exp: False)
    monkeypatch.setattr(module, "supports_centered_sweep", lambda _exp: False)

    task.batch_strategy.run(MagicMock(), ["0", "4"])

    swept = {
        call.kwargs["target"]: list(call.kwargs["frequency_range"])
        for call in exp.resonator_spectroscopy.call_args_list
    }
    assert swept["Q00"][0] == pytest.approx(5.75)
    assert swept["Q04"][0] == pytest.approx(9.75)


def test_run_parameters_only_expose_measurement_and_assignment_settings() -> None:
    assert set(CheckResonatorSpectroscopy.run_spec) == {
        "frequency_range",
        "power_range",
        "shots",
        "interval",
        "resonator_assignment_order",
    }


@pytest.mark.parametrize("assignment_order", [[0, 0, 1, 2], [0, 1, 2]])
@pytest.mark.parametrize("batch", [False, True])
def test_invalid_assignment_order_is_rejected_before_hardware(
    assignment_order: list[int], batch: bool
) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters["resonator_assignment_order"].value = tuple(assignment_order)
    get_experiment = MagicMock()
    task.get_experiment = get_experiment

    def run() -> None:
        if batch:
            task.batch_strategy.run(MagicMock(), ["0", "1"])
        else:
            task.run(MagicMock(), "0")

    with pytest.raises(ValueError, match="must contain each qubit offset"):
        run()

    get_experiment.assert_not_called()


def test_measurement_settings_are_forwarded_to_qubex(monkeypatch) -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters["shots"].value = 321
    task.run_parameters["interval"].value = 654.0
    exp = MagicMock()
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)

    task.run(MagicMock(), "0")

    kwargs = exp.resonator_spectroscopy.call_args.kwargs
    assert kwargs["n_shots"] == 321
    assert kwargs["shot_interval"] == 654.0


def test_default_interval_leaves_headroom_for_quel1_skew_padding() -> None:
    assert CheckResonatorSpectroscopy.run_spec["interval"].default == 256.0
    assert CheckResonatorSpectroscopy().run_parameters["interval"].get_value() == 256.0


@pytest.mark.parametrize("batch", [False, True])
def test_default_interval_is_forwarded_to_qubex(monkeypatch, batch: bool) -> None:
    task = CheckResonatorSpectroscopy()
    exp = MagicMock()
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)

    if batch:
        task.batch_strategy.run(MagicMock(), ["0", "1"])
    else:
        task.run(MagicMock(), "0")

    assert exp.resonator_spectroscopy.call_args.kwargs["shot_interval"] == 256.0


def test_frequency_range_can_be_overridden_per_task() -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    task.run_parameters["frequency_range"].value = (5.8, 6.15, 0.1)

    assert list(task._frequency_range()) == pytest.approx([5.8, 5.9, 6.0, 6.1])


def test_explicit_frequency_range_is_not_resolved_from_readout_box() -> None:
    task = CheckResonatorSpectroscopy()
    task.run_parameters["frequency_range"].value = (5.8, 6.15, 0.1)
    backend = MagicMock()

    task.resolve_run_parameters(backend, "0")

    backend.get_experiment.assert_not_called()


def test_prepare_analysis_figure_ignores_spike_ranges_outside_custom_sweep() -> None:
    task = CheckResonatorSpectroscopy()
    raw_fig = go.Figure(
        go.Heatmap(
            x=[5.7, 5.8, 5.9],
            y=[-30.0],
            z=[[1.0, 2.0, 3.0]],
        )
    )

    analysis_fig = task._prepare_analysis_figure(raw_fig)

    assert list(analysis_fig.data[0].z[0]) == [1.0, 2.0, 3.0]


def test_prepare_analysis_figure_ignores_spike_ranges_not_sampled_by_custom_step() -> None:
    task = CheckResonatorSpectroscopy()
    raw_fig = go.Figure(
        go.Heatmap(
            x=[5.95, 5.96, 5.97, 5.98, 5.99, 6.0, 6.01],
            y=[-30.0],
            z=[[1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]],
        )
    )

    analysis_fig = task._prepare_analysis_figure(raw_fig)

    assert list(analysis_fig.data[0].z[0]) == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]
