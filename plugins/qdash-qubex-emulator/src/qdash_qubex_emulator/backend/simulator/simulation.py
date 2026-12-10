"""Qubex-compatible ``QubexEmulatorExperiment`` assembled from domain mixins."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

from qdash_qubex_emulator.device import (
    EMULATOR_CONTROL_AMPLITUDE,
    EMULATOR_QUBIT_ANHARMONICITIES,
    EMULATOR_QUBIT_FREQUENCIES,
    EMULATOR_READOUT_AMPLITUDE,
    EMULATOR_READOUT_FREQUENCIES,
)

from .benchmarking import _BenchmarkingMixin
from .calibration import _PulseCalibrationMixin
from .characterization import _CharacterizationMixin
from .measurement import _MeasurementMixin
from .qxsim import (
    build_qxsimulator_system,
    filter_pulse_schedule_for_simulation,
    materialize_pulse_schedule_for_simulation,
)
from .results import (
    _EmulatedCalibNote,
    _EmulatedControlParams,
    _FallbackExperimentResult,
    _FallbackResult,
)
from .session import _SessionMixin
from .topology import _TopologyMixin
from .two_qubit import _TwoQubitMixin

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping


@dataclass
class QubexEmulatorExperiment(
    _SessionMixin,
    _TopologyMixin,
    _PulseCalibrationMixin,
    _TwoQubitMixin,
    _MeasurementMixin,
    _BenchmarkingMixin,
    _CharacterizationMixin,
):
    """Small simulation fixture with QUBEX-like calibration metadata."""

    name: str = "qubex-emulator-two-qubit-system"
    device_id: str = "qubex-emulator-two-qubit-system"
    qubit_labels: tuple[str, ...] = ("Q00", "Q01", "Q02", "Q03")
    qubit_frequencies: tuple[float, ...] = EMULATOR_QUBIT_FREQUENCIES
    qubit_anharmonicities: tuple[float, ...] = EMULATOR_QUBIT_ANHARMONICITIES
    readout_frequencies: tuple[float, ...] = EMULATOR_READOUT_FREQUENCIES
    coupling_strength: float = 0.005
    qubit_lifetime: tuple[float, float] = (20.0, 20.0)
    qubit_lifetimes: tuple[tuple[float, float], ...] | None = None
    hpi_duration: float = 24.0
    pi_duration: float = 24.0
    readout_duration: float = 1000.0
    rzx90_duration: float | None = None
    cx_duration: float | None = None
    single_qubit_fidelity: float | None = None
    two_qubit_fidelity: float | None = None
    readout_assignment_error: float | None = None
    positions: tuple[tuple[float, float], ...] = (
        (0.0, 0.0),
        (1.0, 0.0),
        (2.0, 0.0),
        (3.0, 0.0),
    )
    calibrated_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    readout_pre_margin: float = 0.0
    readout_post_margin: float = 0.0
    config_path: str = ""
    params_path: str = ""
    property_dir: Path = Path()
    classifier_dir: Path = Path()
    classifier_type: str = "gmm"
    configuration_mode: str = "ge-cr-cr"
    drag_hpi_pulses: dict[str, Any] = field(default_factory=dict, init=False)
    drag_pi_pulses: dict[str, Any] = field(default_factory=dict, init=False)
    ef_hpi_pulses: dict[str, Any] = field(default_factory=dict, init=False)
    ef_pi_pulses: dict[str, Any] = field(default_factory=dict, init=False)
    cr_params: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    cx_frame_params: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    classifiers: dict[str, Any] = field(default_factory=dict, init=False)
    readout_assignment_errors: dict[str, float] = field(default_factory=dict, init=False)
    properties: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    _rabi_params: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _connected: bool = field(default=False, init=False, repr=False)
    _clifford_generator: Any | None = field(default=None, init=False, repr=False)

    def __init__(
        self,
        *,
        chip_id: str | None = None,
        system_id: str | None = None,
        muxes: Collection[str | int] | None = None,
        qubits: Collection[str | int] | None = None,
        exclude_qubits: Collection[str | int] | None = None,
        config_dir: Path | str | None = None,
        params_dir: Path | str | None = None,
        calib_note_path: Path | str | None = None,
        calibration_valid_days: int | None = None,
        drag_hpi_duration: float | None = None,
        drag_pi_duration: float | None = None,
        readout_duration: float | None = None,
        readout_pre_margin: float | None = None,
        readout_post_margin: float | None = None,
        property_dir: Path | str | None = None,
        classifier_dir: Path | str | None = None,
        classifier_type: str | None = None,
        configuration_mode: str | None = None,
        name: str = "qubex-emulator-two-qubit-system",
        device_id: str | None = None,
        qubit_labels: Collection[str] | None = None,
        qubit_frequencies: Collection[float] | None = None,
        qubit_anharmonicities: Collection[float] | None = None,
        readout_frequencies: Collection[float] | None = None,
        coupling_strength: float = 0.005,
        qubit_lifetime: tuple[float, float] = (20.0, 20.0),
        qubit_lifetimes: tuple[tuple[float, float], ...] | None = None,
        hpi_duration: float | None = None,
        pi_duration: float | None = None,
        positions: Collection[tuple[float, float]] | None = None,
        calibrated_at: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        **extra_options: Any,
    ) -> None:
        mux_labels = self._normalize_mux_labels(muxes)
        labels = tuple(
            qubit_labels
            or self._normalize_qubit_labels(qubits)
            or self._qubit_labels_from_muxes(muxes)
            or ("Q00", "Q01", "Q02", "Q03")
        )
        if exclude_qubits is not None:
            excluded = set(self._normalize_qubit_labels(exclude_qubits) or ())
            labels = tuple(label for label in labels if label not in excluded)
        n_qubits = len(labels)

        self.name = name
        self.device_id = device_id or system_id or chip_id or name
        self.qubit_labels = labels
        self._mux_labels = mux_labels or self._infer_mux_labels(labels)
        self._qubit_muxes = self._assign_qubit_muxes(labels, self._mux_labels)
        # Without explicit values each qubit takes the shared emulator device's parameters for its
        # physical number, so a session on any subset of qubits simulates the same device.
        self.qubit_frequencies = self._device_float_tuple(
            qubit_frequencies, EMULATOR_QUBIT_FREQUENCIES, labels
        )
        self.qubit_anharmonicities = self._device_float_tuple(
            qubit_anharmonicities, EMULATOR_QUBIT_ANHARMONICITIES, labels
        )
        self.readout_frequencies = self._device_float_tuple(
            readout_frequencies, EMULATOR_READOUT_FREQUENCIES, labels
        )
        self.coupling_strength = coupling_strength
        self.qubit_lifetime = qubit_lifetime
        self.qubit_lifetimes = qubit_lifetimes
        self.hpi_duration = hpi_duration or drag_hpi_duration or 24.0
        self.pi_duration = pi_duration or drag_pi_duration or 24.0
        self.readout_duration = readout_duration or 1000.0
        self.rzx90_duration = None
        self.cx_duration = None
        self.single_qubit_fidelity = None
        self.two_qubit_fidelity = None
        self.readout_assignment_error = None
        self.positions = tuple(positions or ((float(index), 0.0) for index in range(n_qubits)))
        self.calibrated_at = calibrated_at
        self.metadata = dict(metadata or {})
        self.metadata.update(
            {
                "chip_id": chip_id,
                "system_id": system_id,
                "muxes": list(self._mux_labels),
                "calib_note_path": str(calib_note_path) if calib_note_path is not None else None,
                "calibration_valid_days": calibration_valid_days,
                "extra_options": dict(extra_options),
            }
        )
        self.readout_pre_margin = readout_pre_margin or 0.0
        self.readout_post_margin = readout_post_margin or 0.0
        self.config_path = str(config_dir or "")
        self.params_path = str(params_dir or "")
        self.property_dir = Path(property_dir or ".")
        self.classifier_dir = Path(classifier_dir or ".")
        self.classifier_type = classifier_type or "gmm"
        self.configuration_mode = configuration_mode or "ge-cr-cr"
        self.drag_hpi_pulses = {}
        self.drag_pi_pulses = {}
        self.ef_hpi_pulses = {}
        self.ef_pi_pulses = {}
        self.cr_params = {}
        self.cx_frame_params = {}
        self.classifiers = {}
        self.readout_assignment_errors = {}
        self.properties = {}
        self._params = SimpleNamespace(
            readout_amplitude=dict.fromkeys(labels, EMULATOR_READOUT_AMPLITUDE),
            control_amplitude=dict.fromkeys(labels, self.CONTROL_AMPLITUDE_SCALE),
        )
        self._control_params = _EmulatedControlParams(self)
        self._calib_note = _EmulatedCalibNote()
        self._rabi_params = {}
        self._connected = False
        self._clifford_generator = None
        self.is_qubex_emulator = True

    def __getattr__(self, name: str) -> Any:
        """Expose explicit placeholders for Experiment APIs not emulated locally."""
        if name in _UNSUPPORTED_EXPERIMENT_METHODS:
            return self._unsupported_method(name)
        raise AttributeError(name)

    def _unsupported_method(self, name: str) -> Any:
        def method(*_: Any, **__: Any) -> Any:
            raise NotImplementedError(
                f"QubexEmulatorExperiment.{name} is part of the hardware Experiment API "
                "and is not implemented by the local emulator."
            )

        return method

    @property
    def state_centers(self) -> dict[str, dict[int, complex]]:
        return {label: {0: complex(-1.0, 0.0), 1: complex(1.0, 0.0)} for label in self.qubit_labels}

    @property
    def reference_phases(self) -> dict[str, float]:
        return dict.fromkeys(self.qubit_labels, 0.0)

    @property
    def drag_hpi_duration(self) -> float:
        return self.hpi_duration

    @property
    def drag_pi_duration(self) -> float:
        return self.pi_duration

    @property
    def hpi_pulse(self) -> dict[str, Any]:
        return self.drag_hpi_pulse

    @property
    def pi_pulse(self) -> dict[str, Any]:
        return self.drag_pi_pulse

    @property
    def drag_hpi_pulse(self) -> dict[str, Any]:
        self._ensure_default_drag_pulses(include_hpi=True, include_pi=False)
        return self.drag_hpi_pulses

    @property
    def drag_pi_pulse(self) -> dict[str, Any]:
        self._ensure_default_drag_pulses(include_hpi=False, include_pi=True)
        return self.drag_pi_pulses

    @property
    def ef_hpi_pulse(self) -> dict[str, Any]:
        return self.ef_hpi_pulses

    @property
    def ef_pi_pulse(self) -> dict[str, Any]:
        return self.ef_pi_pulses

    @property
    def cr_pulse(self) -> dict[str, Any]:
        return {
            label: self.zx90(*self.cr_pair(label))
            for label in self.cr_labels
            if label in self.cr_params
        }

    @property
    def rabi_params(self) -> dict[str, Any]:
        return dict(self._rabi_params)

    @property
    def ge_rabi_params(self) -> dict[str, Any]:
        return self.rabi_params

    @property
    def ef_rabi_params(self) -> dict[str, Any]:
        return {key: value for key, value in self._rabi_params.items() if self._is_ef_label(key)}

    def get_rabi_param(self, target: str, transition: str | None = None) -> Any:
        label = self._resolve_rabi_label(target, transition=transition)
        return self._rabi_params.get(label)

    def store_rabi_params(self, params: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        values = dict(params or kwargs)
        self._rabi_params.update(values)
        self.properties["rabi_params"] = dict(self._rabi_params)

    def get_confusion_matrix(self, target: str) -> Any:
        import numpy as np

        error = self.readout_assignment_errors.get(target, self.readout_assignment_error) or 0.0
        half = error / 2.0
        return np.array([[1.0 - half, half], [half, 1.0 - half]], dtype=float)

    def get_inverse_confusion_matrix(self, target: str) -> Any:
        import numpy as np

        return np.linalg.inv(self.get_confusion_matrix(target))

    def validate_rabi_params(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def get_hpi_pulse(self, target: str, *args: Any, **kwargs: Any) -> Any:
        return self.x90(target)

    def get_pi_pulse(self, target: str, *args: Any, **kwargs: Any) -> Any:
        return self.x180(target)

    def get_drag_hpi_pulse(self, target: str, *args: Any, **kwargs: Any) -> Any:
        return self.x90(target)

    def get_drag_pi_pulse(self, target: str, *args: Any, **kwargs: Any) -> Any:
        return self.x180(target)

    def get_pulse_for_state(self, target: str, state: int | str, *args: Any, **kwargs: Any) -> Any:
        return self.x180(target) if str(state) in {"1", "e"} else self.x90(target).scaled(0.0)

    def calc_control_amplitude(
        self,
        target: str,
        rabi_rate: float | None = None,
        *,
        angle: float | None = None,
        **_: Any,
    ) -> float:
        del target
        if rabi_rate is None:
            if angle is not None:
                return float(angle) / self.pi_duration
            rabi_rate = 1.0 / (2.0 * self.pi_duration)
        return float(rabi_rate) * 2.0 * self.pi_duration

    def calc_control_amplitudes(
        self,
        targets: Collection[str] | str | None = None,
        rabi_rate: float | None = None,
        **kwargs: Any,
    ) -> dict[str, float]:
        return {
            target: self.calc_control_amplitude(target, rabi_rate=rabi_rate, **kwargs)
            for target in self._target_labels(targets)
        }

    # Control amplitude that drives a pi rotation in ``pi_duration``; it is also the default
    # control amplitude the simulator reports, so the seeded device is self-consistent.
    CONTROL_AMPLITUDE_SCALE: ClassVar[float] = EMULATOR_CONTROL_AMPLITUDE
    # Decay time of the driven (Rabi) oscillation, shorter than T2 as on hardware.
    RABI_DECAY_NS: ClassVar[float] = 2000.0

    def _default_amplitude(self, target: str) -> float:
        return float(self.control_params.get_control_amplitude(self._ge_label(target)))

    def _noise_rng(self, *parts: Any) -> Any:
        """Deterministic generator per target and experiment, so reruns reproduce a figure."""
        import zlib

        import numpy as np

        key = ":".join(str(part) for part in (self.device_id, *parts))
        return np.random.default_rng(zlib.crc32(key.encode("utf-8")))

    @staticmethod
    def _shot_sigma(shots: int | None) -> float:
        """Standard deviation of a normalised (-1..1) signal from projective readout."""
        n = 1024 if shots is None else max(int(shots), 1)
        return 1.0 / (n**0.5)

    @staticmethod
    def _r_squared(measured: Any, model: Any) -> float:
        import numpy as np

        y = np.asarray(measured, dtype=float)
        f = np.asarray(model, dtype=float)
        ss_tot = float(np.sum((y - np.mean(y)) ** 2))
        if ss_tot <= 0.0:
            return 1.0
        return float(1.0 - np.sum((y - f) ** 2) / ss_tot)

    def calc_rabi_rate(self, target: str, amplitude: float | None = None, **_: Any) -> float:
        if amplitude is None:
            amplitude = self._default_amplitude(target)
        return float(amplitude) / (self.CONTROL_AMPLITUDE_SCALE * 2.0 * self.pi_duration)

    def calc_rabi_rates(
        self,
        targets: Collection[str] | str | None = None,
        amplitude: float | None = None,
        **kwargs: Any,
    ) -> dict[str, float]:
        return {
            target: self.calc_rabi_rate(target, amplitude=amplitude, **kwargs)
            for target in self._target_labels(targets)
        }

    def _result(
        self,
        *,
        data: Any | None = None,
        figure: Any | None = None,
        figures: Mapping[str, Any] | None = None,
    ) -> Any:
        try:
            from qubex.experiment.models.result import Result
        except ImportError:
            return _FallbackResult(data=data, figure=figure, figures=dict(figures or {}))
        return Result(data=data, figure=figure, figures=dict(figures or {}))

    def _sweep_stub(self, name: str, *args: Any, **kwargs: Any) -> Any:
        import numpy as np

        values = kwargs.get("values", np.linspace(0.0, 1.0, 11))
        return self._result(
            data={
                "name": name,
                "values": values,
                "response": np.zeros(len(values), dtype=float),
            }
        )

    def _experiment_result(self, data: Mapping[str, Any], **kwargs: Any) -> Any:
        try:
            from qubex.experiment.models.experiment_result import ExperimentResult
        except ImportError:
            return _FallbackExperimentResult(data=data, **kwargs)
        return ExperimentResult(data=dict(data), **kwargs)


_UNSUPPORTED_EXPERIMENT_METHODS = {
    "create_entangle_sequence",
    "create_ghz_sequence",
    "measure_ghz_state",
    "ghz_state_tomography",
    "create_mqc_sequence",
    "mqc_experiment",
    "fourier_analysis",
    "parity_oscillation",
    "create_1d_cluster_sequence",
    "measure_1d_cluster_state",
    "partial_transpose",
    "create_connected_graphs",
    "create_maximum_graph",
    "create_maximum_1d_chain",
    "create_maximum_spanning_tree",
    "create_maximum_directed_tree",
    "create_cz_rounds",
    "create_graph_sequence",
    "create_measurement_rounds",
    "visualize_graph",
    "measure_graph_state",
    "measure_bell_state_fidelities",
    "measure_bell_states",
    "measure_electrical_delay",
    "scan_resonator_frequencies",
    "resonator_spectroscopy",
    "measure_reflection_coefficient",
    "scan_qubit_frequencies",
    "estimate_control_amplitude",
    "measure_qubit_resonance",
    "qubit_spectroscopy",
    "measure_dispersive_shift",
    "find_optimal_readout_frequency",
    "find_optimal_readout_amplitude",
    "ckp_sequence",
    "ckp_measurement",
    "ckp_experiment",
    # Chevron measurement and analysis live in qubex (contrib chevron_matched_transform),
    # which drives the emulator through sweep_parameter; there is no emulator-side copy.
    "chevron_pattern",
}


__all__ = [
    "QubexEmulatorExperiment",
    "build_qxsimulator_system",
    "filter_pulse_schedule_for_simulation",
    "materialize_pulse_schedule_for_simulation",
]
