"""The QDash process a plugin runs in: its file layout and the server services it offers.

A plugin's backend, tasks, and manifest callbacks run inside a QDash API or worker process.
They reach that process's database and settings only through the :class:`QDashServices`
it installs, so a plugin imports nothing from the QDash server. QDash installs its services
before it loads any plugin; code that runs a plugin without QDash, such as a unit test,
installs its own with :func:`install_services`.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk.protocols import MuxMappingProtocol

__all__ = [
    "CONTAINER_CONFIG_DIR",
    "CalibrationNoteStore",
    "QDashServices",
    "ServicesUnavailableError",
    "clear_services",
    "get_services",
    "install_services",
    "resolve_runtime_base_path",
]

CONTAINER_CONFIG_DIR: Final = Path("/app/config")
"""Configuration directory of the QDash API and worker containers."""


def _first_existing_env_path(names: tuple[str, ...]) -> Path | None:
    for name in names:
        value = os.getenv(name)
        if value is None or value == "":
            continue
        path = Path(value).expanduser().resolve()
        if path.exists():
            return path
    return None


def resolve_runtime_base_path(
    *,
    env_name: str | tuple[str, ...] | None,
    container_path: Path,
    repo_local_path: Path | None = None,
) -> Path:
    """Resolve a base path for host and container execution.

    The first environment variable that names an existing path wins, then
    ``container_path`` when it exists, then ``repo_local_path`` resolved against the
    current directory. Without either fallback, ``container_path`` is returned.
    """
    if env_name is not None and len(env_name) > 0:
        names = (env_name,) if isinstance(env_name, str) else env_name
        env_value = _first_existing_env_path(names)
        if env_value is not None:
            return env_value
    if container_path.exists():
        return container_path
    if repo_local_path is not None:
        return repo_local_path.resolve()
    return container_path


class CalibrationNoteStore(Protocol):
    """The master calibration note QDash keeps per chip and execution.

    A note is a JSON object of parameter groups keyed by qubit or coupling label, such as
    ``{"rabi_params": {"Q00": {...}}}``.
    """

    def latest_master_note(self, *, project_id: str, chip_id: str) -> dict[str, Any] | None:
        """The newest master note of the chip, or ``None`` when it has none."""
        ...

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
        ...

    def merge_master_note(
        self,
        *,
        project_id: str,
        username: str,
        chip_id: str,
        execution_id: str,
        note: Mapping[str, Any],
    ) -> None:
        """Set each label entry of ``note`` in the execution's master note, atomically per entry."""
        ...


class QDashServices(Protocol):
    """The server services QDash offers the plugins running in its process."""

    @property
    def calibration_notes(self) -> CalibrationNoteStore:
        """The calibration note store."""
        ...

    def chip_size(self, *, project_id: str, chip_id: str) -> int | None:
        """Number of qubits of the chip, or ``None`` when the chip is unknown."""
        ...

    def resolve_mux_mapping(
        self,
        *,
        project_id: str | None = None,
        chip_id: str | None = None,
        topology_id: str | None = None,
    ) -> MuxMappingProtocol:
        """The MUX membership QDash schedules a chip with.

        A non-empty ``topology_id`` wins; otherwise the chip's topology is read. A chip
        without a topology, or a call without a chip, gets the legacy ``qid // 4`` layout.

        Raises:
            MuxMappingError: The topology is configured but unusable.
        """
        ...

    def workflow_settings(self) -> Mapping[str, Any]:
        """The deployment's ``config/app/workflow.yaml`` settings."""
        ...


class ServicesUnavailableError(RuntimeError):
    """No :class:`QDashServices` is installed in this process."""


_services: QDashServices | None = None
_lock = threading.Lock()


def install_services(services: QDashServices) -> None:
    """Install the services plugins in this process use, replacing any installed before."""
    global _services
    with _lock:
        _services = services


def clear_services() -> None:
    """Remove the installed services; for tests."""
    global _services
    with _lock:
        _services = None


def get_services() -> QDashServices:
    """The installed services.

    Raises:
        ServicesUnavailableError: Nothing is installed, as when a plugin runs outside QDash
            and its caller installed no services of its own.
    """
    services = _services
    if services is None:
        msg = (
            "No QDash services are installed in this process. QDash installs them before it "
            "loads plugins; outside QDash, call qdash.plugin_sdk.runtime.install_services first."
        )
        raise ServicesUnavailableError(msg)
    return services
