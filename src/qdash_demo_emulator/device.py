"""A deterministic model of a virtual chip that produces synthetic demo data.

Each qubit's true parameters follow from its index alone, and each simulated measurement adds
seeded Gaussian noise, so the same request always yields the same synthetic data. Nothing here
models real hardware closely; the numbers are only plausible enough for a demo.
"""

from __future__ import annotations

import math
import random
import zlib
from dataclasses import dataclass
from typing import Final

SYNTHETIC_LABEL: Final = "synthetic demo data from demo_emulator, no hardware"
"""The label every output, figure, and raw result of this plugin carries."""

DEVICE_NAME: Final = "demo_emulator virtual chip"


@dataclass(frozen=True)
class QubitTruth:
    """The true parameters of one virtual qubit, which the synthetic data is drawn around."""

    qubit_frequency_ghz: float
    rabi_frequency_mhz: float
    pi_amplitude: float
    t1_us: float
    t2_echo_us: float


def qubit_index(qid: str) -> int:
    """The index of qubit ``qid``: its number, or a stable hash for a non-numeric id."""
    digits = "".join(character for character in qid if character.isdigit())
    if digits:
        return int(digits)
    return zlib.crc32(qid.encode("utf-8")) % 1024


def qubit_truth(qid: str) -> QubitTruth:
    """The true parameters of qubit ``qid``."""
    index = qubit_index(qid)
    t1_us = 32.0 + 4.0 * ((index * 5) % 7)
    return QubitTruth(
        qubit_frequency_ghz=round(7.9 - 0.045 * (index % 4) + 0.012 * ((index // 4) % 4), 6),
        rabi_frequency_mhz=12.0 + 0.5 * (index % 5),
        pi_amplitude=round(0.38 + 0.012 * ((index * 3) % 5), 6),
        t1_us=t1_us,
        t2_echo_us=round(1.3 * t1_us - 2.0 * (index % 3), 6),
    )


class SyntheticDevice:
    """The simulated controller of the ``demo_emulator`` backend.

    Every method returns synthetic samples; ``seed`` makes runs repeatable, and the noise
    level is the relative standard deviation added to each sample.
    """

    def __init__(self, noise: float = 0.01) -> None:
        self.noise = noise

    @staticmethod
    def _rng(qid: str, experiment: str, seed: int) -> random.Random:
        return random.Random(f"{experiment}:{qid}:{seed}")  # noqa: S311 - synthetic data

    def spectroscopy(self, qid: str, frequencies_ghz: list[float], seed: int = 0) -> list[float]:
        """Synthetic qubit spectroscopy: a Lorentzian line at the qubit frequency."""
        truth = qubit_truth(qid)
        rng = self._rng(qid, "spectroscopy", seed)
        half_width = 0.004
        return [
            1.0 / (1.0 + ((f - truth.qubit_frequency_ghz) / half_width) ** 2)
            + rng.gauss(0.0, self.noise)
            for f in frequencies_ghz
        ]

    def rabi(self, qid: str, amplitudes: list[float], seed: int = 0) -> list[float]:
        """Synthetic Rabi oscillation: excited population against drive amplitude."""
        truth = qubit_truth(qid)
        rng = self._rng(qid, "rabi", seed)
        return [
            0.5
            - 0.5 * math.cos(math.pi * amplitude / truth.pi_amplitude)
            + rng.gauss(0.0, self.noise)
            for amplitude in amplitudes
        ]

    def relaxation(self, qid: str, delays_us: list[float], seed: int = 0) -> list[float]:
        """Synthetic T1 decay: excited population against delay."""
        truth = qubit_truth(qid)
        rng = self._rng(qid, "t1", seed)
        return [
            math.exp(-delay / truth.t1_us) * (1.0 + rng.gauss(0.0, self.noise))
            for delay in delays_us
        ]

    def echo(self, qid: str, delays_us: list[float], seed: int = 0) -> list[float]:
        """Synthetic Hahn-echo decay: coherence against total delay."""
        truth = qubit_truth(qid)
        rng = self._rng(qid, "t2_echo", seed)
        return [
            math.exp(-delay / truth.t2_echo_us) * (1.0 + rng.gauss(0.0, self.noise))
            for delay in delays_us
        ]


def linspace(start: float, stop: float, num: int) -> list[float]:
    """``num`` evenly spaced points from ``start`` to ``stop``, both included."""
    if num < 2:
        return [start]
    step = (stop - start) / (num - 1)
    return [start + step * index for index in range(num)]


def peak_position(xs: list[float], ys: list[float]) -> float:
    """The position of the largest sample, refined by a parabola through its neighbors."""
    best = max(range(len(ys)), key=ys.__getitem__)
    if 0 < best < len(ys) - 1:
        left, middle, right = ys[best - 1], ys[best], ys[best + 1]
        curvature = left - 2.0 * middle + right
        if curvature != 0.0:
            offset = 0.5 * (left - right) / curvature
            return xs[best] + offset * (xs[best + 1] - xs[best])
    return xs[best]


def decay_time(xs: list[float], ys: list[float]) -> float:
    """The time constant of ``y = exp(-x / tau)``, by a least-squares fit of ``log(y)``.

    Raises:
        ValueError: Fewer than two samples are positive enough to fit.
    """
    points = [(x, math.log(y)) for x, y in zip(xs, ys, strict=True) if y > 0.05]
    if len(points) < 2:
        msg = "too few samples above the noise floor to fit a decay"
        raise ValueError(msg)
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in points)
    variance = sum((x - mean_x) ** 2 for x, _ in points)
    slope = covariance / variance
    if slope >= 0.0:
        msg = "the synthetic samples do not decay"
        raise ValueError(msg)
    return -1.0 / slope


def first_maximum(xs: list[float], ys: list[float]) -> float:
    """The position of the first oscillation maximum, the pi amplitude of a Rabi sweep."""
    for index in range(1, len(ys) - 1):
        if ys[index] >= ys[index - 1] and ys[index] >= ys[index + 1] and ys[index] > 0.8:
            return peak_position(xs[index - 1 : index + 2], ys[index - 1 : index + 2])
    return peak_position(xs, ys)
