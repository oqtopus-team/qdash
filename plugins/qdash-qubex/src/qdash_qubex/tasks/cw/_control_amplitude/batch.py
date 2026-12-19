"""Batch execution helpers of CheckControlAmplitude: per-qubit inputs and retry rounds.

``MultiplexedResonance`` is the only caller of the temporary multiplexed CW
shim (``qdash_qubex.tasks._multiplexed.cw``) for this task.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from qdash_qubex.tasks._multiplexed.cw import multiplexed_measure_qubit_resonance
from qdash_qubex.tasks._runtime.batch_inputs import required
from qdash_qubex.tasks._runtime.quel3_workarounds import quel3_sweep_ports_workaround
from qdash_qubex.tasks.cw._control_amplitude.fit import AttemptFit

Attempt = tuple[Mapping[str, Any], AttemptFit]


@dataclass(frozen=True)
class ControlAmplitudeInputs:
    """One qubit's resolved calibration inputs, in their declared units."""

    control_frequency: float
    readout_frequency: float
    readout_amplitude: float
    coarse_control_amplitude: float

    @classmethod
    def from_values(cls, values: Mapping[str, float | None]) -> "ControlAmplitudeInputs":
        return cls(
            control_frequency=required(values, "control_frequency"),
            readout_frequency=required(values, "readout_frequency"),
            readout_amplitude=required(values, "readout_amplitude"),
            coarse_control_amplitude=required(values, "coarse_control_amplitude"),
        )

    def values(self) -> dict[str, float]:
        """The inputs keyed by their input parameter names."""
        return {
            "control_frequency": self.control_frequency,
            "readout_frequency": self.readout_frequency,
            "readout_amplitude": self.readout_amplitude,
            "coarse_control_amplitude": self.coarse_control_amplitude,
        }


@dataclass(frozen=True)
class MultiplexedResonance:
    """Measures one retry round: the requested qubits of every MUX in one multiplexed call."""

    exp: Any
    units: list[list[str]]
    slots: Mapping[str, int]
    inputs: Mapping[str, ControlAmplitudeInputs]
    sweeps: Mapping[str, np.ndarray]
    target_rabi_rate: float
    simultaneous_drive: bool
    shots: int
    interval: float
    max_readout_span_ghz: float
    allow_adjacent: bool

    def __call__(self, amplitudes: dict[str, float]) -> dict[str, Mapping[str, Any]]:
        """Each requested qubit's ``measure_qubit_resonance`` payload at its amplitude."""
        active_units = [
            active
            for active in ([label for label in unit if label in amplitudes] for unit in self.units)
            if active
        ]
        if not active_units:
            return {}
        active = [label for unit in active_units for label in unit]
        # One multiplexed call per round: the shim combines compatible qubits of
        # every MUX into shared waves, so retries never serialize MUX by MUX.
        results = multiplexed_measure_qubit_resonance(
            self.exp,
            active,
            frequency_ranges={label: self.sweeps[label] for label in active},
            control_amplitudes={label: amplitudes[label] for label in active},
            readout_amplitudes={label: self.inputs[label].readout_amplitude for label in active},
            readout_frequencies={label: self.inputs[label].readout_frequency for label in active},
            target_rabi_rate=self.target_rabi_rate,
            simultaneous_drive=self.simultaneous_drive,
            shots=self.shots,
            interval=self.interval,
            max_readout_span_ghz=self.max_readout_span_ghz,
            allow_adjacent=self.allow_adjacent,
            mux_slots={label: self.slots[label] for label in active if label in self.slots} or None,
            mux_units=active_units,
            # Isolate each scanned set of drive ports on QuEL-3, as
            # CheckQubitSpectroscopy does; a no-op on other backends.
            drive_context=lambda targets: quel3_sweep_ports_workaround(self.exp, targets),
        )
        # The payload itself, so legacy figure keys are read without warnings.
        return {label: dict(result.data) for label, result in results.items()}


def run_retry_rounds(
    plans: Mapping[str, list[float]],
    measure: Callable[[dict[str, float]], Mapping[str, Mapping[str, Any]]],
    evaluate: Callable[[str, float, Mapping[str, Any]], AttemptFit],
) -> dict[str, list[Attempt]]:
    """Measure every qubit at its first amplitude, then retry only the qubits not yet accepted.

    Round ``i`` measures, in one ``measure`` call, the qubits whose every attempt
    so far was rejected and that still have an ``i``-th amplitude in their plan.
    """
    attempts: dict[str, list[Attempt]] = {label: [] for label in plans}
    pending = list(plans)
    index = 0
    while pending:
        amplitudes = {label: plans[label][index] for label in pending if index < len(plans[label])}
        if not amplitudes:
            break
        measured = measure(amplitudes)
        for label, amplitude in amplitudes.items():
            attempts[label].append((measured[label], evaluate(label, amplitude, measured[label])))
        pending = [label for label in amplitudes if not attempts[label][-1][1].accepted]
        index += 1
    return attempts


def chosen_result(attempts: list[Attempt], min_r2: float) -> dict[str, Any]:
    """The first accepted attempt, else the best-R² one, in the payload ``run`` returns."""
    measured, chosen = next(
        ((m, f) for m, f in attempts if f.accepted),
        max(attempts, key=lambda pair: -math.inf if pair[1].r2 is None else pair[1].r2),
    )
    result = dict(measured)
    result.update(
        {
            "estimated_amplitude": chosen.estimated_amplitude,
            "rabi_rate": chosen.rabi_rate,
            "f0": chosen.f0,
            "r2": chosen.r2,
            "fig": chosen.fig,
            "control_amplitude": chosen.control_amplitude,
            "fit_method": chosen.method,
            "fit_accepted": chosen.accepted,
            "fit_reason": chosen.reason,
            "min_r2": min_r2,
            "attempts": [fit.summary() for _, fit in attempts],
        }
    )
    return result
