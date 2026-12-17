"""Built-in Qibolab emulator platform: a NumPy ``Controller`` over ``emulator_model``.

:func:`create_emulator_platform` builds a Qibolab ``Platform`` named ``emulator`` with
qubits ``0`` to ``nqubits - 1``. Its controller, :class:`PhysicsEmulator`, plays the pulse
sequences and sweeps Qibocal sends through ``Platform.execute`` and returns IQ data from the
physics in :mod:`qdash_qibocal_emulator.backend.emulator_model`. It needs neither QuTiP nor
hardware.

Supported sweeps are drive and probe ``frequency`` on channels, and pulse ``amplitude`` and
``duration`` (including delays). Acquisition may be ``INTEGRATION`` or ``DISCRIMINATION``,
cyclic or single shot. Noise is seeded from the qubit and the swept values, so a repeated
experiment returns the same data.
"""

from __future__ import annotations

import zlib
from typing import TYPE_CHECKING, Any, Final, cast

import numpy as np
from pydantic import Field
from qibolab import (
    AcquisitionChannel,
    AcquisitionType,
    AveragingMode,
    DcChannel,
    Gaussian,
    IqChannel,
    IqConfig,
    Parameter,
    Parameters,
    Platform,
    Pulse,
    Qubit,
    Readout,
)

# Qibolab 0.2 exports no public base class for custom controllers.
from qibolab._core.instruments.abstract import Controller
from typing_extensions import override

from qdash_qibocal_emulator.backend.emulator_model import (
    GROUND,
    QubitTruth,
    averaged_iq,
    drive,
    excited_population,
    ground_truth,
    relax,
    single_shot_iq,
)

if TYPE_CHECKING:
    from qibolab import Config, ExecutionParameters, ParallelSweepers, PulseSequence

PLATFORM_NAME: Final = "emulator"
DEFAULT_NQUBITS: Final = 16
SAMPLING_RATE: Final = 1.0
# The native pulses the platform starts with; the RX envelope is the reference pi pulse.
REFERENCE_DURATION_NS: Final = 40.0
REFERENCE_ENVELOPE: Final = {"kind": "gaussian", "rel_sigma": 0.2}
READOUT_DURATION_NS: Final = 2000.0
READOUT_AMPLITUDE: Final = 0.1
INITIAL_RX_AMPLITUDE: Final = 0.15


def reference_area_ns() -> float:
    """Envelope integral, in ns, of a unit-amplitude reference pi pulse."""
    samples = int(REFERENCE_DURATION_NS * SAMPLING_RATE)
    return float(np.sum(Gaussian(rel_sigma=REFERENCE_ENVELOPE["rel_sigma"]).i(samples)))


class PhysicsEmulator(Controller):
    """Qibolab controller that simulates dispersively read-out transmons."""

    address: str = PLATFORM_NAME
    truths: dict[int, QubitTruth] = Field(default_factory=dict)

    @property
    @override
    def sampling_rate(self) -> float:
        return SAMPLING_RATE

    @override
    def connect(self) -> None:
        """Nothing to connect; the emulator is in process."""

    @override
    def disconnect(self) -> None:
        """Nothing to release."""

    @override
    def play(
        self,
        configs: dict[str, Config],
        sequences: list[PulseSequence],
        options: ExecutionParameters,
        sweepers: list[ParallelSweepers],
    ) -> dict[Any, np.ndarray]:
        if options.acquisition_type is AcquisitionType.RAW:
            raise NotImplementedError("The built-in emulator does not return raw traces")
        shape = tuple(len(_values(parallel[0])) for parallel in sweepers)
        results: dict[Any, np.ndarray] = {}
        for sequence in sequences:
            for channel, acquisition in sequence.acquisitions:
                qubit = _qubit_of(channel)
                results[acquisition.id] = self._acquire(
                    qubit, sequence, acquisition, configs, options, sweepers, shape
                )
        return results

    def _acquire(
        self,
        qubit: int,
        sequence: PulseSequence,
        acquisition: Any,
        configs: dict[str, Config],
        options: ExecutionParameters,
        sweepers: list[ParallelSweepers],
        shape: tuple[int, ...],
    ) -> np.ndarray:
        truth = self.truths[qubit]
        nshots = int(options.nshots or 1)
        singleshot = options.averaging_mode is AveragingMode.SINGLESHOT
        discriminate = options.acquisition_type is AcquisitionType.DISCRIMINATION
        rng = np.random.default_rng(_seed(qubit, sweepers, nshots))
        inner = () if discriminate else (2,)
        out = np.empty(((nshots,) if singleshot else ()) + shape + inner)
        for index in np.ndindex(*shape):
            overrides = _overrides(sweepers, index)
            excited, probe_frequency, probe_amplitude = _simulate(
                truth, sequence, acquisition, configs, overrides
            )
            if discriminate:
                outcome = (
                    (rng.random(nshots) < excited).astype(float)
                    if singleshot
                    else rng.binomial(nshots, excited) / nshots
                )
            elif singleshot:
                outcome = single_shot_iq(
                    truth, excited, probe_frequency, probe_amplitude, nshots, rng
                )
            else:
                outcome = averaged_iq(truth, excited, probe_frequency, probe_amplitude, nshots, rng)
            if singleshot:
                out[(slice(None), *index)] = outcome
            else:
                out[index] = outcome
        return out


class _Overrides:
    """Swept values at one point of the sweep grid."""

    def __init__(self) -> None:
        self.frequency: dict[str, float] = {}
        self.amplitude: dict[Any, float] = {}
        self.duration: dict[Any, float] = {}


def _values(sweeper: Any) -> np.ndarray:
    values = sweeper.values if sweeper.values is not None else np.arange(*sweeper.range)
    return np.asarray(values, dtype=float)


def _overrides(sweepers: list[ParallelSweepers], index: tuple[int, ...]) -> _Overrides:
    overrides = _Overrides()
    for parallel, position in zip(sweepers, index, strict=True):
        for sweeper in parallel:
            value = float(_values(sweeper)[position])
            if sweeper.parameter is Parameter.frequency and sweeper.channels is not None:
                overrides.frequency.update(dict.fromkeys(sweeper.channels, value))
            elif sweeper.parameter is Parameter.amplitude and sweeper.pulses is not None:
                overrides.amplitude.update({pulse.id: value for pulse in sweeper.pulses})
            elif sweeper.parameter is Parameter.duration and sweeper.pulses is not None:
                overrides.duration.update({pulse.id: value for pulse in sweeper.pulses})
            else:
                raise NotImplementedError(
                    f"The built-in emulator cannot sweep {sweeper.parameter.name}"
                )
    return overrides


def _seed(qubit: int, sweepers: list[ParallelSweepers], nshots: int) -> list[int]:
    swept = b"".join(_values(sweeper).tobytes() for parallel in sweepers for sweeper in parallel)
    return [qubit, nshots, zlib.crc32(swept)]


def _qubit_of(channel: str) -> int:
    return int(channel.split("/", 1)[0])


def _frequency(configs: dict[str, Config], overrides: _Overrides, channel: str) -> float:
    if channel in overrides.frequency:
        return overrides.frequency[channel]
    return float(cast("IqConfig", configs[channel]).frequency)


def _pulse_with(pulse: Any, overrides: _Overrides) -> Any:
    update: dict[str, float] = {}
    if pulse.id in overrides.amplitude:
        update["amplitude"] = overrides.amplitude[pulse.id]
    if pulse.id in overrides.duration:
        update["duration"] = overrides.duration[pulse.id]
    return pulse.model_copy(update=update) if update else pulse


def _simulate(
    truth: QubitTruth,
    sequence: PulseSequence,
    acquisition: Any,
    configs: dict[str, Config],
    overrides: _Overrides,
) -> tuple[float, float, float]:
    """Return the excited population at readout, and the probe frequency and amplitude.

    Each channel plays its items one after another from time zero, as in Qibolab.
    """
    q = truth.qubit
    drive_channel, probe_channel, acquisition_channel = (
        f"{q}/drive",
        f"{q}/probe",
        f"{q}/acquisition",
    )
    drive_items: list[tuple[float, Any]] = []
    elapsed = 0.0
    for channel, item in sequence:
        if channel != drive_channel:
            continue
        played = _pulse_with(item, overrides)
        drive_items.append((elapsed, played))
        elapsed += float(played.duration)

    readout_start = 0.0
    for channel, item in sequence:
        if channel != acquisition_channel:
            continue
        if item.id == acquisition.id:
            break
        readout_start += float(_pulse_with(item, overrides).duration)

    state = GROUND
    clock = 0.0
    drive_frequency = _frequency(configs, overrides, drive_channel)
    for start, item in drive_items:
        if start >= readout_start or not isinstance(item, Pulse):
            continue
        state = relax(state, truth, start - clock)
        duration = float(item.duration)
        state = drive(
            state,
            truth,
            area_ns=float(np.sum(item.i(SAMPLING_RATE))) / SAMPLING_RATE,
            duration_ns=duration,
            drive_frequency=drive_frequency,
            phase=float(item.relative_phase),
            rectangular=item.envelope.kind == "rectangular",
        )
        clock = start + duration
    state = relax(state, truth, readout_start - clock)

    if isinstance(acquisition, Readout):
        probe = _pulse_with(acquisition.probe, overrides)
        amplitude = float(probe.amplitude)
    else:
        probes = [item for channel, item in sequence if channel == probe_channel]
        amplitude = float(_pulse_with(probes[-1], overrides).amplitude) if probes else 0.0
    return excited_population(state), _frequency(configs, overrides, probe_channel), amplitude


def _native_pulse(amplitude: float) -> dict[str, Any]:
    return {
        "kind": "pulse",
        "duration": REFERENCE_DURATION_NS,
        "amplitude": amplitude,
        "envelope": dict(REFERENCE_ENVELOPE),
        "relative_phase": 0.0,
    }


def _parameters(truths: dict[int, QubitTruth]) -> Parameters:
    configs: dict[str, dict[str, Any]] = {}
    natives: dict[str, dict[str, Any]] = {}
    for q, truth in truths.items():
        configs |= {
            f"{q}/drive": {"kind": "iq", "frequency": truth.initial_drive_frequency},
            f"{q}/probe": {"kind": "iq", "frequency": truth.initial_probe_frequency},
            f"{q}/acquisition": {"kind": "acquisition", "delay": 0.0, "smearing": 0.0},
            f"{q}/flux": {"kind": "dc", "offset": 0.0},
        }
        readout = {
            "kind": "readout",
            "acquisition": {"kind": "acquisition", "duration": READOUT_DURATION_NS},
            "probe": {
                "kind": "pulse",
                "duration": READOUT_DURATION_NS,
                "amplitude": READOUT_AMPLITUDE,
                "envelope": {"kind": "rectangular"},
                "relative_phase": 0.0,
            },
        }
        natives[str(q)] = {
            "RX": [[f"{q}/drive", _native_pulse(INITIAL_RX_AMPLITUDE)]],
            "RX90": [[f"{q}/drive", _native_pulse(INITIAL_RX_AMPLITUDE / 2)]],
            "MZ": [[f"{q}/acquisition", readout]],
        }
    return Parameters.model_validate(
        {
            "settings": {"nshots": 1024, "relaxation_time": 0},
            "configs": configs,
            "native_gates": {"single_qubit": natives},
        }
    )


def emulator_truths(nqubits: int = DEFAULT_NQUBITS) -> dict[int, QubitTruth]:
    """Return the hidden parameters of the emulator's qubits."""
    area = reference_area_ns()
    return {q: ground_truth(q, area) for q in range(nqubits)}


def create_emulator_platform(nqubits: int = DEFAULT_NQUBITS) -> Platform:
    """Build the built-in emulator platform with qubits ``0`` to ``nqubits - 1``."""
    truths = emulator_truths(nqubits)
    qubits: dict[int | str, Qubit] = {q: Qubit.default(q) for q in truths}
    channels: dict[str, Any] = {}
    for q in truths:
        channels |= {
            f"{q}/probe": IqChannel(mixer=None, lo=None),
            f"{q}/acquisition": AcquisitionChannel(probe=f"{q}/probe"),
            f"{q}/drive": IqChannel(mixer=None, lo=None),
            f"{q}/flux": DcChannel(),
        }
    controller = PhysicsEmulator(channels=channels, truths=truths)
    return Platform(
        name=PLATFORM_NAME,
        parameters=_parameters(truths),
        instruments={PLATFORM_NAME: controller},
        qubits=qubits,
    )


__all__ = [
    "DEFAULT_NQUBITS",
    "PLATFORM_NAME",
    "PhysicsEmulator",
    "create_emulator_platform",
    "emulator_truths",
    "reference_area_ns",
]
