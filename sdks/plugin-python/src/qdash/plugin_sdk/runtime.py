"""The QDash process a plugin runs in: its file layout and the server services it offers.

A plugin's backend, tasks, and manifest callbacks run inside a QDash API or worker process.
They reach that process's database and settings only through the :class:`QDashServices`
it installs, so a plugin imports nothing from the QDash server. QDash installs its services
before it loads any plugin; code that runs a plugin without QDash, such as a unit test,
installs its own with :func:`install_services`.
"""

from __future__ import annotations

import os
import re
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
    "repository_subpath",
    "resolve_plugin_data_dir",
    "resolve_runtime_base_path",
]

CONTAINER_CONFIG_DIR: Final = Path("/app/config")
"""Configuration directory of the QDash API and worker containers."""


_QDASH_HOME_ENV: Final = "QDASH_HOME"
_XDG_DATA_HOME_ENV: Final = "XDG_DATA_HOME"
# The PluginSpec id pattern: it admits no separator, dot, or empty value.
_PLUGIN_ID_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")


def _user_home(environ: Mapping[str, str] | None) -> Path:
    """``HOME`` of ``environ`` when it sets one, else the home of this process's user."""
    if environ is not None:
        home = environ.get("HOME", "")
        if home.strip():
            return Path(home)
    return Path.home()


def _expand_user(value: str, environ: Mapping[str, str] | None) -> Path:
    """``value`` with a leading ``~`` expanded against ``environ``'s ``HOME``.

    Without ``environ`` this is ``Path.expanduser``. ``~user`` always names that user's home.
    """
    path = Path(value)
    if environ is None or not value.startswith("~"):
        return path.expanduser()
    head, _separator, tail = value[1:].replace(os.sep, "/").partition("/")
    if head:
        return path.expanduser()
    home = _user_home(environ)
    # "~//data" leaves "/data"; joined as is, that absolute tail would discard the home.
    tail = tail.lstrip("/")
    return home / tail if tail else home


def _first_existing_env_path(
    names: tuple[str, ...], environ: Mapping[str, str] | None = None
) -> Path | None:
    env = os.environ if environ is None else environ
    for name in names:
        value = env.get(name, "")
        if not value:
            continue
        path = _expand_user(value, environ).resolve()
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


def resolve_plugin_data_dir(
    plugin_id: str,
    *,
    env_name: str | tuple[str, ...] | None = None,
    container_path: Path | None = None,
    repo_local_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """The directory a plugin keeps its mutable data in, such as a configuration repository.

    The first rule that applies wins:

    1. The first of the ``env_name`` variables that names an existing path, such as
       ``CONFIG_PATH`` for an external Git checkout. A variable naming a missing path is
       skipped, as in :func:`resolve_runtime_base_path`, because Docker Compose passes the
       host's value into containers, where only the mount point exists.
    2. ``$QDASH_HOME/data/plugins/<plugin_id>`` when ``QDASH_HOME`` is set, so each local
       instance started by ``qdash server start`` keeps its own data.
    3. ``container_path`` when it exists, such as a Docker Compose mount.
    4. ``repo_local_path`` resolved against the current directory, for a source checkout.
    5. ``container_path``, else ``$XDG_DATA_HOME/qdash/data/plugins/<plugin_id>``
       (``XDG_DATA_HOME`` defaults to ``~/.local/share``), the data directory of the default
       QDash home.

    Nothing is created; a plugin creates the directory when it first writes to it.
    ``environ`` replaces ``os.environ`` for every variable read, ``HOME`` included: a leading
    ``~`` and the default ``~/.local/share`` use its ``HOME`` when it sets one. A blank
    variable counts as unset; any other value is used as given, without trimming spaces.

    Raises:
        ValueError: ``plugin_id`` is not a plugin id, a lowercase name such as ``my-lab``;
            an empty id, a path separator, or ``..`` would leave the plugins directory.
    """
    if not isinstance(plugin_id, str) or _PLUGIN_ID_PATTERN.fullmatch(plugin_id) is None:
        msg = f"Invalid plugin id {plugin_id!r}: expected a lowercase name such as 'my-lab'"
        raise ValueError(msg)
    env = os.environ if environ is None else environ
    if env_name is not None and len(env_name) > 0:
        names = (env_name,) if isinstance(env_name, str) else env_name
        configured = _first_existing_env_path(names, environ)
        if configured is not None:
            return configured
    # A blank value is unset; any other value is a path, kept as given, spaces included.
    home = env.get(_QDASH_HOME_ENV, "")
    if home.strip():
        return _expand_user(home, environ).resolve() / "data" / "plugins" / plugin_id
    if container_path is not None and container_path.exists():
        return container_path
    if repo_local_path is not None:
        return repo_local_path.resolve()
    if container_path is not None:
        return container_path
    data_home = env.get(_XDG_DATA_HOME_ENV, "")
    if data_home.strip():
        base = _expand_user(data_home, environ)
    else:
        base = _user_home(environ) / ".local" / "share"
    return base.resolve() / "qdash" / "data" / "plugins" / plugin_id


def repository_subpath(path: Path, checkout: Path) -> Path:
    """The place of ``path`` in the Git ``checkout``, with every symbolic link followed.

    Call it before writing or pushing a file of the checkout: neither ``..`` nor a link then
    reaches a file outside the checkout or in its Git directory, whose config may hold
    credentials. ``path`` need not exist. A link to another file of the checkout gives the
    place of that file.

    Raises:
        ValueError: ``path`` is outside ``checkout`` or inside its Git directory.
    """
    try:
        subpath = path.resolve().relative_to(checkout.resolve())
    except ValueError as err:
        msg = f"{path} is outside the configuration repository {checkout}"
        raise ValueError(msg) from err
    if ".git" in {part.lower() for part in subpath.parts}:
        msg = f"{path} is inside the Git directory of the configuration repository"
        raise ValueError(msg)
    return subpath


class CalibrationNoteStore(Protocol):
    """The master calibration note QDash keeps per chip and execution.

    A note is a JSON object of parameter groups keyed by qubit or coupling label, such as
    ``{"rabi_params": {"Q00": {...}}}``.
    """

    def latest_master_note(
        self, *, project_id: str | None, chip_id: str, username: str | None = None
    ) -> dict[str, Any] | None:
        """The newest master note of the chip, or ``None`` when it has none.

        ``username`` limits the notes to one user's, for a run without a project.

        Raises:
            ValueError: Neither ``project_id`` nor ``username`` is given.
        """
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
        """Set each label entry of ``note`` in the execution's master note, atomically per entry.

        An entry that is ``None`` is removed from the note.
        """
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
