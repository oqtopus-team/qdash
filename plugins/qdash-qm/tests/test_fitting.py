"""The NumPy-only fits recover known parameters and refuse data they cannot fit."""

from __future__ import annotations

import numpy as np
import pytest

from qdash_qm.analysis.fitting import (
    FitError,
    classify_iq_blobs,
    fit_cosine_rabi,
    fit_damped_cosine,
    fit_exponential_decay,
    fit_lorentzian,
    project_iq,
)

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


@pytest.mark.parametrize(("pi_scale", "sign"), [(0.83, 1.0), (0.5, -1.0), (1.4, 1.0)])
def test_cosine_rabi_recovers_the_pi_scale_whatever_the_signal_sign(pi_scale, sign):
    x = np.linspace(0.0, 1.99, 41)
    y = sign * (0.5 - 0.4 * np.cos(np.pi * x / pi_scale)) + RNG.normal(0, 0.01, x.size)
    fit = fit_cosine_rabi(x, y)
    assert fit.params["pi_scale"] == pytest.approx(pi_scale, rel=0.01)
    assert fit.params["amplitude"] == pytest.approx(0.4, rel=0.05)
    assert fit.r2 > 0.99
    assert not fit.at_bound
    error = fit.errors["pi_scale"]
    assert error is not None
    assert 0 < error < 0.01
    assert fit.model is not None
    np.testing.assert_allclose(fit.curve, fit.model(x), atol=1e-12)


def test_a_rabi_slower_than_the_sweep_ends_at_the_bound():
    x = np.linspace(0.0, 0.2, 21)
    fit = fit_cosine_rabi(x, 0.5 - 0.4 * np.cos(np.pi * x / 5.0))
    assert fit.at_bound


@pytest.mark.parametrize("frequency_hz", [190e3, 310e3, 60e3])
def test_damped_cosine_recovers_the_fringe_and_its_decay(frequency_hz):
    t = np.arange(16, 40_016, 500, dtype=float)
    f = frequency_hz * 1e-9
    y = 0.5 + 0.4 * np.exp(-t / 15_000) * np.cos(2 * np.pi * f * t + 0.4)
    fit = fit_damped_cosine(t, y + RNG.normal(0, 0.01, t.size))
    assert fit.params["frequency"] == pytest.approx(f, rel=0.01)
    assert fit.params["tau"] == pytest.approx(15_000, rel=0.1)
    assert fit.r2 > 0.98
    assert not fit.at_bound
    assert fit.errors["frequency"] is not None
    assert fit.errors["tau"] is not None


def test_damped_cosine_rejects_unfittable_data():
    with pytest.raises(FitError, match="at least 6"):
        fit_damped_cosine(np.arange(5.0), np.arange(5.0))
    with pytest.raises(FitError, match="no variation"):
        fit_damped_cosine(np.arange(8.0), np.ones(8))


def blobs(separation: complex, sigma: float, n: int = 2_000):
    noise = RNG.normal(0, sigma, (2, n)) + 1j * RNG.normal(0, sigma, (2, n))
    return 0.3 + 0.1j + noise[0], 0.3 + 0.1j + separation + noise[1]


def test_classify_iq_blobs_matches_the_gaussian_overlap():
    # Means 1.0 apart with σ = 0.25 per quadrature: each state errs with Φ(-2) ≈ 2.3 %.
    iq_0, iq_1 = blobs(separation=0.6 + 0.8j, sigma=0.25)
    result = classify_iq_blobs(iq_0, iq_1)
    assert abs(result.axis) == pytest.approx(1.0)
    assert result.axis == pytest.approx((0.6 + 0.8j), abs=0.05)
    assert result.fidelity_0 == pytest.approx(0.977, abs=0.015)
    assert result.fidelity_1 == pytest.approx(0.977, abs=0.015)
    assert result.average_fidelity == pytest.approx(0.977, abs=0.01)
    assert result.snr == pytest.approx(4.0, rel=0.1)
    np.testing.assert_allclose(result.confusion.sum(axis=1), [1.0, 1.0])
    assert result.projected_0.size == result.projected_1.size == 2_000


def test_classify_iq_blobs_of_one_distribution_is_near_chance():
    iq_0, iq_1 = blobs(separation=0.0, sigma=0.25)
    result = classify_iq_blobs(iq_0, iq_1)
    assert result.average_fidelity < 0.6


@pytest.mark.parametrize(
    ("iq_0", "iq_1", "message"),
    [
        ([1 + 1j], [0j, 1j], "at least two shots"),
        ([1 + 1j, np.nan], [0j, 1j], "NaN or infinite"),
        ([1 + 1j, 1 + 1j], [1 + 1j, 1 + 1j], "coincide"),
    ],
)
def test_classify_iq_blobs_rejects_unusable_shots(iq_0, iq_1, message):
    with pytest.raises(FitError, match=message):
        classify_iq_blobs(np.asarray(iq_0), np.asarray(iq_1))
