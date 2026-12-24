from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import plotly.graph_objects as go
import pytest

from qdash.plugin_sdk import InputParameterModel as ParameterModel
from qdash.plugin_sdk import RunResult
from qdash_qubex.tasks.one_qubit_coarse._adaptive_chevron import (
    target_amplitude_scale_bounds,
)
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import (
    DEFAULT_MINIMUM_PEAK_BACKGROUND_RMS_RATIO,
    CheckAdaptiveChevron,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any


def test_adaptive_chevron_uses_operational_frequency_with_legacy_fallback() -> None:
    frequency_spec = CheckAdaptiveChevron.input_spec["control_frequency"]

    assert frequency_spec.fallback_parameter_names == ("coarse_qubit_frequency",)


def test_chevron_control_amplitude_requires_database_value() -> None:
    spec = CheckAdaptiveChevron.input_spec["coarse_control_amplitude"]

    assert spec.resolution == "database_required"
    assert spec.default is None


@pytest.mark.parametrize("value", [1e-4, 0.07, 1.0])
def test_chevron_control_amplitude_accepts_inclusive_bounds(value: float) -> None:
    CheckAdaptiveChevron.input_spec["coarse_control_amplitude"].validate_effective_value(
        "coarse_control_amplitude", value
    )


@pytest.mark.parametrize(
    "value", [0.000099, 1.000001, float("nan"), float("inf"), None, True, "0.5"]
)
def test_chevron_control_amplitude_rejects_invalid_values(value: Any) -> None:
    with pytest.raises(ValueError, match="coarse_control_amplitude"):
        CheckAdaptiveChevron.input_spec["coarse_control_amplitude"].validate_effective_value(
            "coarse_control_amplitude", value
        )


class _DummyExperiment:
    def __init__(self) -> None:
        self.params = SimpleNamespace(readout_amplitude={"Q00": 0.0})
        self.modified_frequency_calls: list[dict[str, float]] = []

    def get_qubit_label(self, qid: int) -> str:
        assert qid == 0
        return "Q00"

    def get_resonator_label(self, qid: int) -> str:
        assert qid == 0
        return "RQ00"

    def modified_frequencies(self, frequencies: dict[str, float]):
        self.modified_frequency_calls.append(frequencies)
        return nullcontext()


def test_check_chevron_run_uses_adaptive_helper(monkeypatch) -> None:
    task = CheckAdaptiveChevron()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["readout_frequency"] = ParameterModel(value=6.1, unit="GHz")
    task.input_parameters["readout_amplitude"] = ParameterModel(value=0.031, unit="a.u.")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.07, unit="a.u.")

    exp = _DummyExperiment()
    captured: dict[str, object] = {}

    def fake_get_experiment(_backend):
        return exp

    def fake_save_calibration(_backend):
        return None

    def fake_estimate_qubit_frequency_from_chevron_adaptive(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            data={
                "resonant_frequencies": {"Q00": 4.321},
                "target_amplitudes": {"Q00": 0.086},
                "peak_background_rms_ratios": {"Q00": 8.5},
                "results": {
                    "Q00": {
                        "omega_q": 4.321,
                        "omega_rabi": 0.011,
                        "peak_background_rms_ratio": 8.5,
                        "frequency_used": 4.25,
                        "amplitude_used": 0.082,
                    }
                },
                "search_results": {
                    "Q00": {
                        "omega_q": 4.3,
                        "omega_rabi": 0.0105,
                        "peak_background_rms_ratio": 7.0,
                        "frequency_used": 4.25,
                        "amplitude_used": 0.07,
                    }
                },
            },
            figures={
                "Q00_search_measurement": go.Figure(),
                "Q00_search_transform": go.Figure(),
                "Q00_measurement": go.Figure(),
                "Q00_transform": go.Figure(),
            },
        )

    monkeypatch.setattr(task, "get_experiment", fake_get_experiment)
    monkeypatch.setattr(task, "save_calibration", fake_save_calibration)
    monkeypatch.setattr(
        "qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron."
        "estimate_qubit_frequency_from_chevron_adaptive",
        fake_estimate_qubit_frequency_from_chevron_adaptive,
    )

    result = task.run(backend=cast("QubexBackend", object()), qid="0")

    assert captured["exp"] is exp
    assert captured["targets"] == ["Q00"]
    assert captured["frequencies"] == {"Q00": 4.25}
    assert captured["amplitudes"] == {"Q00": 0.07}
    assert captured["n_shots"] == 256
    assert captured["shot_interval"] == 153600.0
    assert "peak_background_rms_threshold" not in captured
    assert captured["target_amplitude_scale_bounds"] == (0.1, 10.0)
    assert exp.modified_frequency_calls == [{"Q00": 4.25, "RQ00": 6.1}]
    assert captured["plot"] is False
    assert captured["save_image"] is False
    assert result.raw_result["resonant_frequencies"]["Q00"] == 4.321
    assert result.raw_result["target_amplitudes"]["Q00"] == 0.086
    assert result.raw_result["control_amplitude_used"] == 0.07
    assert len(result.raw_result["attempts"]) == 1
    assert result.raw_result["readout_amplitude_used"] == 0.031


class TestTargetAmplitudeScaleBounds:
    """anemone Q41: a 1.0 seed rescaled by up to 10x crashed the final Rect pulse."""

    @pytest.mark.parametrize(
        ("control_amplitude", "expected"),
        [(1.0, (0.1, 1.0)), (0.5, (0.1, 2.0)), (0.1, (0.1, 10.0)), (0.05, (0.1, 10.0))],
    )
    def test_caps_upper_bound_at_full_scale(
        self, control_amplitude: float, expected: tuple[float, float]
    ) -> None:
        assert target_amplitude_scale_bounds(control_amplitude) == expected

    @pytest.mark.parametrize(
        "control_amplitude", [1e-4, 0.07, 0.29, 0.3, 0.7, 0.95, 0.9999999, 1.0]
    )
    def test_rescaled_amplitude_never_exceeds_full_scale(self, control_amplitude: float) -> None:
        min_scale, max_scale = target_amplitude_scale_bounds(control_amplitude)

        assert control_amplitude * max_scale <= 1.0
        assert 0.0 < min_scale <= max_scale

    @pytest.mark.parametrize("control_amplitude", [0.0, -0.1, float("nan")])
    def test_rejects_non_positive_amplitude(self, control_amplitude: float) -> None:
        with pytest.raises(ValueError, match="control_amplitude must be positive"):
            target_amplitude_scale_bounds(control_amplitude)

    def test_run_passes_capped_bounds_for_each_attempt(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task = CheckAdaptiveChevron()
        task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
        task.input_parameters["readout_frequency"] = ParameterModel(value=6.1, unit="GHz")
        task.input_parameters["readout_amplitude"] = ParameterModel(value=0.031, unit="a.u.")
        task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.5, unit="a.u.")
        calls: list[tuple[dict[str, float], tuple[float, float]]] = []

        def fake_estimate(**kwargs: Any) -> SimpleNamespace:
            calls.append((kwargs["amplitudes"], kwargs["target_amplitude_scale_bounds"]))
            return SimpleNamespace(data=_chevron_data(3.2), figures={})

        monkeypatch.setattr(task, "get_experiment", lambda _backend: _DummyExperiment())
        monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
        monkeypatch.setattr(
            "qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron."
            "estimate_qubit_frequency_from_chevron_adaptive",
            fake_estimate,
        )

        task.run(backend=cast("QubexBackend", object()), qid="0")

        assert calls == [({"Q00": 0.5}, (0.1, 2.0)), ({"Q00": 1.0}, (0.1, 1.0))]


def test_check_chevron_postprocess_handles_adaptive_search_figures(monkeypatch) -> None:
    task = CheckAdaptiveChevron()
    task.input_parameters["readout_amplitude"] = ParameterModel(value=0.031, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    run_result = RunResult(
        raw_result={
            "resonant_frequencies": {"Q00": 4.321},
            "peak_background_rms_ratios": {"Q00": 8.5},
            "target_amplitudes": {"Q00": 0.086},
            "readout_amplitude_used": 0.031,
            "figures": {
                "Q00_measurement": go.Figure(),
                "Q00_transform": go.Figure(),
                "Q00_search_measurement": go.Figure(),
                "Q00_search_transform": go.Figure(),
            },
        }
    )

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=run_result,
        qid="0",
    )

    assert result.output_parameters["qubit_frequency"].value == 4.321
    assert result.output_parameters["control_amplitude"].value == 0.086
    assert "readout_amplitude" not in result.output_parameters
    assert len(result.figures) == 5
    assert result.validation_error is None


@pytest.mark.parametrize(
    ("ratios", "expected_error"),
    [
        ({"Q00": 4.99}, "peak/background RMS ratio for Q00 is below minimum 5.0"),
        ({}, "peak/background RMS ratio for Q00 is missing"),
        ({"Q00": float("nan")}, "peak/background RMS ratio for Q00 is non-finite"),
        ({"Q00": "invalid"}, "peak/background RMS ratio for Q00 is not numeric"),
    ],
)
def test_check_chevron_postprocess_rejects_invalid_peak_background_rms_ratio(
    monkeypatch: pytest.MonkeyPatch,
    ratios: dict[str, object],
    expected_error: str,
) -> None:
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": ratios,
                "target_amplitudes": {"Q00": 0.086},
            }
        ),
        qid="0",
    )

    assert result.validation_error is not None
    assert expected_error in result.validation_error


def test_check_chevron_postprocess_accepts_peak_background_rms_ratio_at_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": {"Q00": DEFAULT_MINIMUM_PEAK_BACKGROUND_RMS_RATIO},
                "target_amplitudes": {"Q00": 0.086},
            }
        ),
        qid="0",
    )

    assert result.validation_error is None


def test_check_chevron_postprocess_uses_configured_peak_background_rms_ratio_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckAdaptiveChevron()
    task.run_parameters["minimum_peak_background_rms_ratio"].value = 8.0
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": {"Q00": 7.9},
                "target_amplitudes": {"Q00": 0.086},
            }
        ),
        qid="0",
    )

    assert result.validation_error is not None
    assert "below minimum 8.0" in result.validation_error


@pytest.mark.parametrize("threshold", [-0.1, float("nan"), float("inf"), "invalid"])
def test_check_chevron_postprocess_rejects_invalid_peak_background_rms_ratio_threshold(
    monkeypatch: pytest.MonkeyPatch,
    threshold: object,
) -> None:
    task = CheckAdaptiveChevron()
    task.run_parameters["minimum_peak_background_rms_ratio"].value = cast("Any", threshold)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": {"Q00": 8.5},
                "target_amplitudes": {"Q00": 0.086},
            }
        ),
        qid="0",
    )

    assert result.validation_error is not None
    assert "minimum_peak_background_rms_ratio" in result.validation_error


@pytest.mark.parametrize(
    "target_amplitudes",
    [
        {},
        {"Q00": float("nan")},
        {"Q00": "invalid"},
        {"Q00": 0.0},
        {"Q00": -0.1},
        {"Q00": 1e-8},
        {"Q00": 1e-4},
        {"Q00": 1e-3},
    ],
)
def test_check_chevron_postprocess_rejects_invalid_target_control_amplitude(
    monkeypatch: pytest.MonkeyPatch,
    target_amplitudes: dict[str, object],
) -> None:
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": {"Q00": 8.5},
                "target_amplitudes": target_amplitudes,
            }
        ),
        qid="0",
    )

    assert result.output_parameters["control_amplitude"].value is None
    assert result.validation_error is not None
    assert "target control amplitude for Q00" in result.validation_error


@pytest.mark.parametrize(
    ("target_amplitude", "expected_amplitude"),
    [(0.0011, 0.0011), (0.01, 0.01), (0.0127, 0.0127), (2.0, 1.0)],
)
def test_check_chevron_postprocess_clips_target_control_amplitude(
    monkeypatch: pytest.MonkeyPatch,
    target_amplitude: float,
    expected_amplitude: float,
) -> None:
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": {"Q00": 8.5},
                "target_amplitudes": {"Q00": target_amplitude},
            }
        ),
        qid="0",
    )

    assert result.output_parameters["control_amplitude"].value == expected_amplitude
    assert result.validation_error is None


def test_check_chevron_postprocess_explains_a_lower_clamped_amplitude(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 64Qv3 Q49/Q55: a spurious upper-band arc fitted to the 1e-4 amplitude floor.
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": {"Q00": 4.321},
                "peak_background_rms_ratios": {"Q00": 8.5},
                "target_amplitudes": {"Q00": 1e-4},
            }
        ),
        qid="0",
    )

    assert result.validation_error == (
        "CheckAdaptiveChevron target control amplitude for Q00 must be above 0.001: 0.0001 "
        "(likely a spurious low-amplitude chevron arc)"
    )


@pytest.mark.parametrize(
    ("resonant_frequencies", "expected_error", "expected_output"),
    [
        ({}, "qubit frequency for Q00 is missing", None),
        ({"Q00": float("nan")}, "qubit frequency for Q00 is non-finite", None),
        ({"Q00": "invalid"}, "qubit frequency for Q00 is not numeric", None),
        ({"Q00": 2.49}, "qubit frequency for Q00 is below minimum 2.5", 2.49),
    ],
)
def test_check_chevron_postprocess_rejects_invalid_qubit_frequency(
    monkeypatch: pytest.MonkeyPatch,
    resonant_frequencies: dict[str, object],
    expected_error: str,
    expected_output: float | None,
) -> None:
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "resonant_frequencies": resonant_frequencies,
                "peak_background_rms_ratios": {"Q00": 8.5},
                "target_amplitudes": {"Q00": 0.086},
                "figures": {"Q00_measurement": go.Figure()},
            }
        ),
        qid="0",
    )

    assert result.output_parameters["qubit_frequency"].value == expected_output
    assert result.validation_error is not None
    assert expected_error in result.validation_error


def test_check_chevron_postprocess_rejects_unsupported_result_type(monkeypatch) -> None:
    task = CheckAdaptiveChevron()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    with pytest.raises(
        TypeError,
        match="estimate_qubit_frequency_from_chevron_adaptive returned unsupported data type",
    ):
        task.postprocess(
            backend=cast("QubexBackend", object()),
            execution_id="exec-1",
            run_result=RunResult(raw_result=object()),
            qid="0",
        )


def test_check_chevron_run_requires_db_readout_amplitude(monkeypatch) -> None:
    task = CheckAdaptiveChevron()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["readout_frequency"] = ParameterModel(value=6.1, unit="GHz")
    task.input_parameters["readout_amplitude"] = ParameterModel(value=None)

    monkeypatch.setattr(task, "get_experiment", lambda _backend: _DummyExperiment())

    with pytest.raises(ValueError, match="readout_amplitude input parameter is required"):
        task.run(backend=cast("QubexBackend", object()), qid="0")


def _chevron_data(ratio: float, target_amplitude: float = 0.05) -> dict[str, Any]:
    return {
        "resonant_frequencies": {"Q00": 4.321},
        "target_amplitudes": {"Q00": target_amplitude},
        "peak_background_rms_ratios": {"Q00": ratio},
    }


def _retry_task(
    monkeypatch: pytest.MonkeyPatch,
    scripted: list[dict[str, Any]],
    *,
    seed_amplitude: float = 0.005,
) -> tuple[CheckAdaptiveChevron, list[float]]:
    task = CheckAdaptiveChevron()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["readout_frequency"] = ParameterModel(value=6.1, unit="GHz")
    task.input_parameters["readout_amplitude"] = ParameterModel(value=0.031, unit="a.u.")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(
        value=seed_amplitude, unit="a.u."
    )
    calls: list[float] = []

    def fake_run_adaptive_chevron(
        *, exp: Any, label: str, qubit_frequency: float, control_amplitude: float
    ) -> dict[str, Any]:
        calls.append(control_amplitude)
        return dict(scripted[min(len(calls), len(scripted)) - 1])

    monkeypatch.setattr(task, "get_experiment", lambda _backend: _DummyExperiment())
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "_run_adaptive_chevron", fake_run_adaptive_chevron)
    return task, calls


def _run_and_postprocess(task: CheckAdaptiveChevron) -> tuple[dict[str, Any], Any]:
    run_result = task.run(backend=cast("QubexBackend", object()), qid="0")
    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=run_result,
        qid="0",
    )
    return run_result.raw_result, result


class TestHigherPowerRetry:
    """64Qv3 20261205-003: Q21/Q22/Q37/Q55 failed with a 4x-20x too weak coarse amplitude."""

    def test_passing_first_attempt_measures_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(8.5)])

        raw, result = _run_and_postprocess(task)

        assert calls == [0.005]
        assert raw["control_amplitude_used"] == 0.005
        assert raw["attempts"][0]["accepted"] is True
        assert result.validation_error is None

    def test_weak_peak_retries_at_plus_10_db_and_stops_on_pass(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task, calls = _retry_task(
            monkeypatch, [_chevron_data(3.2, 0.004), _chevron_data(9.0, 0.045)]
        )

        raw, result = _run_and_postprocess(task)

        assert calls == pytest.approx([0.005, 0.005 * 10**0.5])
        assert raw["control_amplitude_used"] == pytest.approx(0.005 * 10**0.5)
        assert [attempt["accepted"] for attempt in raw["attempts"]] == [False, True]
        assert "below minimum 5.0" in raw["attempts"][0]["reason"]
        assert raw["attempts"][0]["peak_background_rms_ratio"] == 3.2
        assert result.output_parameters["control_amplitude"].value == 0.045
        assert result.validation_error is None

    def test_lower_clamped_amplitude_retries_until_a_real_arc(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(8.5, 1e-4), _chevron_data(8.0, 0.04)])

        raw, result = _run_and_postprocess(task)

        assert len(calls) == 2
        assert "spurious low-amplitude" in raw["attempts"][0]["reason"]
        assert result.output_parameters["control_amplitude"].value == 0.04
        assert result.validation_error is None

    def test_all_attempts_failing_report_the_strongest_peak(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task, calls = _retry_task(
            monkeypatch,
            [_chevron_data(3.2), _chevron_data(4.6), _chevron_data(float("nan"))],
        )

        raw, result = _run_and_postprocess(task)

        assert calls == pytest.approx([0.005, 0.005 * 10**0.5, 0.05])
        assert raw["control_amplitude_used"] == pytest.approx(0.005 * 10**0.5)
        assert raw["peak_background_rms_ratios"] == {"Q00": 4.6}
        assert raw["attempts"][2]["peak_background_rms_ratio"] is None
        assert result.validation_error is not None
        assert "below minimum 5.0: 4.6" in result.validation_error

    def test_all_attempts_without_a_finite_ratio_keep_the_last(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task, _ = _retry_task(monkeypatch, [_chevron_data(float("nan"))])

        raw, result = _run_and_postprocess(task)

        assert raw["control_amplitude_used"] == pytest.approx(0.05)
        assert "non-finite" in str(result.validation_error)

    def test_empty_offsets_disable_retries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(3.2)])
        task.run_parameters["retry_power_offsets_db"].value = []

        raw, result = _run_and_postprocess(task)

        assert calls == [0.005]
        assert len(raw["attempts"]) == 1
        assert result.validation_error is not None

    def test_retries_cap_at_full_scale_without_repeating_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(3.2)], seed_amplitude=0.5)

        _run_and_postprocess(task)

        assert calls == [0.5, 1.0]

    def test_huge_offset_caps_at_full_scale_instead_of_overflowing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(3.2)])
        task.run_parameters["retry_power_offsets_db"].value = [10000.0]

        _run_and_postprocess(task)

        assert calls == [0.005, 1.0]

    @pytest.mark.parametrize(
        "offsets", [[float("nan")], ["loud"], [True], [-10.0], [10.0, -10000.0]]
    )
    def test_invalid_offsets_are_rejected_before_measuring(
        self, monkeypatch: pytest.MonkeyPatch, offsets: Any
    ) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(8.5)])
        task.run_parameters["retry_power_offsets_db"].value = offsets

        with pytest.raises(ValueError, match="retry_power_offsets_db"):
            task.run(backend=cast("QubexBackend", object()), qid="0")
        assert calls == []


class TestSnapshotsWithoutRetryParameters:
    """Snapshots recorded before the higher-power retry lack retry_power_offsets_db."""

    def test_run_falls_back_to_the_declared_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        task, calls = _retry_task(monkeypatch, [_chevron_data(3.2), _chevron_data(9.0)])
        del task.run_parameters["retry_power_offsets_db"]

        _, result = _run_and_postprocess(task)

        assert calls == pytest.approx([0.005, 0.005 * 10**0.5])
        assert result.validation_error is None

    def test_resolve_restores_the_missing_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        task, _ = _retry_task(monkeypatch, [_chevron_data(8.5)])
        del task.run_parameters["retry_power_offsets_db"]
        task.run_parameters["readout_duration"].value = None
        session = SimpleNamespace(readout_duration=512.0)
        monkeypatch.setattr(task, "get_experiment", lambda _backend: session)

        task.resolve_run_parameters(cast("QubexBackend", object()), "0")

        assert task.run_parameters["retry_power_offsets_db"].get_value() == [10.0, 20.0]
