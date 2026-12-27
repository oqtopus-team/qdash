"""The NumPy-only fits recover known parameters, refuse bad data, and search in bounded memory.

``test_plugin_sdk_isolation.py`` proves that importing ``qdash.plugin_sdk`` loads neither NumPy
nor this submodule.
"""

from __future__ import annotations

import tracemalloc
from typing import Any

import pytest

np = pytest.importorskip("numpy")
# The submodule needs NumPy, which the SDK does not install, so it is imported only here.
fitting = pytest.importorskip("qdash.plugin_sdk.fitting")
FitError = fitting.FitError
fit_cosine_rabi = fitting.fit_cosine_rabi
fit_damped_cosine = fitting.fit_damped_cosine
fit_exponential_decay = fitting.fit_exponential_decay
fit_lorentzian = fitting.fit_lorentzian
oscillation_frequency_range = fitting.oscillation_frequency_range
project_iq = fitting.project_iq

Sweep = tuple[Any, Any]


def _rng(seed: int) -> Any:
    return np.random.default_rng(seed)


def ramsey(points: int) -> Sweep:
    t = np.linspace(16, 20_016, points)
    y = 0.5 * np.exp(-t / 9_000) * np.cos(2 * np.pi * 5e-4 * t + 0.3)
    return t, y + 0.01 * _rng(11).standard_normal(points)


def lorentzian(points: int) -> Sweep:
    f = np.linspace(-5e6, 5e6, points)
    y = 1e-3 - 0.7e-3 / (1 + ((f - 3e5) / 2.5e5) ** 2)
    return f, y + 5e-6 * _rng(12).standard_normal(points)


def rabi(points: int) -> Sweep:
    x = np.linspace(0, 0.3, points)
    y = 0.5 * (1 - np.cos(np.pi * x / 0.152))
    return x, y + 0.01 * _rng(13).standard_normal(points)


FITS = [
    pytest.param(fit_damped_cosine, ramsey, id="ramsey"),
    pytest.param(fit_lorentzian, lorentzian, id="lorentzian"),
    pytest.param(fit_cosine_rabi, rabi, id="rabi"),
]


def test_project_iq_recovers_a_rotated_signal_up_to_sign_and_offset() -> None:
    signal = np.linspace(0.0, 1.0, 20)
    projected = project_iq(signal * np.exp(1j * 1.1) + (0.4 - 0.2j))
    assert abs(np.corrcoef(projected, signal)[0, 1]) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("iq", "message"),
    [([1 + 1j], "at least two"), ([1 + 1j, np.nan], "NaN or infinite")],
)
def test_project_iq_rejects_bad_points(iq: list[complex], message: str) -> None:
    with pytest.raises(FitError, match=message):
        project_iq(np.asarray(iq))


def test_exponential_decay_recovers_tau_with_errors() -> None:
    t = np.arange(16, 200_000, 4_000, dtype=float)
    y = -0.7 * np.exp(-t / 40_000) + 0.2 + _rng(1).normal(0, 0.005, t.size)
    fit = fit_exponential_decay(t, y)
    assert fit.params["tau"] == pytest.approx(40_000, rel=0.05)
    assert fit.params["amplitude"] == pytest.approx(-0.7, rel=0.05)
    assert fit.r2 > 0.99
    assert not fit.at_bound
    assert all(error is not None and error > 0 for error in fit.errors.values())
    assert fit.model is not None
    np.testing.assert_allclose(fit.model(t), fit.curve)


def test_lorentzian_recovers_a_dip() -> None:
    f, y = lorentzian(201)
    fit = fit_lorentzian(f, y)
    assert fit.params["center"] == pytest.approx(3e5, abs=1e4)
    assert fit.params["half_width"] == pytest.approx(2.5e5, rel=0.05)
    assert fit.params["amplitude"] < 0
    assert fit.r2 > 0.99
    assert not fit.at_bound


def test_cosine_rabi_finds_the_pi_scale() -> None:
    amplitudes = np.linspace(0, 1, 41)
    fit = fit_cosine_rabi(amplitudes, 0.5 - 0.5 * np.cos(np.pi * amplitudes / 0.46))
    assert fit.params["pi_scale"] == pytest.approx(0.46, rel=1e-3)
    assert fit.params["amplitude"] == pytest.approx(0.5, rel=1e-3)
    assert fit.r2 > 0.999


def test_damped_cosine_recovers_frequency_and_tau() -> None:
    t, y = ramsey(201)
    fit = fit_damped_cosine(t, y)
    assert fit.params["frequency"] == pytest.approx(5e-4, rel=0.01)
    assert fit.params["tau"] == pytest.approx(9_000, rel=0.15)
    assert fit.r2 > 0.95


def test_oscillation_frequency_range_spans_a_quarter_period_to_nyquist() -> None:
    low, high = oscillation_frequency_range(np.linspace(0, 10, 11))
    assert low == pytest.approx(0.025)
    assert high == pytest.approx(0.5)


ALL_FITS = [fit_exponential_decay, fit_lorentzian, fit_cosine_rabi, fit_damped_cosine]


@pytest.mark.parametrize("fit", ALL_FITS)
@pytest.mark.parametrize("bad", [np.nan, np.inf])
def test_fits_refuse_non_finite_data(fit, bad: float) -> None:
    x = np.linspace(1, 10, 12)
    y = np.cos(x)
    y[3] = bad
    with pytest.raises(FitError, match="NaN or infinite"):
        fit(x, y)


@pytest.mark.parametrize("fit", ALL_FITS)
def test_fits_refuse_flat_data(fit) -> None:
    with pytest.raises(FitError, match="no variation"):
        fit(np.linspace(1, 10, 12), np.full(12, 0.3))


@pytest.mark.parametrize("fit", ALL_FITS)
def test_fits_refuse_too_few_or_mismatched_points(fit) -> None:
    with pytest.raises(FitError, match="at least"):
        fit(np.arange(3.0), np.arange(3.0))
    with pytest.raises(FitError, match="points, y has"):
        fit(np.arange(10.0), np.arange(9.0))


@pytest.mark.parametrize("fit", [fit_lorentzian, fit_cosine_rabi, fit_damped_cosine])
def test_fits_refuse_repeated_sweep_points(fit) -> None:
    x = np.array([1.0, 2.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    with pytest.raises(FitError, match="distinct"):
        fit(x, np.cos(x))


@pytest.mark.parametrize(("fit", "data"), FITS)
def test_batched_scoring_finds_the_same_fit_as_one_batch(monkeypatch, fit, data) -> None:
    x, y = data(120)
    monkeypatch.setattr(fitting, "_BATCH_ELEMENTS", 1_000)
    batched = fit(x, y)
    monkeypatch.setattr(fitting, "_BATCH_ELEMENTS", 10**12)
    whole = fit(x, y)
    assert dict(batched.params) == dict(whole.params)
    assert batched.r2 == whole.r2
    assert batched.at_bound == whole.at_bound


@pytest.mark.parametrize(("fit", "data"), FITS)
def test_no_basis_exceeds_the_batch_budget(monkeypatch, fit, data) -> None:
    budget = 50_000
    monkeypatch.setattr(fitting, "_BATCH_ELEMENTS", budget)
    sizes: list[int] = []
    for name in ("_project", "_solve_linear"):
        original = getattr(fitting, name)

        def spy(basis, y, original=original):
            sizes.append(basis.size)
            return original(basis, y)

        monkeypatch.setattr(fitting, name, spy)
    x, y = data(200)
    fit(x, y)
    assert sizes
    assert max(sizes) <= budget


@pytest.mark.parametrize(("fit", "data"), FITS)
def test_a_thousand_sample_sweep_fits_in_bounded_memory(fit, data) -> None:
    x, y = data(1_000)
    tracemalloc.start()
    try:
        result = fit(x, y)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    # Scoring the whole grid at once needs gigabytes (Ramsey: 8000 x 48 x 1000 values per
    # temporary); in batches the peak stays at a few temporaries of the budget.
    assert peak < 128 * 2**20
    assert result.r2 > 0.9
