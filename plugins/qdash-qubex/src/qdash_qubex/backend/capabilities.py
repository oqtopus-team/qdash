"""The opt-in capabilities the Qubex backend offers QDash."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from typing_extensions import override

from qdash.plugin_sdk import (
    CalibrationNoteCapability,
    ConfigSyncCapability,
    ParameterExportCapability,
    SessionModeCapability,
    WiringCapability,
)
from qdash_qubex.backend.configuration_mode import (
    TASK_CONFIGURATION_MODES,
    env_configuration_mode,
)
from qdash_qubex.config.mux_mapping import check_qubex_mux_mapping
from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import ConfigRepositoryLayout, MuxMappingProtocol
    from qdash_qubex.backend.adapter import QubexBackend
    from qdash_qubex.backend.params_updater import QubexParamsUpdater


@dataclass(frozen=True)
class QubexWiring(WiringCapability):
    """Qubex drives MUX ``i // 4``, slot ``i % 4``, and reads the chip's ``wiring.yaml``."""

    requires_mux_mapping: bool = True

    @override
    def validate_mux_mapping(self, mapping: MuxMappingProtocol) -> None:
        """Reject a MUX layout that Qubex would drive differently than QDash schedules."""
        check_qubex_mux_mapping(mapping)

    @override
    def wiring_config_path(self, chip_id: str) -> Path:
        """The chip's ``wiring.yaml`` in the Qubex configuration directory."""
        return get_qubex_paths().wiring_yaml(chip_id)

    @override
    def resource_wiring_path(self, chip_id: str) -> Path:
        """The chip's ``wiring.yaml`` in the resolved Qubex configuration tree."""
        return qubex_wiring_path(chip_id)


@dataclass(frozen=True)
class QubexSessionMode(SessionModeCapability):
    """Qubex control layouts: a deployment default and per-task requirements."""

    @property
    @override
    def default_mode(self) -> str | None:
        """The layout ``QUBEX_CONFIGURATION_MODE`` sets for the deployment."""
        return env_configuration_mode()

    @override
    def task_mode(self, task_name: str) -> str | None:
        """The chevron checks need the layout that drives their transition."""
        return TASK_CONFIGURATION_MODES.get(task_name)


@dataclass(frozen=True)
class QubexConfigSync(ConfigSyncCapability):
    """The Qubex configuration directory, a checkout of the configuration repository."""

    @property
    @override
    def layout(self) -> ConfigRepositoryLayout:
        """The resolved Qubex configuration directory."""
        return get_qubex_paths()


@dataclass(frozen=True)
class QubexParameterExport(ParameterExportCapability):
    """Accepted outputs are written to the Qubex params directory of a backend.

    Attributes:
        backend: The backend whose parameter files :meth:`create_params_updater` writes.
    """

    backend: QubexBackend

    @override
    def create_params_updater(self, chip_id: str | None = None) -> QubexParamsUpdater:
        """The backend's writer for its real params directory, not the session overlay."""
        return self.backend.create_params_updater(chip_id)


@dataclass(frozen=True)
class QubexCalibrationNotes(CalibrationNoteCapability):
    """The project-scoped master calibration note of a Qubex backend.

    Qubex notes need the project the SDK signature leaves optional; an execution always has
    one, and the ``project_id`` given here reaches the backend unchanged.
    """

    backend: QubexBackend

    @override
    def save_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
    ) -> None:
        """Save the note through :meth:`QubexBackend.save_note`."""
        self.backend.save_note(
            username=username,
            chip_id=chip_id,
            calib_dir=calib_dir,
            execution_id=execution_id,
            task_manager_id=task_manager_id,
            project_id=project_id,  # ty: ignore[invalid-argument-type]
        )

    @override
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
    ) -> None:
        """Publish the note through :meth:`QubexBackend.update_note`."""
        self.backend.update_note(
            username=username,
            chip_id=chip_id,
            calib_dir=calib_dir,
            execution_id=execution_id,
            task_manager_id=task_manager_id,
            project_id=project_id,  # ty: ignore[invalid-argument-type]
            qid=qid,
        )
