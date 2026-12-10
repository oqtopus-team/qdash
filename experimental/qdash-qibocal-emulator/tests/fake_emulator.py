"""In-memory stand-in for a Qibocal session on a Qibolab emulator.

It returns objects shaped like Qibocal 0.2 ``Results`` and ``Data`` (dicts keyed by qubit
and NumPy record arrays) from a simple transmon model, so the tasks run end to end
without ``qibocal`` installed. Frequencies are in Hz and times in ns, as in Qibolab.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np

from qdash_qibocal_emulator.backend import ProtocolOutput, QibocalEmulatorOptions, QubitTarget

if TYPE_CHECKING:
    from collections.abc import Mapping

RESONATOR_HZ = 7.25e9
QUBIT_HZ = 5.1e9
PI_AMPLITUDE_AT_40NS = 0.2
T1_NS = 35_000.0
T1_ERR_NS = 500.0


def _sweep(spec: Any, center: float) -> np.ndarray:
    if spec[0] == "center":
        _, width, step = spec
        return np.arange(center - width / 2, center + width / 2, step)
    start, stop, step = spec
    return np.arange(start, stop, step)


def _record(**columns: np.ndarray) -> np.recarray:
    """Build a record array like the ones Qibocal stores per qubit."""
    dtype = [(name, float) for name in columns]
    return np.rec.fromarrays(list(columns.values()), dtype=dtype)


def _lorentzian(x: np.ndarray, center: float, width: float, depth: float) -> np.ndarray:
    return 1.0 - depth / (1.0 + ((x - center) / width) ** 2)


@dataclass
class FakeEmulatorSession:
    """Records every call and simulates one transmon per qubit."""

    options: QibocalEmulatorOptions
    probe_hz: float = 7.24e9
    drive_hz: float = 5.09e9
    applied: list[tuple[QubitTarget, dict[str, float]]] = field(default_factory=list)
    runs: list[tuple[str, list[QubitTarget], dict[str, Any]]] = field(default_factory=list)
    closed: bool = False
    fail_fit: bool = False
    # Return Rabi fit parameters in a shape the task cannot draw.
    malformed_rabi_fit: bool = False
    # "none" sets results.fitted_parameters to None; "absent" omits the attribute.
    fitted_parameters_container: str = "mapping"

    def apply_parameters(self, target: QubitTarget, parameters: Mapping[str, float]) -> None:
        self.applied.append((target, dict(parameters)))
        self.probe_hz = parameters.get("readout_frequency", self.probe_hz)
        self.drive_hz = parameters.get("qubit_frequency", self.drive_hz)

    def run_protocol(
        self, protocol_name: str, targets: list[QubitTarget], parameters: Mapping[str, Any]
    ) -> ProtocolOutput:
        self.runs.append((protocol_name, list(targets), dict(parameters)))
        handler = getattr(self, f"_{protocol_name}")
        results: dict[str, dict[QubitTarget, Any]] = {}
        data: dict[str, dict[QubitTarget, Any]] = {}
        for target in targets:
            fit, acquired = handler(dict(parameters))
            for name, value in fit.items():
                results.setdefault(name, {})
                if not self.fail_fit:
                    results[name][target] = value
            for name, value in acquired.items():
                data.setdefault(name, {})[target] = value
        if self.fitted_parameters_container == "none":
            results["fitted_parameters"] = None  # ty: ignore[invalid-assignment]
        elif self.fitted_parameters_container == "absent":
            results.pop("fitted_parameters", None)
        return ProtocolOutput(results=SimpleNamespace(**results), data=SimpleNamespace(**data))

    def _resonator_spectroscopy(
        self, parameters: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        freq = _sweep(parameters["frequency"], self.probe_hz)
        signal = _lorentzian(freq, RESONATOR_HZ, 1e6, 0.8)
        trace = _record(freq=freq, signal=signal, phase=np.zeros_like(freq))
        # Qibocal's [amplitude, center, sigma, offset, slope] of the same Lorentzian dip.
        fitted = [-0.8 * np.pi * 1e6, RESONATOR_HZ, 1e6, 1.0, 0.0]
        return {"frequency": RESONATOR_HZ, "fitted_parameters": fitted}, {"data": trace}

    def _qubit_spectroscopy(
        self, parameters: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        freq = _sweep(parameters["frequency"], self.drive_hz)
        # Readout off resonance sees no qubit response.
        contrast = 0.5 if abs(self.probe_hz - RESONATOR_HZ) < 1e6 else 0.0
        magnitude = _lorentzian(freq, QUBIT_HZ, 2e6, contrast)
        iq = np.column_stack([magnitude, np.zeros_like(magnitude)])
        fitted = [-contrast * np.pi * 2e6, QUBIT_HZ, 2e6, 1.0]
        return {"frequency": QUBIT_HZ, "fitted_parameters": fitted}, {
            "data": iq,
            "drive_frequencies": list(freq),
        }

    def _rabi_amplitude_signal(
        self, parameters: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        length = float(parameters["pulse_length"])
        pi_amp = PI_AMPLITUDE_AT_40NS * 40.0 / length
        amp = np.arange(parameters["min_amp"], parameters["max_amp"], parameters["step_amp"])
        i = 0.5 * (1 - np.cos(np.pi * amp / pi_amp))
        trace = _record(amp=amp, i=i, q=np.zeros_like(amp))
        # Qibocal fits [offset, amplitude, period, phase] to the centered principal component.
        fitted = (
            [0.5, 0.5]
            if self.malformed_rabi_fit
            else [0.5 - float(np.mean(i)), -0.5, 2 * pi_amp, 0.0]
        )
        return {"amplitude": pi_amp, "length": length, "fitted_parameters": fitted}, {"data": trace}

    def _t1_signal(self, parameters: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        wait = np.arange(
            parameters["delay_before_readout_start"],
            parameters["delay_before_readout_end"],
            parameters["delay_before_readout_step"],
        ).astype(float)
        signal = 1.0 - 1.0 * np.exp(-wait / T1_NS)
        trace = _record(wait=wait, signal=signal, phase=np.zeros_like(wait))
        fit = {"t1": [T1_NS, T1_ERR_NS], "fitted_parameters": [1.0, 1.0, T1_NS]}
        return fit, {"data": trace}

    def version(self) -> str:
        return f"fake emulator ({self.options.platform})"

    def close(self) -> None:
        self.closed = True
