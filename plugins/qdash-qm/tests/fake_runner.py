"""An offline stand-in for the QM runtime: it synthesizes the data a cluster would return.

It honors the same ``ExperimentRunner`` protocol as ``qdash_qm.backend.runtime``, so the
backend, the session coordination, and every task run unchanged without qm-qua or QuAM.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import numpy as np

from qdash_qm.experiments import (
    Experiment,
    ExperimentResult,
    ResonatorSpectroscopyExperiment,
    T1Experiment,
)

if TYPE_CHECKING:
    from qdash_qm.config import QMBackendOptions, QuamState

TRUE_T1_NS = 40_000.0
RESONATOR_RF_HZ = 7.1e9
RESONANCE_OFFSET_HZ = 800_000.0
RESONANCE_HALF_WIDTH_HZ = 600_000.0

Behavior = Literal["good", "noise", "nan", "flat", "error"]


@dataclass
class FakeCluster:
    """What every fake runner of a test shares: behavior, delays, and observations."""

    behavior: Behavior = "good"
    run_seconds: float = 0.0
    seed: int = 7
    active: int = 0
    max_active: int = 0
    runs: list[Experiment] = field(default_factory=list)
    opened: int = 0
    closed: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def enter(self) -> None:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)

    def leave(self) -> None:
        with self.lock:
            self.active -= 1


def _rotate(signal: np.ndarray) -> np.ndarray:
    """Place a real signal on a rotated, offset IQ axis, as demodulated readout looks."""
    return signal * np.exp(1j * 0.7) + (0.3 + 0.2j)


class FakeQMRunner:
    """Returns synthetic averaged IQ for each experiment."""

    def __init__(self, cluster: FakeCluster, options: QMBackendOptions, state: QuamState) -> None:
        self.cluster = cluster
        self.options = options
        self.state = state
        self.closed = False
        with cluster.lock:
            cluster.opened += 1

    def _signal(self, x: np.ndarray, clean: np.ndarray) -> np.ndarray:
        rng = np.random.default_rng(self.cluster.seed)
        behavior = self.cluster.behavior
        if behavior == "noise":
            return rng.normal(0.0, 1.0, x.size)
        if behavior == "flat":
            return np.full(x.size, 0.5)
        signal = clean + rng.normal(0.0, 0.01, x.size)
        if behavior == "nan":
            signal[x.size // 2] = np.nan
        return signal

    def run(self, experiment: Experiment) -> ExperimentResult:
        if self.closed:
            raise RuntimeError("runner is closed")
        self.cluster.enter()
        try:
            if self.cluster.run_seconds:
                time.sleep(self.cluster.run_seconds)
            with self.cluster.lock:
                self.cluster.runs.append(experiment)
            if self.cluster.behavior == "error":
                raise RuntimeError("controller fault")
            if isinstance(experiment, T1Experiment):
                delays = np.asarray(experiment.delays_ns, dtype=float)
                clean = 0.8 * np.exp(-delays / TRUE_T1_NS) + 0.1
                return ExperimentResult(
                    experiment=experiment,
                    axes={"delay_ns": delays},
                    iq=_rotate(self._signal(delays, clean)),
                )
            if isinstance(experiment, ResonatorSpectroscopyExperiment):
                detunings = np.asarray(experiment.detunings_hz, dtype=float)
                u = (detunings - RESONANCE_OFFSET_HZ) / RESONANCE_HALF_WIDTH_HZ
                clean = 1.0 - 0.6 / (1.0 + u**2)
                return ExperimentResult(
                    experiment=experiment,
                    axes={"frequency_hz": RESONATOR_RF_HZ + detunings},
                    # A magnitude dip: keep the phase fixed so |IQ| is the signal itself.
                    iq=self._signal(detunings, clean) * np.exp(1j * 0.3),
                    metadata={"resonator_rf_frequency_hz": RESONATOR_RF_HZ},
                )
            raise TypeError(type(experiment).__name__)
        finally:
            self.cluster.leave()

    def version(self) -> str:
        return "fake-qm 0.0"

    def close(self) -> None:
        self.closed = True
        with self.cluster.lock:
            self.cluster.closed += 1
