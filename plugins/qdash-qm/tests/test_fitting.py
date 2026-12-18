"""The NumPy-only fits recover known parameters and refuse data they cannot fit."""

from __future__ import annotations

import numpy as np
import pytest

from qdash_qm.analysis.fitting import FitError, fit_exponential_decay, fit_lorentzian, project_iq

RNG = np.random.default_rng(3)


def test_project_iq_recovers_a_rotated_signal_up_to_sign_and_offset():
    signal = np.linspace(0.0, 1.0, 20)
    projected = project_iq(signal * np.exp(1j * 1.1) + (0.4 - 0.2j))
    assert abs(np.corrcoef(projected, signal)[0, 1]) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("iq", "message"),
    [([1 + 1j], "at least two"), ([1 + 1j, np.nan], "NaN or infinite")],
)
def test_project_iq_rejects_bad_points(iq, message):
    with pytest.raises(FitError, match=message):
        project_iq(np.asarray(iq))


@pytest.mark.parametrize("tau", [5_000.0, 40_000.0, 120_000.0])
def test_exponential_decay_recovers_tau(tau):
    t = np.arange(16, 200_000, 4_000, dtype=float)
    y = -0.7 * np.exp(-t / tau) + 0.2 + RNG.normal(0, 0.005, t.size)
    fit = fit_exponential_decay(t, y)
    assert fit.params["tau"] == pytest.approx(tau, rel=0.05)
    assert fit.params["amplitude"] == pytest.approx(-0.7, rel=0.05)
    assert fit.r2 > 0.99
    assert not fit.at_bound
    error = fit.errors["tau"]
    assert error is not None
    assert 0 < error < 0.1 * tau
    assert fit.model is not None
    np.testing.assert_allclose(fit.curve, fit.model(t))


def test_pure_noise_fits_badly():
    t = np.arange(16, 200_000, 4_000, dtype=float)
    fit = fit_exponential_decay(t, RNG.normal(0, 1, t.size))
    assert fit.r2 < 0.5


def test_a_decay_far_longer_than_the_sweep_ends_at_the_bound():
    t = np.arange(16, 20_000, 1_000, dtype=float)
    fit = fit_exponential_decay(t, 1 - t * 1e-9)
    assert fit.at_bound


@pytest.mark.parametrize(
    ("x", "y", "message"),
    [
        ([1, 2, 3], [1, 2, 3], "at least 4"),
        ([1, 2, 3, 4], [1, 1, 1, 1], "no variation"),
        ([1, 2, 3, 4], [1, np.inf, 1, 2], "NaN or infinite"),
        ([1, 1, 2, 3], [1, 2, 3, 4], "distinct"),
        ([1, 2, 3], [1, 2], "x has 3 points"),
    ],
)
def test_exponential_decay_rejects_unfittable_data(x, y, message):
    with pytest.raises(FitError, match=message):
        fit_exponential_decay(np.asarray(x, dtype=float), np.asarray(y, dtype=float))


@pytest.mark.parametrize("amplitude", [-0.6, 0.4])
def test_lorentzian_recovers_a_dip_or_a_peak(amplitude):
    f = 7.1e9 + np.arange(-5e6, 5e6, 1e5)
    center, width = 7.1e9 + 1.3e6, 4e5
    y = 1.0 + amplitude / (1 + ((f - center) / width) ** 2) + RNG.normal(0, 0.005, f.size)
    fit = fit_lorentzian(f, y)
    assert fit.params["center"] == pytest.approx(center, abs=2e4)
    assert fit.params["half_width"] == pytest.approx(width, rel=0.1)
    assert np.sign(fit.params["amplitude"]) == np.sign(amplitude)
    assert fit.r2 > 0.98
    assert not fit.at_bound
    assert fit.errors["center"] is not None


def test_a_resonance_outside_the_sweep_ends_at_the_bound():
    f = np.arange(0.0, 50.0, 1.0)
    y = 1 - 0.5 / (1 + ((f - 80.0) / 3.0) ** 2)
    assert fit_lorentzian(f, y).at_bound
