"""An offline stand-in for the QM runtime: it synthesizes the data a cluster would return.

It honors the same ``ProgramRunner`` protocol as ``qdash_qm.backend.runtime``, so the
backend, the session coordination, and every task run unchanged without qm-qua or QuAM. It
never calls a request's QUA builder; it recognizes the program by its name and synthesizes the
streams that program would save, plus the metadata its builder would record. A batch is one
program: it is recorded once in ``FakeCluster.batches`` and returns each request's own data.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import numpy as np

from qdash_qm.backend import BuiltProgram, QuaBatchRequest, QuaProgramRequest, QuaProgramResult

if TYPE_CHECKING:
    from qdash_qm.backend.config import QMBackendOptions, QuamState

TRUE_T1_NS = 40_000.0
RESONATOR_RF_HZ = 7.1e9
RESONANCE_OFFSET_HZ = 800_000.0
RESONANCE_HALF_WIDTH_HZ = 600_000.0
QUBIT_RF_HZ = 5.0e9
QUBIT_LINE_OFFSET_HZ = 400_000.0
QUBIT_LINE_HALF_WIDTH_HZ = 300_000.0
TRUE_PI_SCALE = 0.83
PULSE_AMPLITUDE = 0.2
# f_qubit - f_drive: the offset a two-sided Ramsey must recover with its sign.
QUBIT_DETUNING_HZ = 60_000.0
TRUE_T2_STAR_NS = 15_000.0
TRUE_T2_ECHO_NS = 60_000.0
# Single-shot blobs: |1> sits this far from |0> with this Gaussian spread per quadrature.
BLOB_SEPARATION = 1.0
BLOB_SIGMA = 0.2

Behavior = Literal["good", "noise", "nan", "flat", "error"]


@dataclass
class FakeCluster:
    """What every fake runner of a test shares: behavior, delays, and observations."""

    behavior: Behavior = "good"
    run_seconds: float = 0.0
    seed: int = 7
    active: int = 0
    max_active: int = 0
    runs: list[QuaProgramRequest] = field(default_factory=list)
    batches: list[QuaBatchRequest] = field(default_factory=list)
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


def t1_request(qubit: str = "q0", delays_ns: tuple[int, ...] = (16, 4_016, 8_016, 12_016)):
    """Return a T1-shaped request whose builder records the QuAM qubit it was given."""
    built: list[object] = []

    def build(quam_qubit: object) -> BuiltProgram:
        built.append(quam_qubit)
        return BuiltProgram(program="prog", metadata={"built_for": qubit})

    request = QuaProgramRequest(
        name="qm.qua.t1",
        qubit=qubit,
        build=build,
        axes={"delay_ns": np.asarray(delays_ns, dtype=float)},
        parameters={"n_avg": 1},
    )
    return request, built


def _result(request: QuaProgramRequest, iq: np.ndarray, **metadata: object) -> QuaProgramResult:
    return QuaProgramResult(
        request=request,
        streams={"I": iq.real, "Q": iq.imag},
        metadata={**metadata, "job_id": f"fake-{request.name}"},
    )


class FakeQMRunner:
    """Returns synthetic averaged I and Q streams for each known QUA program."""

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

    def run(self, request: QuaProgramRequest) -> QuaProgramResult:
        if self.closed:
            raise RuntimeError("runner is closed")
        self.cluster.enter()
        try:
            if self.cluster.run_seconds:
                time.sleep(self.cluster.run_seconds)
            with self.cluster.lock:
                self.cluster.runs.append(request)
            return self._synthesize(request)
        finally:
            self.cluster.leave()

    def run_batch(self, batch: QuaBatchRequest) -> tuple[QuaProgramResult, ...]:
        if self.closed:
            raise RuntimeError("runner is closed")
        self.cluster.enter()
        try:
            if self.cluster.run_seconds:
                time.sleep(self.cluster.run_seconds)
            with self.cluster.lock:
                self.cluster.batches.append(batch)
            results = tuple(self._synthesize(request) for request in batch.requests)
            return tuple(
                QuaProgramResult(
                    request=result.request,
                    streams=result.streams,
                    metadata={**result.metadata, "batch_qubits": list(batch.qubits)},
                )
                for result in results
            )
        finally:
            self.cluster.leave()

    def _synthesize(self, request: QuaProgramRequest) -> QuaProgramResult:
        if self.cluster.behavior == "error":
            raise RuntimeError("controller fault")
        if request.name == "qm.qua.t1":
            delays = np.asarray(request.axes["delay_ns"], dtype=float)
            clean = 0.8 * np.exp(-delays / TRUE_T1_NS) + 0.1
            return _result(request, _rotate(self._signal(delays, clean)))
        if request.name == "qm.qua.qubit_spectroscopy":
            detunings = np.asarray(request.axes["detuning_hz"], dtype=float)
            u = (detunings - QUBIT_LINE_OFFSET_HZ) / QUBIT_LINE_HALF_WIDTH_HZ
            clean = 0.2 + 0.5 / (1.0 + u**2)
            return _result(
                request, _rotate(self._signal(detunings, clean)), xy_rf_frequency_hz=QUBIT_RF_HZ
            )
        if request.name == "qm.qua.power_rabi":
            scales = np.asarray(request.axes["amplitude_scale"], dtype=float)
            clean = 0.5 - 0.4 * np.cos(np.pi * scales / TRUE_PI_SCALE)
            return _result(
                request, _rotate(self._signal(scales, clean)), pulse_amplitude=PULSE_AMPLITUDE
            )
        if request.name == "qm.qua.ramsey":
            delays = np.asarray(request.axes["delay_ns"], dtype=float)
            signs = np.asarray(request.axes["detuning_sign"], dtype=float)
            detuning = float(request.parameters["detuning_hz"])
            # Advancing the frame by sign * detuning * t drives at f_drive + sign * detuning.
            fringe_hz = np.abs(QUBIT_DETUNING_HZ - signs * detuning)
            clean = 0.5 + 0.4 * np.exp(-delays / TRUE_T2_STAR_NS) * np.cos(
                2 * np.pi * fringe_hz * delays * 1e-9
            )
            return _result(
                request, _rotate(self._signal(delays, clean)), xy_rf_frequency_hz=QUBIT_RF_HZ
            )
        if request.name == "qm.qua.t2_echo":
            delays = np.asarray(request.axes["delay_ns"], dtype=float)
            clean = 0.8 * np.exp(-delays / TRUE_T2_ECHO_NS) + 0.1
            return _result(request, _rotate(self._signal(delays, clean)))
        if request.name == "qm.qua.readout_classification":
            return self._shots(request)
        if request.name == "qm.qua.resonator_spectroscopy":
            detunings = np.asarray(request.axes["detuning_hz"], dtype=float)
            u = (detunings - RESONANCE_OFFSET_HZ) / RESONANCE_HALF_WIDTH_HZ
            clean = 1.0 - 0.6 / (1.0 + u**2)
            # A magnitude dip: keep the phase fixed so |IQ| is the signal itself.
            iq = self._signal(detunings, clean) * np.exp(1j * 0.3)
            return _result(request, iq, resonator_rf_frequency_hz=RESONATOR_RF_HZ)
        raise ValueError(f"no synthetic data for {request.name}")

    def _shots(self, request: QuaProgramRequest) -> QuaProgramResult:
        rng = np.random.default_rng(self.cluster.seed)
        n = request.points
        behavior = self.cluster.behavior
        separation = 0.0 if behavior == "noise" else BLOB_SEPARATION
        shots = {
            state: rng.normal(0.0, BLOB_SIGMA, n) + 1j * rng.normal(0.0, BLOB_SIGMA, n)
            for state in ("g", "e")
        }
        shots["e"] = shots["e"] + separation
        if behavior == "flat":
            shots = {state: np.full(n, 0.5 + 0.5j) for state in shots}
        shots = {state: _rotate(values) for state, values in shots.items()}
        if behavior == "nan":
            shots["e"][n // 2] = np.nan
        streams: dict[str, np.ndarray] = {}
        for state, values in shots.items():
            streams[f"I_{state}"] = values.real
            streams[f"Q_{state}"] = values.imag
        return QuaProgramResult(
            request=request, streams=streams, metadata={"job_id": f"fake-{request.name}"}
        )

    def version(self) -> str:
        return "fake-qm 0.0"

    def close(self) -> None:
        self.closed = True
        with self.cluster.lock:
            self.cluster.closed += 1
