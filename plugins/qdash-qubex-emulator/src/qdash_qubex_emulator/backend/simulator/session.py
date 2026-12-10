"""Session, service-facade, and hardware-control stubs for ``QubexEmulatorExperiment``."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .results import _EmulatedCalibNote, _EmulatedControlParams
    from .simulation import QubexEmulatorExperiment


class _SessionMixin:
    """Session, service-facade, and hardware-control stubs."""

    @property
    def ctx(self) -> QubexEmulatorExperiment:
        """Return a context-like object for facade compatibility."""
        return self

    def run(self, task: Any) -> Any:
        """Run an ExperimentTask-like object against this emulated experiment."""
        if callable(task):
            return task(self)
        run = getattr(task, "run", None)
        if callable(run):
            return run(self)
        raise TypeError("task must be callable or expose run(experiment).")

    def print_environment(self, verbose: bool | None = None) -> None:
        """Print a compact emulator environment summary."""
        print(f"QubexEmulatorExperiment(name={self.name!r}, qubits={list(self.qubit_labels)!r})")  # noqa: T201  # mirrors the qubex print_* console API
        if verbose:
            print(f"model={self.model()!r}")  # noqa: T201  # mirrors the qubex print_* console API

    def print_boxes(self) -> None:
        """Print the emulator box inventory."""
        print("QubexEmulatorExperiment has no hardware boxes.")  # noqa: T201  # mirrors the qubex print_* console API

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
    def session_service(self) -> QubexEmulatorExperiment:
        return self

    @property
    def measurement_service(self) -> QubexEmulatorExperiment:
        return self

    @property
    def calibration_service(self) -> QubexEmulatorExperiment:
        return self

    @property
    def characterization_service(self) -> QubexEmulatorExperiment:
        return self

    @property
    def benchmarking_service(self) -> QubexEmulatorExperiment:
        return self

    @property
    def optimization_service(self) -> QubexEmulatorExperiment:
        return self

    @property
    def tool(self) -> QubexEmulatorExperiment:
        return self

    @property
    def util(self) -> QubexEmulatorExperiment:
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
    def measurement(self) -> QubexEmulatorExperiment:
        return self

    @property
    def system_manager(self) -> QubexEmulatorExperiment:
        return self

    @property
    def config_loader(self) -> QubexEmulatorExperiment:
        return self

    @property
    def experiment_system(self) -> QubexEmulatorExperiment:
        return self

    @property
    def quantum_system(self) -> Any:
        return self

    @property
    def control_params(self) -> _EmulatedControlParams:
        return self._control_params

    @property
    def control_system(self) -> QubexEmulatorExperiment:
        return self

    @property
    def device_controller(self) -> QubexEmulatorExperiment:
        return self

    @property
    def backend_controller(self) -> QubexEmulatorExperiment:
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
    def boxes(self) -> dict[str, Any]:
        return {}

    @property
    def box_ids(self) -> list[str]:
        return []

    @property
    def calib_note(self) -> _EmulatedCalibNote:
        return self._calib_note

    @property
    def note(self) -> dict[str, Any]:
        return {}

    def load_property(self, property_name: str) -> dict[str, Any]:
        """Load an in-memory emulated property table."""
        return dict(self.properties.get(property_name, {}))

    def save_property(
        self,
        property_name: str,
        data: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Save an in-memory emulated property table."""
        self.properties[property_name] = dict(data or kwargs)

    def load_calib_note(self, path: Path | str | None = None) -> None:
        """Accept calib-note reload calls for facade compatibility."""
        if path is not None:
            self.metadata["calib_note_path"] = str(path)

    def is_connected(self) -> bool:
        return self._connected

    def connect(self, *args: Any, **kwargs: Any) -> QubexEmulatorExperiment:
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
