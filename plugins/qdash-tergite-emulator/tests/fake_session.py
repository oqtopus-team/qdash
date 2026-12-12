"""In-memory stand-in for a Tergite Tuner session in dummy mode.

It mirrors what ``tergite_tuner.run_node`` does for the five nodes the tasks run: the same
sweep names, axis order, and device-state paths, in Tergite units (Hz, s, and T1 in μs). Like
Tergite, it refuses to run a node whose upstream values were not supplied, so the tasks run end
to end without ``tergite_tuner`` installed.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from qdash_tergite_emulator.backend import NodeExecutionOutput, TergiteEmulatorOptions

if TYPE_CHECKING:
    from collections.abc import Mapping

RESONATOR_HZ = 6.15e9
QUBIT_HZ = 4.44e9
PI_AMPLITUDE = 0.5
RXY_DURATION_S = 28e-9
RAMSEY_SHIFT_HZ = 200e3
T1_US = 60.0
T1_ERROR_US = 0.5
PNG = b"\x89PNG\r\n\x1a\nfake"

# Tergite node -> the device-state paths it needs before quantify-scheduler can compile it.
REQUIRED = {
    "resonator_spectroscopy": (),
    "qubit_01_spectroscopy": ("clock_freqs:readout",),
    "rabi_oscillations": ("clock_freqs:readout", "clock_freqs:f01"),
    "ramsey_correction": (
        "clock_freqs:readout",
        "clock_freqs:f01",
        "rxy:amp180",
        "rxy:duration",
    ),
    "t1": ("clock_freqs:readout", "clock_freqs:f01", "rxy:amp180", "rxy:duration"),
}


@dataclass
class ConcurrencyTracker:
    """Counts runs in progress; sessions that share one reveal overlap across backends."""

    active: int = 0
    max_active: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def enter(self) -> None:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)

    def leave(self) -> None:
        with self.lock:
            self.active -= 1


def _peak(x: np.ndarray, center: float, width: float) -> np.ndarray:
    return 1.0 / (1.0 + ((x - center) / width) ** 2)


@dataclass
class FakeTergiteSession:
    """Records every call and returns Tergite-shaped results."""

    options: TergiteEmulatorOptions
    applied: list[tuple[str, dict[str, float]]] = field(default_factory=list)
    state: dict[str, dict[str, float]] = field(default_factory=dict)
    runs: list[tuple[str, str, dict[str, float]]] = field(default_factory=list)
    closed: bool = False
    # Status the node records instead of "calibrated".
    status: str | None = "calibrated"
    # Values a node stores over its own fit, by Tergite path.
    overrides: dict[str, Any] = field(default_factory=dict)
    save_png: bool = True
    # The device's drive pulse duration in s; None leaves it out of the record, as a device
    # config without rxy.duration does in Tergite.
    device_rxy_duration: float | None = RXY_DURATION_S
    # Seconds each run takes, and the runs in progress at once.
    delay: float = 0.0
    tracker: ConcurrencyTracker = field(default_factory=ConcurrencyTracker)

    def apply_parameters(self, target: str, state: Mapping[str, float]) -> None:
        self.applied.append((target, dict(state)))
        self.state[target] = dict(state)

    def run_node(self, node_name: str, target: str) -> NodeExecutionOutput:
        self.tracker.enter()
        try:
            if self.delay:
                time.sleep(self.delay)
            return self._run(node_name, target)
        finally:
            self.tracker.leave()

    def _run(self, node_name: str, target: str) -> NodeExecutionOutput:
        device = (
            {} if self.device_rxy_duration is None else {"rxy:duration": self.device_rxy_duration}
        )
        applied = {**device, **self.state.get(target, {})}
        self.runs.append((node_name, target, dict(applied)))
        missing = [path for path in REQUIRED[node_name] if path not in applied]
        if missing:
            # What quantify-scheduler raises when a clock has no frequency.
            raise ValueError(f"contains clock with an undefined (initial) frequency: {missing}")
        coords, dims, s21, written = getattr(self, f"_{node_name}")(applied)
        written.update(self.overrides)
        return NodeExecutionOutput(
            node_name=node_name,
            target=target,
            transmon_result={**applied, **written},
            calibration_status=self.status,
            coords=coords,
            dims=dims,
            s21=s21,
            figure_png=PNG if self.save_png and self.options.save_plot else None,
        )

    def _resonator_spectroscopy(self, _applied: dict[str, float]) -> tuple[Any, ...]:
        frequencies = np.linspace(RESONATOR_HZ - 2e6, RESONATOR_HZ + 2e6, 91)
        s21 = (1 - 0.8 * _peak(frequencies, RESONATOR_HZ, 0.2e6)) * np.exp(0.5j)
        written = {
            "clock_freqs:readout": RESONATOR_HZ,
            "clock_freqs:readout_error": 0.0,
            "Ql": 15000.0,
            "resonator_minimum": RESONATOR_HZ,
        }
        return {"ro_frequencies": frequencies}, ("ro_frequencies",), s21, written

    def _qubit_01_spectroscopy(self, _applied: dict[str, float]) -> tuple[Any, ...]:
        amplitudes = np.linspace(1e-3, 8e-3, 5)
        frequencies = np.linspace(QUBIT_HZ - 3e6, QUBIT_HZ + 3e6, 71)
        s21 = np.tile(_peak(frequencies, QUBIT_HZ, 0.1e6), (5, 1)).astype(complex)
        written = {"clock_freqs:f01": QUBIT_HZ, "spec:spec_ampl_optimal": 1e-3}
        coords = {"spec_pulse_amplitudes": amplitudes, "spec_frequencies": frequencies}
        return coords, ("spec_pulse_amplitudes", "spec_frequencies"), s21, written

    def _rabi_oscillations(self, _applied: dict[str, float]) -> tuple[Any, ...]:
        amplitudes = np.linspace(0.002, 0.9, 61)
        s21 = (0.2 + 0.2 * np.cos(2 * np.pi * amplitudes)).astype(complex)
        written = {"rxy:amp180": PI_AMPLITUDE, "rxy:amp180_error": 0.01}
        return {"mw_amplitudes": amplitudes}, ("mw_amplitudes",), s21, written

    def _ramsey_correction(self, applied: dict[str, float]) -> tuple[Any, ...]:
        delays = np.arange(4e-9, 2048e-9, 96e-9)
        detunings = np.arange(-2.1, 2.1, 0.8) * 1e6
        s21 = np.cos(2 * np.pi * np.outer(delays, np.abs(detunings - RAMSEY_SHIFT_HZ)))
        written = {"clock_freqs:f01": applied["clock_freqs:f01"] + RAMSEY_SHIFT_HZ}
        coords = {"ramsey_delays": delays, "artificial_detunings": detunings}
        return coords, ("ramsey_delays", "artificial_detunings"), s21.astype(complex), written

    def _t1(self, _applied: dict[str, float]) -> tuple[Any, ...]:
        delays = 8e-9 + np.linspace(0, 360e-6, 30)
        decay = 1e-3 * np.exp(-delays / (T1_US * 1e-6)) + 1e-4
        s21 = np.tile(decay, (5, 1)).astype(complex)
        written = {"t1_time": T1_US, "t1_time_error": T1_ERROR_US}
        coords = {"T1_repetitions": np.arange(5), "delays": delays}
        return coords, ("T1_repetitions", "delays"), s21, written

    def version(self) -> str:
        return "fake tergite (dummy)"

    def close(self) -> None:
        self.closed = True
