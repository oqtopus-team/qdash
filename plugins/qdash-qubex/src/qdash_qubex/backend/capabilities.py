"""The opt-in capabilities the Qubex backend offers QDash."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.plugin_sdk import (
    ConfigSyncCapability,
    DeferredCalibrationNoteCapability,
    ParameterExportCapability,
    SessionModeCapability,
    WiringCapability,
    get_services,
    run_logger,
)
from qdash.plugin_sdk.runtime import repository_subpath
from qdash_qubex.backend.configuration_mode import (
    TASK_CONFIGURATION_MODES,
    env_configuration_mode,
)
from qdash_qubex.backend.labels import note_entries_of_parameters, qid_to_label_from_chip
from qdash_qubex.config.mux_mapping import check_qubex_mux_mapping
from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.plugin_sdk import MuxMappingProtocol, TaskDescriptorProtocol
    from qdash_qubex.backend.adapter import QubexBackend
    from qdash_qubex.backend.params_updater import QubexParamsUpdater

logger = logging.getLogger(__name__)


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
    """The Qubex configuration directory, a checkout of the configuration repository.

    Each chip has a directory with its ``calibration/calib_note.json`` and ``params/*.yaml``.
    """

    @property
    @override
    def config_root(self) -> Path:
        """The resolved Qubex configuration directory."""
        return get_qubex_paths().config_base

    @override
    def files_for_sync(
        self,
        *,
        chip_id: str,
        file_type: str,
        project_id: str | None = None,
        username: str | None = None,
        file_names: Sequence[str] | None = None,
    ) -> tuple[Path, ...]:
        """The chip's calibration note, written from its master note, or its params files."""
        if file_type == "calib_note":
            return (_write_master_note(chip_id, project_id=project_id, username=username),)
        if file_type == "all_params":
            return _params_files(get_qubex_paths().params_dir(chip_id), file_names)
        return ()


def _write_master_note(chip_id: str, *, project_id: str | None, username: str | None) -> Path:
    """Write the chip's latest master note to its ``calib_note.json`` and return the path.

    The note is the project's, whoever wrote it; a run without a project uses the user's own.

    Raises:
        FileNotFoundError: There is no master note.
        ValueError: The note file is a symbolic link, or its directory leads out of the
            checkout or into its Git directory. Nothing is written.
    """
    has_project = project_id is not None and project_id != ""
    note = get_services().calibration_notes.latest_master_note(
        project_id=project_id, chip_id=chip_id, username=None if has_project else username
    )
    if note is None:
        scope = f"project {project_id}" if has_project else f"user {username}"
        msg = f"No master calibration note found in MongoDB for {scope}"
        raise FileNotFoundError(msg)
    paths = get_qubex_paths()
    path = paths.calib_note_json(chip_id)
    # QDash checks the returned path only after this write, so refuse a bad destination first.
    # A chip directory may be a link inside the checkout, but a linked note file would overwrite
    # another file, such as another chip's note.
    if path.is_symlink():
        msg = f"{path} is a symbolic link, not a note file of the configuration repository"
        raise ValueError(msg)
    destination = paths.config_base.resolve() / repository_subpath(path, paths.config_base)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8") as file:
        json.dump(note, file, indent=4, ensure_ascii=False, sort_keys=True)
    run_logger(logger).info("Wrote master note to %s", path)
    return path


def _params_files(params_dir: Path, file_names: Sequence[str] | None) -> tuple[Path, ...]:
    """The YAML files of ``params_dir``, or only the existing ones among ``file_names``."""
    if not params_dir.exists():
        msg = f"Directory not found: {params_dir}"
        raise FileNotFoundError(msg)
    if file_names is None:
        return tuple(sorted(params_dir.glob("*.yaml")))

    files: list[Path] = []
    for normalized in dict.fromkeys(name.strip() for name in file_names):
        if not normalized:
            continue
        path = Path(normalized)
        if path.name != normalized or path.suffix != ".yaml":
            msg = f"Invalid params file name: {normalized!r}"
            raise ValueError(msg)
        params_file = params_dir / normalized
        if params_file.exists():
            files.append(params_file)
        else:
            run_logger(logger).warning(
                "Configured params file not found, skipping: %s", params_file
            )
    return tuple(files)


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
class QubexCalibrationNotes(DeferredCalibrationNoteCapability):
    """The project-scoped master calibration note of a Qubex backend.

    Qubex notes need the project the SDK signature leaves optional; an execution always has
    one, and the ``project_id`` given here reaches the backend unchanged.
    """

    backend: QubexBackend

    @override
    def extract_note(
        self,
        *,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> dict[str, Any] | None:
        """The new entries of ``qid`` in the session's note; ``None`` for a task whose
        ``persist_calibration_note`` is false (see ``QubexTask``)."""
        if task is not None and not getattr(task, "persist_calibration_note", True):
            return None
        return self.backend.extract_note(
            chip_id=chip_id,
            project_id=project_id,  # ty: ignore[invalid-argument-type]
            qid=qid,
        )

    @override
    def publish_note(
        self,
        *,
        note: Mapping[str, Any],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
    ) -> None:
        """Merge ``note`` into the execution's master note."""
        self.backend.publish_note(
            note=note,
            username=username,
            chip_id=chip_id,
            execution_id=execution_id,
            project_id=project_id,  # ty: ignore[invalid-argument-type]
        )

    @override
    def clear_note(
        self,
        *,
        parameter_names: Sequence[str],
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        qid: str,
    ) -> None:
        """Remove the entries of ``parameter_names`` from the execution's master note."""
        label = qid_to_label_from_chip(
            qid,
            project_id=project_id,  # ty: ignore[invalid-argument-type]
            chip_id=chip_id,
        )
        self.publish_note(
            note=note_entries_of_parameters(parameter_names, label),
            username=username,
            chip_id=chip_id,
            execution_id=execution_id,
            project_id=project_id,
        )
