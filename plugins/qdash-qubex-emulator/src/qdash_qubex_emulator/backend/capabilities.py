"""The opt-in capabilities the Qubex emulator backend offers QDash.

The emulator reads the same Qubex-compatible files as hardware, but accepts any MUX layout
and never syncs the configuration repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from typing_extensions import override

from qdash.plugin_sdk import (
    BeforeTaskRunHook,
    ConfigPersistenceCapability,
    SessionModeCapability,
    WiringCapability,
)
from qdash_qubex.backend.configuration_mode import env_configuration_mode
from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path
from qdash_qubex_emulator.backend.faults import raise_validation_fault

if TYPE_CHECKING:
    from pathlib import Path

    from qdash_qubex.backend.params_updater import QubexParamsUpdater
    from qdash_qubex_emulator.backend.adapter import QubexEmulatorBackend


@dataclass(frozen=True)
class QubexEmulatorWiring(WiringCapability):
    """The Qubex-compatible ``wiring.yaml``, without a MUX layout requirement."""

    @override
    def wiring_config_path(self, chip_id: str) -> Path:
        """The simulator reads the same Qubex-compatible ``wiring.yaml`` as hardware."""
        return get_qubex_paths().wiring_yaml(chip_id)

    @override
    def resource_wiring_path(self, chip_id: str) -> Path:
        """The same Qubex-compatible ``wiring.yaml`` the Qubex backend locks against."""
        return qubex_wiring_path(chip_id)


@dataclass(frozen=True)
class QubexEmulatorSessionMode(SessionModeCapability):
    """The deployment's Qubex control layout, with no per-task requirement."""

    @property
    @override
    def default_mode(self) -> str | None:
        """The same ``QUBEX_CONFIGURATION_MODE`` default as the Qubex backend."""
        return env_configuration_mode()


@dataclass(frozen=True)
class QubexEmulatorParamsFiles(ConfigPersistenceCapability):
    """Qubex-compatible parameter files the simulator reads; never synced with GitHub.

    Attributes:
        backend: The backend whose parameter files :meth:`create_params_updater` writes;
            ``None`` on the class-level capability.
    """

    supports_sync: bool = False
    backend: QubexEmulatorBackend | None = None

    @override
    def create_params_updater(self, chip_id: str | None = None) -> QubexParamsUpdater | None:
        """The backend's writer for the Qubex-compatible params files the simulator reads."""
        return None if self.backend is None else self.backend.create_params_updater(chip_id)


@dataclass(frozen=True)
class QubexEmulatorValidationFaults(BeforeTaskRunHook):
    """Fail a run when an opt-in validation fault names its chip, qubit, and task.

    Attributes:
        chip_id: The chip the backend's session runs on.
    """

    chip_id: str

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        """Raise the validation fault configured for this chip, ``qid``, and ``task_name``."""
        raise_validation_fault(
            chip_dir=get_qubex_paths().chip_dir(self.chip_id),
            chip_id=self.chip_id,
            task_name=task_name,
            qid=qid,
        )
