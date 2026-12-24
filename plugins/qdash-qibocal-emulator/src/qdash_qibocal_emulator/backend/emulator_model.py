"""Ground truth and physics of the built-in Qibolab emulator, in pure NumPy.

Each qubit is a transmon dispersively coupled to a notch-type readout resonator. The model
tracks the qubit as a Bloch vector ``(x, y, z)``, with ``z = 1`` the ground state:

- A short drive pulse rotates the vector about ``(Ω cos φ, Ω sin φ, Δ)``, where ``Ω`` is the
  pulse's mean Rabi rate and ``Δ`` the drive detuning, so a resonant pulse gives
  ``P(e) = Ω²/(Ω²+Δ²) sin²(√(Ω²+Δ²) τ/2)``. Drive-induced dephasing shrinks the vector mildly.
- A long rectangular pulse saturates the transition: ``P(e) = Ω²/(2(Ω²+Δ²+Γ₂²))``, a
  Lorentzian in the drive frequency.
- A wait relaxes the excited population by ``exp(-t/T1)``.
- Readout returns ``(1-P) S_g + P S_e`` in the IQ plane, where ``S_g`` and ``S_e`` are the
  resonator's transmission at the probe frequency with the qubit in ``|0⟩`` and ``|1⟩``.

Frequencies are in Hz and times in ns, as in Qibolab. This module imports neither Qibolab
nor Qibocal, so it can be tested in the QDash environment; ``qdash_qibocal_emulator.backend.emulator`` drives
it from Qibolab pulse sequences.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

import numpy as np

SEED: Final = 20_231
GROUND: Final = np.array([0.0, 0.0, 1.0])
# Long rectangular pulses (qubit spectroscopy) reach the driven steady state.
SATURATION_DURATION_NS: Final = 1000.0
# Fraction of the Bloch vector kept per π of rotation; mild drive-induced dephasing.
DRIVE_DEPHASING_PER_PI: Final = 0.985
READOUT_DEPTH: Final = 0.9
# Per-shot IQ noise relative to the probe amplitude.
SHOT_NOISE: Final = 0.25


@dataclass(frozen=True)
class QubitTruth:
    """The emulator's hidden parameters of one qubit.

    ``pi_amplitude`` is the amplitude of a π pulse with the reference envelope, whose area per
    unit amplitude is ``reference_area_ns``; it fixes the Rabi rate per unit amplitude.
    """

    qubit: int
    resonator_frequency: float
    resonator_linewidth: float
    dispersive_shift: float
    qubit_frequency: float
    pi_amplitude: float
    reference_area_ns: float
    t1_ns: float
    t2_ns: float
    readout_phase: float
    initial_probe_frequency: float
    initial_drive_frequency: float

    @property
    def rabi_frequency_per_amp(self) -> float:
        """Rabi rate in Hz of a rectangular pulse of unit amplitude."""
        return 0.5 / (self.pi_amplitude * self.reference_area_ns * 1e-9)


def _signed(rng: np.random.Generator, low: float, high: float) -> float:
    return float(rng.uniform(low, high) * rng.choice((-1.0, 1.0)))


def ground_truth(qubit: int, reference_area_ns: float, seed: int = SEED) -> QubitTruth:
    """Return the deterministic hidden parameters of ``qubit``.

    The platform starts a few MHz away from each true frequency, inside the default sweep
    widths of ``CheckResonatorSpectroscopy`` (20 MHz) and ``CheckQubitSpectroscopy`` (40 MHz).
    """
    rng = np.random.default_rng((seed, qubit))
    resonator = 7.0e9 + 25e6 * qubit + rng.uniform(-3e6, 3e6)
    qubit_frequency = 5.0e9 + 40e6 * qubit + rng.uniform(-10e6, 10e6)
    return QubitTruth(
        qubit=qubit,
        resonator_frequency=float(resonator),
        resonator_linewidth=float(rng.uniform(1.8e6, 2.2e6)),
        dispersive_shift=float(-rng.uniform(3.5e6, 4.5e6)),
        qubit_frequency=float(qubit_frequency),
        pi_amplitude=float(rng.uniform(0.22, 0.28)),
        reference_area_ns=reference_area_ns,
        t1_ns=float(rng.uniform(35_000, 55_000)),
        t2_ns=float(rng.uniform(20_000, 40_000)),
        readout_phase=float(rng.uniform(-math.pi, math.pi)),
        initial_probe_frequency=float(resonator + _signed(rng, 3e6, 6e6)),
        initial_drive_frequency=float(qubit_frequency + _signed(rng, 4e6, 8e6)),
    )


def drive(
    state: np.ndarray,
    truth: QubitTruth,
    *,
    area_ns: float,
    duration_ns: float,
    drive_frequency: float,
    phase: float = 0.0,
    rectangular: bool = False,
) -> np.ndarray:
    """Return the Bloch vector after a drive pulse.

    ``area_ns`` is the pulse's envelope integral including its amplitude, in ns.
    """
    if duration_ns <= 0:
        return state
    detuning = 2 * math.pi * (drive_frequency - truth.qubit_frequency) * 1e-9
    theta = 2 * math.pi * truth.rabi_frequency_per_amp * area_ns * 1e-9
    rabi = theta / duration_ns
    if rectangular and duration_ns >= SATURATION_DURATION_NS:
        gamma2 = 1 / truth.t2_ns
        excited = 0.5 * rabi**2 / (rabi**2 + detuning**2 + gamma2**2)
        return np.array([0.0, 0.0, 1 - 2 * excited])
    generalized = math.hypot(rabi, detuning)
    if generalized == 0:
        return state
    axis = np.array([rabi * math.cos(phase), rabi * math.sin(phase), detuning]) / generalized
    angle = generalized * duration_ns
    rotated = (
        state * math.cos(angle)
        + np.cross(axis, state) * math.sin(angle)
        + axis * np.dot(axis, state) * (1 - math.cos(angle))
    )
    return rotated * DRIVE_DEPHASING_PER_PI ** (abs(theta) / math.pi)


def relax(state: np.ndarray, truth: QubitTruth, wait_ns: float) -> np.ndarray:
    """Return the Bloch vector after waiting ``wait_ns``."""
    if wait_ns <= 0:
        return state
    decay = math.exp(-wait_ns / truth.t1_ns)
    dephase = math.exp(-wait_ns / truth.t2_ns)
    return np.array([state[0] * dephase, state[1] * dephase, 1 - (1 - state[2]) * decay])


def excited_population(state: np.ndarray) -> float:
    """Return the ``|1⟩`` population of a Bloch vector, clipped to ``[0, 1]``."""
    return float(np.clip((1 - state[2]) / 2, 0.0, 1.0))


def _transmission(probe_frequency: float, center: float, linewidth: float) -> complex:
    half = linewidth / 2
    return 1 - READOUT_DEPTH * half / (1j * (probe_frequency - center) + half)


def readout_points(
    truth: QubitTruth, probe_frequency: float, probe_amplitude: float
) -> tuple[complex, complex]:
    """Return the noiseless IQ points of ``|0⟩`` and ``|1⟩`` at the probe frequency."""
    rotation = probe_amplitude * complex(
        math.cos(truth.readout_phase), math.sin(truth.readout_phase)
    )
    ground = _transmission(probe_frequency, truth.resonator_frequency, truth.resonator_linewidth)
    excited = _transmission(
        probe_frequency,
        truth.resonator_frequency + truth.dispersive_shift,
        truth.resonator_linewidth,
    )
    return ground * rotation, excited * rotation


def averaged_iq(
    truth: QubitTruth,
    excited: float,
    probe_frequency: float,
    probe_amplitude: float,
    nshots: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """Return the shot-averaged ``[I, Q]`` of a readout with ``excited`` population."""
    ground_iq, excited_iq = readout_points(truth, probe_frequency, probe_amplitude)
    mean = (1 - excited) * ground_iq + excited * excited_iq
    sigma = SHOT_NOISE * abs(probe_amplitude) / math.sqrt(max(nshots, 1))
    noise = rng.normal(0.0, sigma, size=2)
    return np.array([mean.real, mean.imag]) + noise


def single_shot_iq(
    truth: QubitTruth,
    excited: float,
    probe_frequency: float,
    probe_amplitude: float,
    nshots: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """Return ``nshots`` single-shot ``[I, Q]`` rows of a readout."""
    ground_iq, excited_iq = readout_points(truth, probe_frequency, probe_amplitude)
    outcomes = rng.random(nshots) < excited
    points = np.where(outcomes, excited_iq, ground_iq)
    noise = rng.normal(0.0, SHOT_NOISE * abs(probe_amplitude), size=(nshots, 2))
    return np.column_stack([points.real, points.imag]) + noise
