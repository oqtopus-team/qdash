"""The server services QDash installs for the plugins that run in its process.

Plugins reach QDash's database and settings only through ``qdash.plugin_sdk``'s
:class:`~qdash.plugin_sdk.QDashServices`. QDash installs :class:`ServerServices` with
:func:`ensure_server_services` when the API app is created and before it imports a
backend's adapter or task modules, builds a backend, or reads a backend manifest, so plugin
code finds them even at import time. A process that installed its own services, such as a
test, keeps them.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

from qdash.common.config.loader import ConfigLoader
from qdash.common.mux_mapping import MuxMapping, resolve_topology_mux_mapping
from qdash.datamodel.calibration_note import CalibrationNoteModel
from qdash.plugin_sdk import ServicesUnavailableError, get_services
from qdash.plugin_sdk.runtime import install_services
from qdash.repository.calibration_note import MongoCalibrationNoteRepository
from qdash.repository.chip import MongoChipRepository
from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

_MASTER_TASK_ID = "master"


class MongoCalibrationNoteStore:
    """The master calibration notes in the ``calibration_note`` collection."""

    def latest_master_note(
        self, *, project_id: str | None, chip_id: str, username: str | None = None
    ) -> dict[str, Any] | None:
        """The newest master note of the chip, or ``None`` when it has none."""
        if project_id is None and username is None:
            # A chip ID alone could match another project's note.
            raise ValueError("latest_master_note needs a project_id or a username")
        latest = MongoCalibrationNoteRepository().find_latest_master(
            chip_id=chip_id, project_id=project_id, username=username
        )
        return None if latest is None else dict(latest.note)

    def create_master_note(
        self,
        *,
        project_id: str,
        username: str,
        chip_id: str,
        execution_id: str,
        note: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Store ``note`` as the execution's master note unless one exists; return the stored note."""
        stored = MongoCalibrationNoteRepository().upsert_on_insert(
            CalibrationNoteModel(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                execution_id=execution_id,
                task_id=_MASTER_TASK_ID,
                note=dict(note),
            )
        )
        return dict(stored.note)

    def merge_master_note(
        self,
        *,
        project_id: str,
        username: str,
        chip_id: str,
        execution_id: str,
        note: Mapping[str, Any],
    ) -> None:
        """Set each label entry of ``note`` in the execution's master note, or remove a ``None``."""
        MongoCalibrationNoteRepository().merge_note_fields(
            query_filter={
                "task_id": _MASTER_TASK_ID,
                "chip_id": chip_id,
                "project_id": project_id,
                "username": username,
                "execution_id": execution_id,
            },
            calib_note=dict(note),
        )


class ServerServices:
    """QDash's implementation of ``qdash.plugin_sdk.QDashServices``."""

    def __init__(self) -> None:
        self._notes = MongoCalibrationNoteStore()

    @property
    def calibration_notes(self) -> MongoCalibrationNoteStore:
        """The master calibration notes in MongoDB."""
        return self._notes

    def chip_size(self, *, project_id: str, chip_id: str) -> int | None:
        """Number of qubits of the chip, or ``None`` when the chip is unknown."""
        chip = MongoChipRepository().find_by_id(project_id=project_id, chip_id=chip_id)
        return None if chip is None else chip.size

    def resolve_mux_mapping(
        self,
        *,
        project_id: str | None = None,
        chip_id: str | None = None,
        topology_id: str | None = None,
    ) -> MuxMapping:
        """The topology's mapping, the chip's, or the legacy ``qid // 4`` layout."""
        # Only a non-empty topology ID overrides the chip; ``None`` or ``""`` means
        # "not given", never "use the legacy layout".
        if topology_id is not None and topology_id != "":
            return resolve_topology_mux_mapping(topology_id)
        if project_id is not None and project_id != "" and chip_id is not None and chip_id != "":
            return resolve_chip_mux_mapping(project_id, chip_id)
        logger.warning(
            "No project_id or topology_id for chip %r; assuming the legacy MUX layout "
            "(qid // 4, slot qid %% 4)",
            chip_id,
        )
        return MuxMapping.legacy()

    def workflow_settings(self) -> Mapping[str, Any]:
        """The deployment's workflow settings (see ``ConfigLoader.load_workflow``)."""
        return ConfigLoader.load_workflow()


_install_lock = threading.Lock()


def ensure_server_services() -> None:
    """Install :class:`ServerServices` unless the process already installed services."""
    with _install_lock:
        try:
            get_services()
        except ServicesUnavailableError:
            install_services(ServerServices())
