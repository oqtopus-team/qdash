from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import BackendCapability, BaseBackend, TaskTypes
from qdash_qubex.backend.configuration_mode import session_configuration_mode
from qdash_qubex.backend.params_updater import QubexParamsUpdater
from qdash_qubex.backend.session_options import resolve_readout_duration, session_option
from qdash_qubex.config.paths import get_qubex_paths
from qdash_qubex_emulator.backend.capabilities import (
    QubexEmulatorParamsFiles,
    QubexEmulatorSessionMode,
    QubexEmulatorValidationFaults,
    QubexEmulatorWiring,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import ExecutionConfigProtocol


class QubexEmulatorBackend(BaseBackend):
    """Run Qubex calibration tasks against ``QubexEmulatorExperiment``, without hardware."""

    name: str = "qubex_emulator"
    # Qubex tasks routed to this backend persist their outputs like its own tasks.
    supported_task_backends: ClassVar[tuple[str, ...]] = ("qubex", "qubex_emulator")
    # Capabilities that need no instance; ``get_capabilities`` adds the instance-bound ones.
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (
        QubexEmulatorWiring(),
        QubexEmulatorSessionMode(),
        QubexEmulatorParamsFiles(),
    )

    def __init__(self, config: Mapping[str, Any]) -> None:
        """Initialize the backend with the session configuration."""
        self._config = config
        self._exp: Any | None = None
        # Per-execution paths ``prepare_for_execution`` derives; explicit config keys win.
        self._note_path: str | None = None
        self._classifier_dir: str | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """Return the session configuration."""
        return self._config

    @override
    def version(self) -> str:
        """Return the version of the Qubex emulator backend."""
        return "qubex-emulator"

    @override
    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        """Derive the execution's calibration note path and classifier directory."""
        self._note_path = str(
            Path(config.calib_data_path) / "calib_note" / f"{task_manager_id}.json"
        )
        classifier_dir = session_option(self._config, "classifier_dir")
        if classifier_dir is None:
            classifier_dir = str(Path(config.shared_data_dir) / "classifier")
            self._classifier_dir = classifier_dir
        Path(classifier_dir).mkdir(parents=True, exist_ok=True)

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
            muxes=session_option(self._config, "muxes"),
            config_dir=self._config.get("config_dir", str(qubex_paths.config_dir(chip_id))),
            params_dir=self._config.get("params_dir", str(qubex_paths.params_dir(chip_id))),
            classifier_dir=session_option(self._config, "classifier_dir")
            or self._classifier_dir
            or ".",
            readout_duration=resolve_readout_duration(self._config),
            calib_note_path=session_option(self._config, "note_path")
            or self._note_path
            or str(qubex_paths.default_calib_note_path),
            **layout_kwargs,
        )
        self._exp.connect()

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """The class-level capabilities plus parameter files and fault checks of this session."""
        return (
            QubexEmulatorWiring(),
            QubexEmulatorSessionMode(),
            QubexEmulatorParamsFiles(backend=self),
            QubexEmulatorValidationFaults(chip_id=self._config.get("chip_id", "64Q")),
        )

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
