from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BaseBackend, TaskTypes
from qdash_qubex.backend.configuration_mode import (
    env_configuration_mode,
    session_configuration_mode,
)
from qdash_qubex.backend.params_updater import QubexParamsUpdater
from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path
from qdash_qubex_emulator.backend.faults import raise_validation_fault


class QubexEmulatorBackend(BaseBackend):
    """Run Qubex calibration tasks against ``QubexEmulatorExperiment``, without hardware."""

    name: str = "qubex_emulator"
    # Qubex tasks routed to this backend persist their outputs like its own tasks.
    supported_task_backends: ClassVar[tuple[str, ...]] = ("qubex", "qubex_emulator")
    sdk_api_version: ClassVar[str | None] = PLUGIN_SDK_API_VERSION

    @override
    @classmethod
    def default_wiring_config_path(cls, chip_id: str) -> Path:
        """The simulator reads the same Qubex-compatible ``wiring.yaml`` as hardware."""
        return get_qubex_paths().wiring_yaml(chip_id)

    @override
    @classmethod
    def resource_wiring_path(cls, chip_id: str) -> Path:
        """The same Qubex-compatible ``wiring.yaml`` the Qubex backend locks against."""
        return qubex_wiring_path(chip_id)

    @override
    @classmethod
    def default_configuration_mode(cls) -> str | None:
        """The same ``QUBEX_CONFIGURATION_MODE`` default as the Qubex backend."""
        return env_configuration_mode()

    def __init__(self, config: Mapping[str, Any]) -> None:
        """Initialize the backend with the session configuration."""
        self._config = config
        self._exp: Any | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """Return the session configuration."""
        return self._config

    @override
    def version(self) -> str:
        """Return the version of the Qubex emulator backend."""
        return "qubex-emulator"

    @override
    def connect(self) -> None:
        if self._exp is not None:
            return

        from qdash_qubex_emulator.backend.simulator import QubexEmulatorExperiment

        if self._config.get("task_type") == TaskTypes.QUBIT:
            qubits = [int(qid) for qid in self._config.get("qids", [])]
        elif self._config.get("task_type") == TaskTypes.COUPLING:
            qubits = sorted(
                {int(q) for qid in self._config.get("qids", []) for q in qid.split("-")}
            )
        else:
            qubits = []

        chip_id = self._config.get("chip_id", "64Q")
        qubex_paths = get_qubex_paths()
        configuration_mode = session_configuration_mode(self._config)
        layout_kwargs: dict[str, Any] = (
            {"configuration_mode": configuration_mode} if configuration_mode is not None else {}
        )
        self._exp = QubexEmulatorExperiment(
            chip_id=chip_id,
            qubits=qubits or None,
            muxes=self._config.get("muxes", None),
            config_dir=self._config.get("config_dir", str(qubex_paths.config_dir(chip_id))),
            params_dir=self._config.get("params_dir", str(qubex_paths.params_dir(chip_id))),
            classifier_dir=self._config.get("classifier_dir", "."),
            readout_duration=self._config.get("readout_duration"),
            calib_note_path=self._config.get("note_path", str(qubex_paths.default_calib_note_path)),
            **layout_kwargs,
        )
        self._exp.connect()

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        """Fail the run when an opt-in validation fault names this chip, qubit, and task."""
        chip_id = self._config.get("chip_id", "64Q")
        raise_validation_fault(
            chip_dir=get_qubex_paths().chip_dir(chip_id),
            chip_id=chip_id,
            task_name=task_name,
            qid=qid,
        )

    @override
    def create_params_updater(self, chip_id: str | None = None) -> QubexParamsUpdater:
        """Write calibrated values to the Qubex-compatible params files the simulator reads."""
        return QubexParamsUpdater(self, chip_id)

    @override
    def disconnect(self) -> None:
        """Release the emulated experiment if it was created."""
        if self._exp is not None:
            self._exp.disconnect()
            self._exp = None

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether an emulated experiment has been created and connected."""
        return self._exp is not None

    @override
    def get_instance(self) -> Any:
        if self._exp is None:
            self.connect()
        if self._exp is None:
            msg = "Backend instance is not initialized. Please call connect() first."
            raise RuntimeError(msg)
        return self._exp
