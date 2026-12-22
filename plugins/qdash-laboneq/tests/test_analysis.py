"""The projections and derived values the tasks analyze with."""

from __future__ import annotations

import tracemalloc

import numpy as np
import pytest

from qdash_laboneq.analysis.fitting import (
    FitError,
    FitResult,
    fit_cosine_rabi,
    fit_damped_cosine,
    fit_lorentzian,
)
from qdash_laboneq.analysis.signal import excited_population, magnitude, projected_signal
from qdash_laboneq.tasks.one_qubit_coarse.check_rabi import half_pi_amplitude


def test_calibration_traces_turn_iq_into_population() -> None:
    ground, excited = 0.2 + 0.1j, -0.4 + 0.9j
    population = np.array([0.0, 0.25, 1.0])
    data = ground + (excited - ground) * population + 0.05j * (excited - ground)
    np.testing.assert_allclose(
        excited_population(data, {"g": ground, "e": excited}), population, atol=1e-12
    )
    signal, title = projected_signal(data, {"g": ground, "e": excited})
    assert title == "Excited-state population"
    np.testing.assert_allclose(signal, population, atol=1e-12)


def test_without_calibration_traces_the_principal_axis_is_used() -> None:
    data = np.array([0, 1, 2, 3]) * (1 + 1j)
    signal, title = projected_signal(data, {})
    assert title.startswith("Projected IQ")
    assert np.ptp(signal) == pytest.approx(3 * np.sqrt(2))


def test_bad_data_raise_instead_of_being_coerced() -> None:
    with pytest.raises(FitError, match="coincide"):
        excited_population(np.zeros(3), {"g": 1j, "e": 1j})
    with pytest.raises(FitError, match="NaN"):
        excited_population(np.array([np.nan, 0]), {"g": 0j, "e": 1j})
    with pytest.raises(FitError, match="NaN"):
        magnitude(np.array([np.inf, 0]))


def test_the_half_pi_amplitude_follows_the_fitted_phase() -> None:
    amplitudes = np.linspace(0, 1, 41)
    pi = 0.46
    fit = fit_cosine_rabi(amplitudes, 0.5 - 0.5 * np.cos(np.pi * amplitudes / pi))
    assert fit.params["pi_scale"] == pytest.approx(pi, rel=1e-3)
    assert half_pi_amplitude(fit) == pytest.approx(pi / 2, rel=1e-3)


@pytest.fixture
def tiny_batches(monkeypatch: pytest.MonkeyPatch):
    from qdash_laboneq.analysis import fitting

    def use(elements: int) -> None:
        monkeypatch.setattr(fitting, "_BATCH_ELEMENTS", elements)

    return use


def _peak_mib(function) -> float:
    tracemalloc.start()
    try:
        function()
        return tracemalloc.get_traced_memory()[1] / 2**20
    finally:
        tracemalloc.stop()


def _lorentzian_data(points: int) -> tuple[np.ndarray, np.ndarray]:
    f = np.linspace(7.09e9, 7.11e9, points)
    rng = np.random.default_rng(1)
    return f, 1 - 0.5 / (1 + ((f - 7.1013e9) / 1.2e6) ** 2) + rng.normal(0, 0.005, points)


def _fringe_data(points: int) -> tuple[np.ndarray, np.ndarray]:
    t = np.linspace(0, 20e-6, points)
    rng = np.random.default_rng(2)
    signal = 0.5 + 0.4 * np.exp(-t / 12e-6) * np.cos(2 * np.pi * 0.9e6 * t + 0.3)
    return t, signal + rng.normal(0, 0.005, points)


@pytest.mark.parametrize(
    ("fit", "data"),
    [
        (fit_lorentzian, _lorentzian_data(61)),
        (fit_damped_cosine, _fringe_data(61)),
        (fit_cosine_rabi, (np.linspace(0, 1, 41), np.cos(2 * np.pi * 1.2 * np.linspace(0, 1, 41)))),
    ],
)
def test_batching_does_not_change_the_fit(tiny_batches, fit, data) -> None:
    whole = fit(*data)
    tiny_batches(1_000)
    batched = fit(*data)
    assert dict(batched.params) == dict(whole.params)
    assert batched.r2 == whole.r2


@pytest.mark.parametrize(
    ("fit", "data"),
    [(fit_lorentzian, _lorentzian_data(401)), (fit_damped_cosine, _fringe_data(301))],
)
def test_large_sweeps_fit_in_bounded_memory(fit, data) -> None:
    # Without batching, the first grid of these sweeps holds about 400 MB (Lorentzian) and
    # 280 MB per array (fringe).
    result: list[FitResult] = []
    peak = _peak_mib(lambda: result.append(fit(*data)))
    assert peak < 120
    assert result[0].r2 > 0.9
