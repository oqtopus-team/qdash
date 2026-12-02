"""Qubex-compatible ``FakeExperiment`` assembled from domain mixins."""

from __future__ import annotations

import json
import random
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

from qdash.common.fake_device import (
    FAKE_CONTROL_AMPLITUDE,
    FAKE_QUBIT_ANHARMONICITIES,
    FAKE_QUBIT_FREQUENCIES,
    FAKE_READOUT_AMPLITUDE,
    FAKE_READOUT_FREQUENCIES,
    fake_device_value,
)

from .benchmarking import _BenchmarkingMixin
from .calibration import _PulseCalibrationMixin
from .characterization import _CharacterizationMixin
from .labels import _label_to_qid, _qid_to_label
from .measurement import _MeasurementMixin
from .qxsim import (
    build_qxsimulator_system,
    filter_pulse_schedule_for_simulation,
    materialize_pulse_schedule_for_simulation,
)
from .results import _FakeCalibNote, _FakeControlParams, _FallbackExperimentResult, _FallbackResult
from .two_qubit import _TwoQubitMixin

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping


@dataclass
class FakeExperiment(
    _PulseCalibrationMixin,
    _TwoQubitMixin,
    _MeasurementMixin,
    _BenchmarkingMixin,
    _CharacterizationMixin,
):
    """Small simulation fixture with QUBEX-like calibration metadata."""

    name: str = "fake-qubex-two-qubit-system"
    device_id: str = "fake-qubex-two-qubit-system"
    qubit_labels: tuple[str, ...] = ("Q00", "Q01", "Q02", "Q03")
    qubit_frequencies: tuple[float, ...] = FAKE_QUBIT_FREQUENCIES
    qubit_anharmonicities: tuple[float, ...] = FAKE_QUBIT_ANHARMONICITIES
    readout_frequencies: tuple[float, ...] = FAKE_READOUT_FREQUENCIES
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
        name: str = "fake-qubex-two-qubit-system",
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
        # Without explicit values each qubit takes the shared fake device's parameters for its
        # physical number, so a session on any subset of qubits simulates the same device.
        self.qubit_frequencies = self._device_float_tuple(
            qubit_frequencies, FAKE_QUBIT_FREQUENCIES, labels
        )
        self.qubit_anharmonicities = self._device_float_tuple(
            qubit_anharmonicities, FAKE_QUBIT_ANHARMONICITIES, labels
        )
        self.readout_frequencies = self._device_float_tuple(
            readout_frequencies, FAKE_READOUT_FREQUENCIES, labels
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
            readout_amplitude=dict.fromkeys(labels, FAKE_READOUT_AMPLITUDE),
            control_amplitude=dict.fromkeys(labels, self.CONTROL_AMPLITUDE_SCALE),
        )
        self._control_params = _FakeControlParams(self)
        self._calib_note = _FakeCalibNote()
        self._rabi_params = {}
        self._connected = False
        self._clifford_generator = None
        self.is_fake_qubex = True

    def __getattr__(self, name: str) -> Any:
        """Expose explicit placeholders for Experiment APIs not emulated locally."""
        if name in _UNSUPPORTED_EXPERIMENT_METHODS:
            return self._unsupported_method(name)
        raise AttributeError(name)

    def _unsupported_method(self, name: str) -> Any:
        def method(*_: Any, **__: Any) -> Any:
            raise NotImplementedError(
                f"FakeExperiment.{name} is part of the hardware Experiment API "
                "and is not implemented by the local emulator."
            )

        return method

    @property
    def ctx(self) -> FakeExperiment:
        """Return a context-like object for facade compatibility."""
        return self

    def run(self, task: Any) -> Any:
        """Run an ExperimentTask-like object against this fake experiment."""
        if callable(task):
            return task(self)
        run = getattr(task, "run", None)
        if callable(run):
            return run(self)
        raise TypeError("task must be callable or expose run(experiment).")

    def print_environment(self, verbose: bool | None = None) -> None:
        """Print a compact fake environment summary."""
        print(f"FakeExperiment(name={self.name!r}, qubits={list(self.qubit_labels)!r})")  # noqa: T201  # mirrors the qubex print_* console API
        if verbose:
            print(f"model={self.model()!r}")  # noqa: T201  # mirrors the qubex print_* console API

    def print_boxes(self) -> None:
        """Print the fake box inventory."""
        print("FakeExperiment has no hardware boxes.")  # noqa: T201  # mirrors the qubex print_* console API

    def get_control_box_for_qubit(self, qubit_label: str) -> Any:
        del qubit_label
        return SimpleNamespace(traits=SimpleNamespace(ctrl_ssb="U"))

    def get_readout_box_for_qubit(self, qubit_label: str) -> Any:
        del qubit_label
        return SimpleNamespace(traits=SimpleNamespace(readout_ssb="U", readout_cnco_center=7.0e9))

    @contextmanager
    def modified_backend_settings(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield self

    @contextmanager
    def no_output(self, *args: Any, **kwargs: Any) -> Any:
        """qubex's ``exp.ctx.util.no_output()``; the simulator prints nothing to silence."""
        del args, kwargs
        yield

    @property
    def session_service(self) -> FakeExperiment:
        return self

    @property
    def measurement_service(self) -> FakeExperiment:
        return self

    @property
    def calibration_service(self) -> FakeExperiment:
        return self

    @property
    def characterization_service(self) -> FakeExperiment:
        return self

    @property
    def benchmarking_service(self) -> FakeExperiment:
        return self

    @property
    def optimization_service(self) -> FakeExperiment:
        return self

    @property
    def tool(self) -> FakeExperiment:
        return self

    @property
    def util(self) -> FakeExperiment:
        return self

    def discretize_time_range(self, values: Any, sampling_period: float | None = None) -> Any:
        import numpy as np

        array = np.asarray(values, dtype=float)
        if sampling_period is None or sampling_period <= 0:
            return array
        return np.unique(np.round(array / sampling_period) * sampling_period)

    def resolve_sampling_period(self, sampling_period: float | None = None) -> float:
        return float(sampling_period or self.dt * 1e9)

    def split_frequency_range(self, values: Any, chunk_size: int | None = None) -> list[Any]:
        import numpy as np

        array = np.asarray(values, dtype=float)
        if chunk_size is None or chunk_size <= 0:
            return [array]
        return [array[index : index + chunk_size] for index in range(0, len(array), chunk_size)]

    @property
    def measurement(self) -> FakeExperiment:
        return self

    @property
    def system_manager(self) -> FakeExperiment:
        return self

    @property
    def config_loader(self) -> FakeExperiment:
        return self

    @property
    def experiment_system(self) -> FakeExperiment:
        return self

    @property
    def quantum_system(self) -> Any:
        return self

    @property
    def control_params(self) -> _FakeControlParams:
        return self._control_params

    @property
    def control_system(self) -> FakeExperiment:
        return self

    @property
    def device_controller(self) -> FakeExperiment:
        return self

    @property
    def backend_controller(self) -> FakeExperiment:
        return self

    @property
    def params(self) -> Any:
        return self._params

    @property
    def chip(self) -> Any:
        return SimpleNamespace(id=self.device_id, label=self.device_id)

    @property
    def chip_id(self) -> str:
        return self.device_id

    @property
    def resonator_labels(self) -> list[str]:
        return [self.resolve_read_label(label) for label in self.qubit_labels]

    @property
    def mux_labels(self) -> list[str]:
        return list(self._mux_labels)

    @property
    def qubits(self) -> dict[str, Any]:
        return {label: self.get_target(label) for label in self.qubit_labels}

    @property
    def resonators(self) -> dict[str, Any]:
        return {label: self.get_target(label) for label in self.resonator_labels}

    @property
    def targets(self) -> dict[str, Any]:
        return self.available_targets

    @property
    def available_targets(self) -> dict[str, Any]:
        labels = list(self.qubit_labels) + self.resonator_labels + self.cr_labels
        return {label: self.get_target(label) for label in labels}

    @property
    def ge_targets(self) -> dict[str, Any]:
        return self.qubits

    @property
    def ef_targets(self) -> dict[str, Any]:
        return {}

    @property
    def cr_targets(self) -> dict[str, Any]:
        return {label: self.get_target(label) for label in self.cr_labels}

    @property
    def cr_labels(self) -> list[str]:
        return [f"{control}-{target}" for control, target in self.cr_pairs]

    @property
    def cr_pairs(self) -> list[tuple[str, str]]:
        if len(self.qubit_labels) < 2:
            return []
        return [(self.qubit_labels[0], self.qubit_labels[1])]

    @property
    def edge_pairs(self) -> list[tuple[str, str]]:
        return self.cr_pairs

    @property
    def edge_labels(self) -> list[str]:
        return self.cr_labels

    @property
    def boxes(self) -> dict[str, Any]:
        return {}

    @property
    def box_ids(self) -> list[str]:
        return []

    @property
    def calib_note(self) -> _FakeCalibNote:
        return self._calib_note

    @property
    def note(self) -> dict[str, Any]:
        return {}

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

    def model(self) -> dict[str, Any]:
        """Build the internal emulator model used by qxsimulator adapters."""
        qubits = [
            self._qubit_topology(index, label) for index, label in enumerate(self.qubit_labels)
        ]
        topology: dict[str, Any] = {
            "name": self.name,
            "device_id": self.device_id,
            "qubits": qubits,
            "couplings": [self._coupling_topology()] if len(self.qubit_labels) >= 2 else [],
        }
        if self.calibrated_at is not None:
            topology["calibrated_at"] = self.calibrated_at
        if self.metadata:
            topology["metadata"] = dict(self.metadata)
        return topology

    def write_model(
        self,
        path: str | Path,
    ) -> Path:
        """Write the internal emulator model as JSON."""
        output_path = Path(path)
        topology = self.model()
        output_path.write_text(
            json.dumps(topology, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return output_path

    def load_property(self, property_name: str) -> dict[str, Any]:
        """Load an in-memory fake property table."""
        return dict(self.properties.get(property_name, {}))

    def save_property(
        self,
        property_name: str,
        data: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Save an in-memory fake property table."""
        self.properties[property_name] = dict(data or kwargs)

    def load_calib_note(self, path: Path | str | None = None) -> None:
        """Accept calib-note reload calls for facade compatibility."""
        if path is not None:
            self.metadata["calib_note_path"] = str(path)

    def get_qubit_label(self, index: int) -> str:
        physical_label = _qid_to_label(index, 10)
        if physical_label in self.qubit_labels:
            return physical_label
        if 0 <= index < len(self.qubit_labels):
            return self.qubit_labels[index]
        return physical_label

    def get_qubit(self, target: str) -> Any:
        label = self._ge_label(target)
        index = self.qubit_labels.index(label)
        return SimpleNamespace(
            label=label,
            frequency=self.qubit_frequencies[index],
            anharmonicity=self.qubit_anharmonicities[index],
        )

    def get_resonator_label(self, index: int) -> str:
        return self.resolve_read_label(self.get_qubit_label(index))

    def get_cr_label(
        self,
        control_qubit: str | int,
        target_qubit: str | int,
    ) -> str:
        control = (
            self.get_qubit_label(control_qubit)
            if isinstance(control_qubit, int)
            else str(control_qubit)
        )
        target = (
            self.get_qubit_label(target_qubit)
            if isinstance(target_qubit, int)
            else str(target_qubit)
        )
        return f"{control}-{target}"

    def get_cr_pairs(
        self,
        qubits: Collection[str] | str | None = None,
        *,
        directed: bool | None = True,
    ) -> list[tuple[str, str]]:
        pairs = list(self.cr_pairs)
        if not directed:
            pairs = pairs + [(target, control) for control, target in pairs]
        if qubits is None:
            return pairs
        selected = set(self._target_labels(qubits))
        return [pair for pair in pairs if pair[0] in selected or pair[1] in selected]

    def get_cr_labels(
        self,
        qubits: Collection[str] | str | None = None,
        *,
        directed: bool | None = True,
    ) -> list[str]:
        return [
            self.get_cr_label(control, target)
            for control, target in self.get_cr_pairs(qubits, directed=directed)
        ]

    def get_edge_pairs(self, qubits: Collection[str] | str | None = None) -> list[tuple[str, str]]:
        return self.get_cr_pairs(qubits, directed=False)

    def get_edge_labels(self, qubits: Collection[str] | str | None = None) -> list[str]:
        return [
            self.get_cr_label(control, target) for control, target in self.get_edge_pairs(qubits)
        ]

    def cr_pair(self, cr_label: str) -> tuple[str, str]:
        control, target = cr_label.split("-", 1)
        return control, target

    def get_rabi_param(self, target: str, transition: str | None = None) -> Any:
        label = self._resolve_rabi_label(target, transition=transition)
        return self._rabi_params.get(label)

    def store_rabi_params(self, params: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        values = dict(params or kwargs)
        self._rabi_params.update(values)
        self.properties["rabi_params"] = dict(self._rabi_params)

    def get_spectators(self, targets: Collection[str] | str | None = None) -> list[str]:
        selected = set(self._target_labels(targets)) if targets is not None else set()
        return [label for label in self.qubit_labels if label not in selected]

    def get_confusion_matrix(self, target: str) -> Any:
        import numpy as np

        error = self.readout_assignment_errors.get(target, self.readout_assignment_error) or 0.0
        half = error / 2.0
        return np.array([[1.0 - half, half], [half, 1.0 - half]], dtype=float)

    def get_inverse_confusion_matrix(self, target: str) -> Any:
        import numpy as np

        return np.linalg.inv(self.get_confusion_matrix(target))

    def is_connected(self) -> bool:
        return self._connected

    def connect(self, *args: Any, **kwargs: Any) -> FakeExperiment:
        self._connected = True
        return self

    def disconnect(self) -> None:
        self._connected = False

    def check_status(self) -> None:
        return None

    def linkup(self, *args: Any, **kwargs: Any) -> None:
        self._connected = True

    def resync_clocks(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def configure(self, *args: Any, **kwargs: Any) -> None:
        self._connected = True

    def reload(self) -> None:
        return None

    def reset_awg_and_capunits(self, *args: Any, **kwargs: Any) -> None:
        return None

    def register_custom_target(self, label: str, target: Any | None = None, **kwargs: Any) -> Any:
        resolved = target or SimpleNamespace(label=label, **kwargs)
        self.properties.setdefault("custom_targets", {})[label] = resolved
        return resolved

    @contextmanager
    def modified_frequencies(self, *args: Any, **kwargs: Any) -> Any:
        yield self

    def save_calib_note(self, path: Path | str | None = None) -> None:
        if path is not None:
            Path(path).write_text(json.dumps(self.model(), indent=2) + "\n", encoding="utf-8")

    def save_defaults(self) -> None:
        return None

    def clear_defaults(self) -> None:
        self.properties.clear()

    def delete_defaults(self) -> None:
        self.clear_defaults()

    def load_record(self, path: Path | str) -> Any:
        return json.loads(Path(path).read_text(encoding="utf-8"))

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
    CONTROL_AMPLITUDE_SCALE: ClassVar[float] = FAKE_CONTROL_AMPLITUDE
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

    def resolve_read_label(self, target: str, allow_legacy: bool = False) -> str:
        return f"R{target}"

    def resolve_ef_label(self, target: str, allow_legacy: bool = False) -> str:
        """Return the EF-transition label of a qubit, as qubex's ``ctx.resolve_ef_label`` does."""
        del allow_legacy
        return f"{self._ge_label(target)}/ef"

    def get_target(self, label: str) -> Any:
        from types import SimpleNamespace

        if label in self.qubit_labels:
            index = self.qubit_labels.index(label)
            return SimpleNamespace(
                label=label,
                frequency=self.qubit_frequencies[index],
                object=SimpleNamespace(label=label),
            )
        if "-" in label:
            control, target = label.split("-", 1)
            target_index = self.qubit_labels.index(target)
            return SimpleNamespace(
                label=label,
                frequency=self.qubit_frequencies[target_index],
                object=SimpleNamespace(label=control),
            )
        if label.startswith("R") and label[1:] in self.qubit_labels:
            index = self.qubit_labels.index(label[1:])
            return SimpleNamespace(
                label=label,
                frequency=self.readout_frequencies[index],
                object=SimpleNamespace(label=label),
            )
        raise ValueError(label)

    def _qubit_topology(self, index: int, label: str) -> dict[str, Any]:
        t1, t2 = self._qubit_lifetime(index)
        x, y = self.positions[index]
        qubit = {
            "id": index,
            "physical_id": _label_to_qid(label),
            "label": label,
            "position": {"x": x, "y": y},
            "frequency": self.qubit_frequencies[index],
            "anharmonicity": self.qubit_anharmonicities[index],
            "readout_frequency": self.readout_frequencies[index],
            "mux": self._qubit_muxes.get(label),
            "qubit_lifetime": {"t1": t1, "t2": t2},
            "gate_duration": {
                "rz": 0,
                "sx": self.hpi_duration,
                "sxdg": self.hpi_duration,
                "x": self.pi_duration,
                "y": self.pi_duration,
                "measure": self.readout_duration,
            },
        }
        if self.single_qubit_fidelity is not None:
            qubit["fidelity"] = self.single_qubit_fidelity
        readout_assignment_error = self.readout_assignment_errors.get(
            label,
            self.readout_assignment_error,
        )
        if readout_assignment_error is not None:
            qubit["meas_error"] = {
                "prob_meas1_prep0": readout_assignment_error / 2,
                "prob_meas0_prep1": readout_assignment_error / 2,
                "readout_assignment_error": readout_assignment_error,
            }
        return qubit

    def _coupling_topology(self) -> dict[str, Any]:
        gate_duration = {}
        if self.rzx90_duration is not None:
            gate_duration["rzx90"] = self.rzx90_duration
        if self.cx_duration is not None:
            gate_duration["cx"] = self.cx_duration
        coupling = {
            "control": 0,
            "target": 1,
            "coupling_strength_mhz": self.coupling_strength * 1000.0,
        }
        if self.two_qubit_fidelity is not None:
            coupling["fidelity"] = self.two_qubit_fidelity
        if gate_duration:
            coupling["gate_duration"] = gate_duration
        return coupling

    def _target_labels(self, targets: Collection[str | int] | str | int | None) -> list[str]:
        if targets is None:
            return list(self.qubit_labels)
        if isinstance(targets, int):
            return [_qid_to_label(targets, 10)]
        if isinstance(targets, str):
            return list(self._normalize_qubit_labels([targets]) or (targets,))
        return list(self._normalize_qubit_labels(targets) or ())

    @staticmethod
    def _normalize_qubit_labels(
        values: Collection[str | int] | None,
    ) -> tuple[str, ...] | None:
        if values is None:
            return None
        labels = []
        for value in values:
            if isinstance(value, int):
                labels.append(_qid_to_label(value, 10))
            else:
                text = str(value)
                labels.append(_qid_to_label(int(text), 10) if text.isdigit() else text)
        return tuple(labels)

    @staticmethod
    def _normalize_mux_labels(
        values: Collection[str | int] | None,
    ) -> tuple[str, ...]:
        if values is None:
            return ()
        labels = []
        for value in values:
            if isinstance(value, int):
                labels.append(f"M{value:02}")
                continue
            text = str(value)
            labels.append(f"M{int(text):02}" if text.isdigit() else text)
        return tuple(labels)

    @classmethod
    def _qubit_labels_from_muxes(
        cls,
        muxes: Collection[str | int] | None,
    ) -> tuple[str, ...] | None:
        mux_labels = cls._normalize_mux_labels(muxes)
        if not mux_labels:
            return None
        labels = []
        for mux_label in mux_labels:
            digits = "".join(character for character in mux_label if character.isdigit())
            if not digits:
                continue
            mux_index = int(digits)
            labels.extend([_qid_to_label(2 * mux_index, 10), _qid_to_label(2 * mux_index + 1, 10)])
        return tuple(dict.fromkeys(labels)) or None

    @classmethod
    def _infer_mux_labels(cls, qubits: Collection[str]) -> tuple[str, ...]:
        mux_indices = []
        for qubit in qubits:
            digits = "".join(character for character in str(qubit) if character.isdigit())
            if digits:
                mux_indices.append(int(digits) // 2)
        return tuple(f"M{index:02}" for index in dict.fromkeys(mux_indices))

    @classmethod
    def _assign_qubit_muxes(
        cls,
        qubits: Collection[str],
        muxes: Collection[str],
    ) -> dict[str, str]:
        inferred = cls._infer_mux_labels(qubits)
        mux_labels = tuple(muxes) or inferred
        return {
            qubit: (
                mux_labels[index // 2] if index // 2 < len(mux_labels) else inferred[index // 2]
            )
            for index, qubit in enumerate(qubits)
            if inferred
        }

    @classmethod
    def _device_float_tuple(
        cls,
        values: Collection[float] | None,
        device: tuple[float, ...],
        labels: Collection[str],
    ) -> tuple[float, ...]:
        """Explicit ``values`` padded to ``labels``, or the device's value of each label."""
        if values:
            return cls._pad_float_tuple(values, device, len(labels))
        physical = []
        for position, label in enumerate(labels):
            try:
                physical.append(_label_to_qid(label))
            except ValueError:
                physical.append(position)
        return tuple(fake_device_value(device, qubit) for qubit in physical)

    @staticmethod
    def _pad_float_tuple(
        values: Collection[float] | None,
        defaults: tuple[float, ...],
        size: int,
    ) -> tuple[float, ...]:
        source = tuple(float(value) for value in (values or defaults))
        if len(source) >= size:
            return source[:size]
        return source + tuple(source[-1] for _ in range(size - len(source)))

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

    def _resolve_rabi_label(self, label: str, transition: str | None = None) -> str:
        text = str(label)
        if transition == "ef" and not self._is_ef_label(text):
            return f"{text}/ef"
        if transition == "ge" and self._is_ef_label(text):
            return self._ge_label(text)
        return text

    @staticmethod
    def _is_ef_label(label: str) -> bool:
        return label.endswith(("/ef", ".ef")) or label.startswith("EF")

    @staticmethod
    def _ge_label(label: str) -> str:
        if label.endswith("/ef"):
            return label[:-3]
        if label.endswith(".ef"):
            return label[:-3]
        if label.startswith("EF"):
            return "Q" + label[2:]
        return label

    def _qubit_lifetime(self, index: int) -> tuple[float, float]:
        if self.qubit_lifetimes is not None:
            return self.qubit_lifetimes[index]
        t1_base, t2_base = self.qubit_lifetime
        qid_jitter = ((index % 5) - 2) * 0.03
        t1 = float(t1_base) * (1.0 + qid_jitter + random.uniform(-0.04, 0.04))  # noqa: S311
        t2 = float(t2_base) * (0.88 - qid_jitter * 0.5 + random.uniform(-0.04, 0.04))  # noqa: S311
        return (t1, t2)

    def _qx_system(self, *, include_decoherence: bool = True) -> Any:
        return build_qxsimulator_system(
            self.model(),
            qubit_dimension=3,
            include_decoherence=include_decoherence,
        )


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
    "FakeExperiment",
    "build_qxsimulator_system",
    "filter_pulse_schedule_for_simulation",
    "materialize_pulse_schedule_for_simulation",
]
