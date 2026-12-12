"""Physics of the built-in emulator, without Qibolab."""

from __future__ import annotations

import math

import numpy as np
import pytest

from qdash_qibocal_emulator.backend import emulator_model as model

# Area of the emulator's reference pulse, a 40 ns Gaussian with rel_sigma 0.2.
AREA_NS = 19.7


@pytest.fixture
def truth():
    return model.ground_truth(3, AREA_NS)


def test_ground_truth_is_deterministic_and_in_range():
    truths = [model.ground_truth(q, AREA_NS) for q in range(16)]
    assert truths == [model.ground_truth(q, AREA_NS) for q in range(16)]
    assert len({t.resonator_frequency for t in truths}) == 16
    for t in truths:
        assert 6.99e9 < t.resonator_frequency < 7.4e9
        assert 4.98e9 < t.qubit_frequency < 5.62e9
        assert 1.8e6 <= t.resonator_linewidth <= 2.2e6
        assert 0.22 <= t.pi_amplitude <= 0.28
        assert 35_000 <= t.t1_ns <= 55_000
        assert 3e6 <= abs(t.initial_probe_frequency - t.resonator_frequency) <= 6e6
        assert 4e6 <= abs(t.initial_drive_frequency - t.qubit_frequency) <= 8e6


def test_a_resonant_pi_pulse_inverts_the_qubit(truth):
    state = model.drive(
        model.GROUND,
        truth,
        area_ns=truth.pi_amplitude * AREA_NS,
        duration_ns=40,
        drive_frequency=truth.qubit_frequency,
    )
    assert model.excited_population(state) == pytest.approx(1.0, abs=0.01)


def test_detuning_follows_the_rabi_formula(truth):
    detuning_hz = 5e6
    area = 0.5 * truth.pi_amplitude * AREA_NS
    state = model.drive(
        model.GROUND,
        truth,
        area_ns=area,
        duration_ns=40,
        drive_frequency=truth.qubit_frequency + detuning_hz,
    )
    rabi = 2 * math.pi * truth.rabi_frequency_per_amp * area * 1e-9 / 40
    delta = 2 * math.pi * detuning_hz * 1e-9
    generalized = math.hypot(rabi, delta)
    expected = (rabi / generalized) ** 2 * math.sin(generalized * 40 / 2) ** 2
    assert model.excited_population(state) == pytest.approx(expected, abs=0.01)


def test_a_long_rectangular_pulse_saturates_to_a_lorentzian(truth):
    def population(detuning_hz):
        state = model.drive(
            model.GROUND,
            truth,
            area_ns=0.1 * 2000,
            duration_ns=2000,
            drive_frequency=truth.qubit_frequency + detuning_hz,
            rectangular=True,
        )
        return model.excited_population(state)

    peak = population(0)
    assert peak == pytest.approx(0.5, abs=0.01)
    assert population(-3e6) == pytest.approx(population(3e6))
    assert population(30e6) < 0.2 * peak


def test_relaxation_decays_with_t1(truth):
    excited = np.array([0.0, 0.0, -1.0])
    state = model.relax(excited, truth, truth.t1_ns)
    assert model.excited_population(state) == pytest.approx(math.exp(-1))


def test_readout_contrast_is_largest_at_the_resonator(truth):
    def contrast(probe):
        ground, excited = model.readout_points(truth, probe, 0.1)
        return abs(excited - ground)

    assert contrast(truth.resonator_frequency) > 5 * contrast(truth.resonator_frequency + 30e6)
    ground, _ = model.readout_points(truth, truth.resonator_frequency, 0.1)
    assert abs(ground) == pytest.approx(0.1 * (1 - model.READOUT_DEPTH))


def test_noise_is_seeded_and_shrinks_with_shots(truth):
    def sample(nshots, seed):
        return model.averaged_iq(
            truth, 0.3, truth.resonator_frequency, 0.1, nshots, np.random.default_rng(seed)
        )

    assert np.array_equal(sample(1024, 1), sample(1024, 1))
    exact = sample(10**12, 1)
    assert np.linalg.norm(sample(1024, 2) - exact) < 0.005
    shots = model.single_shot_iq(
        truth, 1.0, truth.resonator_frequency, 0.1, 500, np.random.default_rng(3)
    )
    assert shots.shape == (500, 2)
