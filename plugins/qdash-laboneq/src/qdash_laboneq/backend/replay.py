"""Measurement data for ``emulation`` mode: a deterministic qubit model, or recorded replays.

The LabOne Q emulator compiles and runs the native experiment, which checks the experiment
against the device setup, but every acquisition it returns is a constant placeholder rather
than a qubit's response. In emulation the backend therefore keeps the native run (its result
handles, shapes, sweep axes, and calibration-trace handles) and substitutes the values from a
:class:`ReplaySource`:

- :class:`SyntheticResponse` models a transmon from the quantum element's baseline parameters,
  with resonances and coherence times offset from the baseline by fixed amounts, so the
  analysis has something to find, and with noise from a seed derived from ``replay_seed``, the
  qubit, and the experiment, so a run is reproducible.
- :class:`RecordedReplay` reads acquisitions recorded earlier (see :func:`write_recording`)
  from ``replay_dir``. A recording that is missing or was taken with another sweep is an
  error; it never falls back to the synthetic model.

Both return data tagged with its :data:`~qdash_laboneq.backend.session.DataOrigin`. Hardware mode
never constructs a replay source.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol

import numpy as np

from qdash_laboneq.backend.documents import LabOneQConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash_laboneq.backend.qpu import QuantumElementView
    from qdash_laboneq.backend.session import AcquisitionResult, DataOrigin, ExperimentRequest

RECORDING_FORMAT: Final = "qdash-laboneq-replay/2"

# Offsets of the modelled qubit from its baseline, which the tune-up should recover.
RESONATOR_OFFSET_HZ: Final = 600_000.0
RESONATOR_HALF_WIDTH_HZ: Final = 1_000_000.0
QUBIT_OFFSET_HZ: Final = 400_000.0
QUBIT_HALF_WIDTH_HZ: Final = 500_000.0
PI_AMPLITUDE_SCALE: Final = 0.92
DEFAULT_PI_AMPLITUDE: Final = 0.5
DEFAULT_T1_S: Final = 40e-6
DEFAULT_T2_STAR_S: Final = 15e-6
NOISE: Final = 0.01
# Readout points of |g> and |e> in the IQ plane, as an integrated readout separates them.
GROUND_IQ: Final = complex(0.3, 0.2)
EXCITED_IQ: Final = complex(-0.35, 0.75)


@dataclass(frozen=True)
class ReplayData:
    """Values substituted for the emulator's placeholder acquisitions.

    Attributes:
        data: The complex result, shaped like the native acquisition.
        cal_traces: The calibration traces by state.
        origin: ``emulation_synthetic`` or ``emulation_replay``.
        metadata: What produced the values (model and seed, or the recording's path).

    """

    data: np.ndarray
    cal_traces: Mapping[str, complex]
    origin: DataOrigin
    metadata: Mapping[str, Any] = field(default_factory=dict)


class ReplaySource(Protocol):
    """Supplies the measurement values of an emulated experiment."""

    def acquire(
        self,
        request: ExperimentRequest,
        element: QuantumElementView,
        cal_states: tuple[str, ...],
    ) -> ReplayData:
        """Return values for ``request`` on ``element`` with the given calibration states."""
        ...


def _seed(seed: int, request: ExperimentRequest) -> int:
    digest = hashlib.sha256(f"{seed}/{request.qubit}/{request.experiment}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def _baseline(element: QuantumElementView, name: str, default: float | None = None) -> float:
    """Return a baseline parameter; ``default`` stands in for one that is unset or 0."""
    value = element.number(name)
    if value is None or value == 0:
        if default is None:
            raise LabOneQConfigError(
                f"Quantum element {element.uid} has no {name} to model its response from"
            )
        return default
    return value


def _lorentzian(x: np.ndarray, center: float, half_width: float) -> np.ndarray:
    return 1.0 / (1.0 + ((x - center) / half_width) ** 2)


def _population(p_excited: np.ndarray) -> np.ndarray:
    return GROUND_IQ + (EXCITED_IQ - GROUND_IQ) * p_excited


class SyntheticResponse:
    """A deterministic transmon response built from the quantum element's baseline."""

    def __init__(self, seed: int = 0) -> None:
        """Seed the noise; the same seed, qubit, and experiment give the same data."""
        self.seed = seed

    def _parameter(
        self, request: ExperimentRequest, element: QuantumElementView, name: str
    ) -> float:
        value = request.temporary_parameters.get(name)
        return float(value) if value is not None else _baseline(element, name)

    def _signal(self, request: ExperimentRequest, element: QuantumElementView) -> np.ndarray:
        x = np.asarray(request.sweep, dtype=np.float64)
        if request.experiment == "resonator_spectroscopy":
            center = _baseline(element, "readout_resonator_frequency") + RESONATOR_OFFSET_HZ
            dip = 1.0 - 0.6 * _lorentzian(x, center, RESONATOR_HALF_WIDTH_HZ)
            return dip * np.exp(1j * 0.3)
        if request.experiment == "qubit_spectroscopy":
            center = _baseline(element, "resonance_frequency_ge") + QUBIT_OFFSET_HZ
            return _population(0.8 * _lorentzian(x, center, QUBIT_HALF_WIDTH_HZ))
        if request.experiment == "amplitude_rabi":
            pi = _baseline(element, "ge_drive_amplitude_pi", DEFAULT_PI_AMPLITUDE)
            return _population(0.5 - 0.5 * np.cos(np.pi * x / (pi * PI_AMPLITUDE_SCALE)))
        if request.experiment == "lifetime_measurement":
            t1 = _baseline(element, "ge_T1", DEFAULT_T1_S)
            return _population(np.exp(-x / t1))
        true_frequency = _baseline(element, "resonance_frequency_ge") + QUBIT_OFFSET_HZ
        drive = self._parameter(request, element, "resonance_frequency_ge")
        detuning = float(request.options.get("detuning", 0.0))
        # The x90 phase advances by detuning * t, so the fringe beats the detuning against the
        # qubit's offset from the drive.
        fringe = abs(detuning - (true_frequency - drive))
        t2_star = _baseline(element, "ge_T2_star", DEFAULT_T2_STAR_S)
        return _population(0.5 - 0.5 * np.exp(-x / t2_star) * np.cos(2 * math.pi * fringe * x))

    def acquire(
        self,
        request: ExperimentRequest,
        element: QuantumElementView,
        cal_states: tuple[str, ...],
    ) -> ReplayData:
        """Return the modelled response with deterministic Gaussian noise."""
        rng = np.random.default_rng(_seed(self.seed, request))
        clean = self._signal(request, element)
        noise = rng.normal(0.0, NOISE, clean.size) + 1j * rng.normal(0.0, NOISE, clean.size)
        states = {"g": GROUND_IQ, "e": EXCITED_IQ, "f": EXCITED_IQ + (EXCITED_IQ - GROUND_IQ)}
        return ReplayData(
            data=clean + noise,
            cal_traces={state: states[state] for state in cal_states},
            origin="emulation_synthetic",
            metadata={"replay_model": "qdash_laboneq.synthetic_transmon/1", "seed": self.seed},
        )


def recording_path(replay_dir: str | Path, experiment: str, qubit: str) -> Path:
    """Return where the recording of ``experiment`` on ``qubit`` lives."""
    return Path(replay_dir).expanduser() / experiment / f"{qubit}.json"


def _complex_pair(value: Any, where: str) -> complex:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
    ):
        raise LabOneQConfigError(f"{where} must be [real, imag]")
    return complex(value[0], value[1])


def acquisition_settings(request: ExperimentRequest, element: QuantumElementView) -> dict[str, Any]:
    """Return what an acquisition depends on besides its sweep, as plain JSON values.

    That is the experiment options (``count``, the Ramsey ``detuning``), the temporary
    parameters, and the quantum element's effective parameters: the serialized ones with the
    temporary parameters applied, which hold the drive and readout frequencies, the local
    oscillators, and the pulse amplitudes. A recording replays only for the same settings.
    """
    effective = {**dict(element.parameters), **dict(request.temporary_parameters)}
    settings = {
        "options": dict(request.options),
        "temporary_parameters": dict(request.temporary_parameters),
        "parameters": effective,
    }
    # The JSON round trip makes NumPy scalars plain values, as they are once recorded.
    return json.loads(json.dumps(settings, allow_nan=False, default=_json_scalar))


def _json_scalar(value: object) -> object:
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"{type(value).__name__} is not a JSON value")


def _component(value: object, shape: tuple[int, ...], where: str) -> np.ndarray:
    try:
        array = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as e:
        raise LabOneQConfigError(f"{where} is not a list of numbers: {e}") from e
    if array.shape != shape:
        # NumPy would broadcast a shorter component; a recording must match point by point.
        raise LabOneQConfigError(f"{where} has shape {array.shape}; the sweep has {shape}")
    return array


class RecordedReplay:
    """Acquisitions recorded earlier, replayed for the same sweep only."""

    def __init__(self, directory: str | Path) -> None:
        """Read recordings from ``directory``/<experiment>/<qubit>.json."""
        self.directory = Path(directory).expanduser()

    def acquire(
        self,
        request: ExperimentRequest,
        element: QuantumElementView,
        cal_states: tuple[str, ...],
    ) -> ReplayData:
        """Return the recording of ``request``.

        Raises:
            LabOneQConfigError: If there is no recording, it is malformed, or it was taken
                with another sweep, other acquisition settings, or other calibration states.

        """
        path = recording_path(self.directory, request.experiment, request.qubit)
        if not path.is_file():
            raise LabOneQConfigError(
                f"No replay recording {path} for {request.name} on {request.qubit}; record one "
                "or remove replay_dir to use the synthetic response"
            )
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise LabOneQConfigError(f"Cannot read replay recording {path}: {e}") from e
        if not isinstance(document, dict) or document.get("format") != RECORDING_FORMAT:
            raise LabOneQConfigError(f"{path} is not a {RECORDING_FORMAT} recording")
        sweep = np.asarray(document.get("sweep"), dtype=np.float64)
        if sweep.shape != request.sweep.shape or not np.allclose(
            sweep, request.sweep, rtol=1e-12, atol=0.0
        ):
            raise LabOneQConfigError(
                f"Replay recording {path} was taken with another sweep than {request.name} asks"
            )
        expected = acquisition_settings(request, element)
        if document.get("settings") != expected:
            raise LabOneQConfigError(
                f"Replay recording {path} was taken with other acquisition settings (options, "
                f"temporary parameters, or {element.uid} parameters) than {request.name} uses "
                "now; record it again"
            )
        result = document.get("result")
        if not isinstance(result, dict):
            raise LabOneQConfigError(f"{path} has no result")
        real = _component(result.get("real"), request.sweep.shape, f"{path} result.real")
        imag = _component(result.get("imag"), request.sweep.shape, f"{path} result.imag")
        data = real + 1j * imag
        raw_traces = document.get("cal_traces") or {}
        if not isinstance(raw_traces, dict) or set(raw_traces) != set(cal_states):
            raise LabOneQConfigError(
                f"Replay recording {path} holds calibration traces {sorted(raw_traces)}; the "
                f"experiment acquires {sorted(cal_states)}"
            )
        return ReplayData(
            data=data,
            cal_traces={
                state: _complex_pair(value, f"{path} cal_traces.{state}")
                for state, value in raw_traces.items()
            },
            origin="emulation_replay",
            metadata={"replay_recording": str(path), "recorded_from": document.get("origin")},
        )


def write_recording(
    result: AcquisitionResult, replay_dir: str | Path, element: QuantumElementView
) -> Path:
    """Record an acquisition so a later emulation can replay it; returns the file written.

    ``element`` is the quantum element as the session loaded it (``LabOneQBackend.baseline``),
    whose effective parameters are recorded with the experiment options, so the recording is
    replayed only for an acquisition with the same settings.
    """
    path = recording_path(replay_dir, result.request.experiment, result.request.qubit)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "format": RECORDING_FORMAT,
        "experiment": result.request.experiment,
        "qubit": result.request.qubit,
        "origin": result.origin,
        "settings": acquisition_settings(result.request, element),
        "sweep": result.request.sweep.tolist(),
        "result": {"real": result.data.real.tolist(), "imag": result.data.imag.tolist()},
        "cal_traces": {
            state: [value.real, value.imag] for state, value in result.cal_traces.items()
        },
    }
    path.write_text(json.dumps(document, allow_nan=False), encoding="utf-8")
    return path


def replay_source(replay_dir: str | None, seed: int) -> ReplaySource:
    """Return the recorded replays in ``replay_dir``, or the synthetic response without one."""
    if replay_dir is not None:
        return RecordedReplay(replay_dir)
    return SyntheticResponse(seed)
