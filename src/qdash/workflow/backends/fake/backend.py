from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from typing_extensions import override

from qdash.backends.qubex.paths import qubex_wiring_path
from qdash.datamodel.task import TaskTypes
from qdash.workflow.backends.base import BaseBackend
from qdash.workflow.backends.fake.faults import raise_validation_fault
from qdash.workflow.backends.qubex.configuration_mode import (
    env_configuration_mode,
    session_configuration_mode,
)
from qdash.workflow.backends.qubex.params_updater import QubexParamsUpdater
from qdash.workflow.backends.qubex.paths import get_qubex_paths


class FakeBackend(BaseBackend):
    """Backend management for QUBEX-compatible fake experiments."""

    name: str = "fake"
    # Qubex tasks routed to the fake backend persist their outputs like fake tasks.
    supported_task_backends: ClassVar[tuple[str, ...]] = ("qubex", "fake")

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
        """Initialize the Fake backend with a configuration dictionary."""
        self._config = config
        self._exp: Any | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """Return the configuration dictionary for the Fake backend."""
        return self._config

    @override
    def version(self) -> str:
        """Return the version of the Fake backend."""
        return "fake-qubex"

    @override
    def connect(self) -> None:
        if self._exp is not None:
            return

        from qdash.workflow.backends.fake.fake_qubex import FakeExperiment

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
        self._exp = FakeExperiment(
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
        """Release the fake Experiment if it was created."""
        if self._exp is not None:
            self._exp.disconnect()
            self._exp = None

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether a fake Experiment has been created and connected."""
        return self._exp is not None

    @override
    def get_instance(self) -> Any:
        if self._exp is None:
            self.connect()
        if self._exp is None:
            msg = "Backend instance is not initialized. Please call connect() first."
            raise RuntimeError(msg)
        return self._exp
