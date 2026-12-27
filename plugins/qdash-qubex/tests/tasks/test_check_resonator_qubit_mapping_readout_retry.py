"""Tests for the lower-readout-power column retry of CheckResonatorQubitMapping."""

import dataclasses
import math
from typing import Any

import numpy as np
import pytest
from test_check_resonator_qubit_mapping import (
    F01,
    FakeExperiment,
    _install_fake_multiplexing,
    _install_flagged_multiplexing,
    _make_task,
    _published_window,
)
from typing_extensions import override

from qdash_qubex.analysis.spectroscopy import MultiPowerMappingResult, QubitMappingOutcome
from qdash_qubex.tasks.cw._mapping import readout_retry as mapping_readout_retry
from qdash_qubex.tasks.cw._mapping import results as mapping_results

RETRIED_AMPLITUDE = 0.10 * 10 ** (-5.0 / 20.0)


class NoisyReadoutExperiment(FakeExperiment):
    """Reading out C0 (10.10 GHz) at ``noise_amplitude`` or above is telegraph noise.

    C0 belongs to Q01, so with the stored 0.10 amplitude Q01 has no usable
    response; 5 dB lower (about 0.056) the readout is clean.
    """

    def __init__(self, noise_amplitude: float = 0.09) -> None:
        super().__init__()
        self.noise_amplitude = noise_amplitude

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if kwargs["readout_frequency"] != 10.10 or kwargs["readout_amplitude"] < (
            self.noise_amplitude
        ):
            return result
        frequencies = result["frequency_range"]
        high = np.resize([True, False, True, False, False], frequencies.size)
        rows = [
            self._rng.normal(0.0, 0.02, frequencies.size)
            + np.where(high, self._rng.uniform(2.0, 3.0, frequencies.size), 0.0)
            for _ in result["power_range"]
        ]
        return {**result, "data": np.vstack(rows)}


def _retry_calls(exp: FakeExperiment) -> list[tuple[str, dict[str, Any]]]:
    return exp.calls[16:]


def test_noisy_column_is_retried_alone_and_recovered_qubit_publishes_lower_power(
    monkeypatch, caplog
) -> None:
    exp = NoisyReadoutExperiment()
    task, backend = _make_task(monkeypatch, exp)
    monkeypatch.setattr(mapping_readout_retry, "run_logger", lambda fallback: fallback)
    figure_candidates: list[Any] = []
    create_figure = mapping_results.create_mapping_grid_figure

    def recording_figure(*args: Any, **kwargs: Any) -> Any:
        figure_candidates.append(args[4])
        return create_figure(*args, **kwargs)

    monkeypatch.setattr(mapping_results, "create_mapping_grid_figure", recording_figure)

    with caplog.at_level("INFO", logger=mapping_readout_retry.logger.name):
        run_result = task.run(backend, "0")

    retry = _retry_calls(exp)
    assert [target for target, _kwargs in retry] == ["Q00", "Q01", "Q02", "Q03"]
    for _target, kwargs in retry:
        assert kwargs["readout_frequency"] == 10.10
        assert kwargs["readout_amplitude"] == pytest.approx(RETRIED_AMPLITUDE)
        np.testing.assert_array_equal(kwargs["power_range"], [-15.0, 0.0])
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    assert len(raw["spectroscopy"]) == 16
    assert "recovered qid(s) ['1']" in caplog.text
    assert "1" in raw["windows"]

    outputs = task.postprocess(backend, "1", run_result).output_parameters
    assert figure_candidates[0][0].readout_amplitude == pytest.approx(RETRIED_AMPLITUDE)
    assert outputs["resonator_frequency"].value == 10.10
    assert outputs["readout_amplitude"].value == pytest.approx(RETRIED_AMPLITUDE)
    assert outputs["optimal_power"].value == pytest.approx(-25.0)
    window_min, window_max = _published_window(outputs)
    assert window_min < 4.3 < window_max
    untouched = task.postprocess(backend, "0", run_result).output_parameters
    assert untouched["readout_amplitude"].value == 0.11
    assert untouched["optimal_power"].value == -19.0


def _assert_initial_mapping_kept(raw: dict[str, Any]) -> None:
    mapping = raw["mapping"]
    assert mapping.outcomes["1"].status == "no_response"
    assert {candidate.readout_amplitude for candidate in mapping.candidates} == {
        0.10,
        0.11,
        0.12,
        0.13,
    }
    assert "1" not in raw["windows"]
    assert len(raw["spectroscopy"]) == 16


def test_retry_that_publishes_no_additional_qubit_is_discarded(monkeypatch, caplog) -> None:
    exp = NoisyReadoutExperiment(noise_amplitude=0.0)  # still noisy at the lower power
    task, backend = _make_task(monkeypatch, exp)
    monkeypatch.setattr(mapping_readout_retry, "run_logger", lambda fallback: fallback)

    with caplog.at_level("INFO", logger=mapping_readout_retry.logger.name):
        run_result = task.run(backend, "0")

    assert len(_retry_calls(exp)) == 4
    _assert_initial_mapping_kept(run_result.raw_result)
    assert "publishes no additional qubit" in caplog.text
    assert task.postprocess(backend, "1", run_result).output_parameters == {}


def test_retry_that_loses_a_published_qubit_is_discarded(monkeypatch, caplog) -> None:
    exp = NoisyReadoutExperiment()
    task, backend = _make_task(monkeypatch, exp)
    monkeypatch.setattr(mapping_readout_retry, "run_logger", lambda fallback: fallback)
    solve = mapping_readout_retry.solve_resonator_qubit_mapping_multi_power

    def solve_losing_qid_2(*args: Any, **kwargs: Any) -> MultiPowerMappingResult:
        selection = solve(*args, **kwargs)
        lost = QubitMappingOutcome("2", "ambiguous", None, 0.0, 1.0, "forced")
        outcomes = {**selection.mapping.outcomes, "2": lost}
        mapping = dataclasses.replace(selection.mapping, outcomes=outcomes)
        return dataclasses.replace(selection, mapping=mapping)

    monkeypatch.setattr(
        mapping_readout_retry, "solve_resonator_qubit_mapping_multi_power", solve_losing_qid_2
    )

    with caplog.at_level("INFO", logger=mapping_readout_retry.logger.name):
        raw = task.run(backend, "0").raw_result

    assert len(_retry_calls(exp)) == 4
    _assert_initial_mapping_kept(raw)
    assert raw["mapping"].outcomes["2"].status == "mapped"
    assert "it loses ['2']" in caplog.text


def test_no_response_column_is_not_retried(monkeypatch) -> None:
    # Q01 never responds and C0 reads out cleanly: nothing to recover.
    exp = FakeExperiment({("Q00", 10.20): 0.5, ("Q02", 10.30): 0.5, ("Q03", 10.40): 0.5})
    task, backend = _make_task(monkeypatch, exp)

    mapping = task.run(backend, "0").raw_result["mapping"]

    assert mapping.outcomes["1"].status == "no_response"
    assert len(exp.calls) == 16


@pytest.mark.parametrize("step", [0.0, None])
def test_zero_or_blank_retry_step_disables_retry(monkeypatch, step: float | None) -> None:
    exp = NoisyReadoutExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["readout_power_retry_step"].value = step

    mapping = task.run(backend, "0").raw_result["mapping"]

    assert len(exp.calls) == 16
    assert mapping.outcomes["1"].status == "no_response"


@pytest.mark.parametrize(
    ("step", "match"),
    [
        (3.0, "readout_power_retry_step must be finite and at most 0"),
        (math.nan, "'readout_power_retry_step' must be finite"),
        (math.inf, "'readout_power_retry_step' must be finite"),
    ],
)
def test_positive_or_non_finite_retry_step_fails_before_measuring(
    monkeypatch, step: float, match: str
) -> None:
    exp = NoisyReadoutExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["readout_power_retry_step"].value = step

    with pytest.raises(ValueError, match=match):
        task.run(backend, "0")
    assert exp.calls == []


def test_snapshot_without_retry_step_uses_default_retry(monkeypatch) -> None:
    exp = NoisyReadoutExperiment()
    task, backend = _make_task(monkeypatch, exp)
    del task.run_parameters["readout_power_retry_step"]

    mapping = task.run(backend, "0").raw_result["mapping"]

    assert len(_retry_calls(exp)) == 4
    assert mapping.outcomes["1"].status == "mapped"


def test_multiplex_readout_retries_the_column_through_multiplexed_readout(monkeypatch) -> None:
    exp = NoisyReadoutExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_fake_multiplexing(monkeypatch, task)  # pair measurements fail

    raw = task.run(backend, "0").raw_result

    retry = calls[4:]
    assert [call["qubit"] for call in retry] == ["Q00", "Q01", "Q02", "Q03"]
    for call in retry:
        (readout,) = call["readouts"]
        assert readout.frequency == 10.10
        assert readout.readout_amplitude == pytest.approx(RETRIED_AMPLITUDE)
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")


class ReadoutPowerCrosstalkExperiment(FakeExperiment):
    """Q01 and Q02 cross-respond on each other's resonator only when it is read out too hard.

    C0 (0.10) and C2 (0.12) are stored above ``crosstalk_amplitude``; 5 dB lower
    both read out cleanly, so only the readout-power retry resolves the ambiguity.
    """

    crosstalk_amplitude = 0.09

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        readout = round(kwargs["readout_frequency"], 6)
        if (target, readout) not in {("Q01", 10.30), ("Q02", 10.10)} or (
            kwargs["readout_amplitude"] < self.crosstalk_amplitude
        ):
            return result
        frequencies = result["frequency_range"]
        crosstalk = 0.4 / (1.0 + ((frequencies - F01[target]) / 0.05) ** 2)
        return {**result, "data": np.asarray(result["data"]) + crosstalk}


def test_readout_retry_that_resolves_crosstalk_skips_drive_retries_and_fallback(
    monkeypatch,
) -> None:
    exp = ReadoutPowerCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_fake_multiplexing(monkeypatch, task)  # pair measurements fail

    raw = task.run(backend, "0").raw_result

    # The initial sweep, then only the C0 and C2 columns at the initial drive powers.
    assert [len(call["readouts"]) for call in calls] == [4] * 4 + [2] * 4
    for call in calls:
        np.testing.assert_array_equal(call["power_range"], [-15.0, 0.0])
    assert {readout.frequency for call in calls[4:] for readout in call["readouts"]} == {
        10.10,
        10.30,
    }
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0, 0.0])
    assert len(raw["traces_by_power"]) == 2
    assert not any(key.endswith("dB") for key in raw["spectroscopy"])
    assert len(raw["spectroscopy"]) == 16


class NoisyReadoutWithMultiplexCrosstalkExperiment(NoisyReadoutExperiment):
    """C0 is noisy at its stored readout power; Q02 and Q03 crosstalk only when multiplexed."""

    def __init__(self) -> None:
        super().__init__()
        self.multiplexed = False
        self.modes: list[str] = []

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.modes.append("multiplexed" if self.multiplexed else "pair")
        result = super().qubit_spectroscopy(target, **kwargs)
        readout = round(kwargs["readout_frequency"], 6)
        if not self.multiplexed or (target, readout) not in {("Q02", 10.40), ("Q03", 10.30)}:
            return result
        frequencies = result["frequency_range"]
        crosstalk = 0.4 / (1.0 + ((frequencies - F01[target]) / 0.05) ** 2)
        return {**result, "data": np.asarray(result["data"]) + crosstalk}


def test_accepted_readout_retry_carries_into_drive_retries_and_pair_fallback(
    monkeypatch,
) -> None:
    exp = NoisyReadoutWithMultiplexCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    run_result = task.run(backend, "0")

    def c0_amplitudes(call: dict[str, Any]) -> list[float]:
        return [r.readout_amplitude for r in call["readouts"] if r.frequency == 10.10]

    powers = [np.asarray(call["power_range"]).tolist() for call in calls]
    assert powers == [[-15.0, 0.0]] * 8 + [[-25.0]] * 4 + [[-35.0]] * 4
    assert all(c0_amplitudes(call) == [0.10] for call in calls[:4])
    # The retry of C0, C2 and C3 recovers Q01 and is kept, so every later
    # measurement reads C0 out at the lower readout power.
    for call in calls[4:]:
        assert c0_amplitudes(call) == [pytest.approx(RETRIED_AMPLITUDE)]
    pairs = [
        (target, kwargs)
        for (target, kwargs), mode in zip(exp.calls, exp.modes, strict=True)
        if mode == "pair"
    ]
    # Only the crosstalk-ambiguous Q02 and Q03 rows fall back, at the lowest initial power.
    assert len(pairs) == 8
    assert {target for target, _kwargs in pairs} == {"Q02", "Q03"}
    for _target, kwargs in pairs:
        np.testing.assert_array_equal(kwargs["power_range"], [-15.0])
        if kwargs["readout_frequency"] == 10.10:
            assert kwargs["readout_amplitude"] == pytest.approx(RETRIED_AMPLITUDE)
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0])
    outputs = task.postprocess(backend, "1", run_result).output_parameters
    assert outputs["readout_amplitude"].value == pytest.approx(RETRIED_AMPLITUDE)
    assert outputs["optimal_power"].value == pytest.approx(-25.0)
