"""The home directory, state file, and lock of one local QDash instance.

An instance lives in its home directory::

    <home>/config/          generated local credentials (0600), never the SDK config.toml:
                            mongo-credentials.json, the local admin's admin-credentials.json,
                            and agent-runtime.token, which the API and Agent Runtime share
    <home>/config.d/        site configuration overrides (QDASH_CONFIG_OVERRIDE_DIR unless
                            set), merged over the bundled configuration like /app/config.d
    <home>/data/mongo/db/   the mongod dbpath, with qdash-mongod.json next to it
    <home>/data/prefect/    PREFECT_HOME and the Prefect SQLite database
    <home>/data/calib/      calibration data, unless CALIB_DATA_PATH is set
    <home>/data/plugins/<plugin id>/
                            each plugin's mutable data, as resolve_plugin_data_dir finds it;
                            data/plugins/qubex/ is the Qubex configuration tree
                            (QUBEX_CONFIG_PATH unless set)
    <home>/data/config-tree/
                            the legacy configuration tree, still used while it holds files
    <home>/data/agent-runtime/
                            the managed Agent Runtime's conversations
    <home>/data/caddy/      Caddy's own state directories, unless --no-proxy
    <home>/logs/            one log file per service
    <home>/run/server.lock  held by the running supervisor; a second start fails fast
    <home>/run/server.json  PIDs, process start times, addresses, and paths; no secrets
    <home>/run/runtime-config.js
                            the settings of the web UI that Caddy serves
    <home>/run/pi-agent/    the Agent Runtime's generated model settings
    <home>/run/agent-workspace/
                            the Agent Runtime's working directory
    <home>/run/empty-ui/    what Caddy serves at / when the instance has no web UI
    <home>/venv/            optional: the instance's own Python environment. When present,
                            ``qdash server start`` runs in it. ``mise run lab`` creates it and
                            records what it holds in .qdash-venv.json
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.runtime.processes import ProcessRecord

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

STATE_VERSION = 1
QUBEX_PLUGIN_ID = "qubex"
"""The plugin whose data directory holds the default configuration tree."""


class SupervisorError(RuntimeError):
    """The instance could not be started, or is already running."""


class StateReadError(SupervisorError):
    """``server.json`` exists but cannot be read or parsed."""


class InstanceLockedError(SupervisorError):
    """Another supervisor holds the instance lock of this home."""


@dataclass(frozen=True)
class InstanceLayout:
    """The directories and files of the instance in ``home``."""

    home: Path

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def credentials_file(self) -> Path:
        return self.config_dir / "mongo-credentials.json"

    @property
    def admin_credentials_file(self) -> Path:
        """The local admin login that the first-run setup generates (0600)."""
        return self.config_dir / "admin-credentials.json"

    @property
    def agent_token_file(self) -> Path:
        """The secret the API and the managed Agent Runtime share (0600)."""
        return self.config_dir / "agent-runtime.token"

    @property
    def config_override_dir(self) -> Path:
        """Site overrides merged over the bundled configuration, as ``/app/config.d``."""
        return self.home / "config.d"

    @property
    def data_dir(self) -> Path:
        return self.home / "data"

    @property
    def mongo_dir(self) -> Path:
        return self.data_dir / "mongo"

    @property
    def mongo_dbpath(self) -> Path:
        return self.mongo_dir / "db"

    @property
    def qubex_config_dir(self) -> Path:
        """The default Qubex configuration tree: the ``qubex`` plugin's data directory."""
        return self.plugins_data_dir / QUBEX_PLUGIN_ID

    @property
    def legacy_config_tree_dir(self) -> Path:
        """``<home>/data/config-tree``, the configuration tree that earlier instances used."""
        return self.data_dir / "config-tree"

    def uses_legacy_config_tree(self) -> bool:
        """Whether :attr:`legacy_config_tree_dir` is a directory that holds anything.

        A path that cannot be checked, such as a directory without read permission, counts as
        holding files: the instance never moves away from a tree it cannot see is empty.
        """
        try:
            if not stat.S_ISDIR(self.legacy_config_tree_dir.stat().st_mode):
                return False
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        try:
            with os.scandir(self.legacy_config_tree_dir) as entries:
                return any(True for _ in entries)
        except OSError:
            return True

    @property
    def config_tree_dir(self) -> Path:
        """The backend configuration tree (``QUBEX_CONFIG_PATH``) when no variable names one.

        :attr:`qubex_config_dir`, unless the legacy ``data/config-tree`` of an older instance
        holds files, which keeps that tree in use (``qdash server config validate`` warns).
        """
        if self.uses_legacy_config_tree():
            return self.legacy_config_tree_dir
        return self.qubex_config_dir

    @property
    def plugins_data_dir(self) -> Path:
        """The parent of each plugin's data directory (see :meth:`plugin_data_dir`)."""
        return self.data_dir / "plugins"

    def plugin_data_dir(self, plugin_id: str) -> Path:
        """The mutable data directory of ``plugin_id``, where its plugin keeps runtime state.

        It is the directory ``qdash.plugin_sdk.resolve_plugin_data_dir`` resolves for the
        plugin in this instance's services, which run with ``QDASH_HOME`` set to the home,
        unless the plugin names another one by an environment variable such as
        ``QUBEX_CONFIG_PATH``.

        Raises:
            ValueError: ``plugin_id`` is not a plugin id, so it could leave the directory.
        """
        from qdash.common.config.loader import is_valid_plugin_id

        if not is_valid_plugin_id(plugin_id):
            msg = f"Invalid plugin id {plugin_id!r}: expected a lowercase name such as 'my-lab'"
            raise ValueError(msg)
        return self.plugins_data_dir / plugin_id

    @property
    def prefect_dir(self) -> Path:
        return self.data_dir / "prefect"

    @property
    def prefect_ui_dir(self) -> Path:
        """Where Prefect builds the copy of its UI for the ``/prefect`` base path.

        Its default is inside the installed package, which may be read-only and which
        instances with and without a proxy would rewrite in turn.
        """
        return self.prefect_dir / "ui"

    @property
    def caddy_dir(self) -> Path:
        return self.data_dir / "caddy"

    @property
    def agent_state_dir(self) -> Path:
        """The durable conversations of the managed Agent Runtime (``AGENT_STATE_DIR``)."""
        return self.data_dir / "agent-runtime"

    @property
    def calib_dir(self) -> Path:
        return self.data_dir / "calib"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def run_dir(self) -> Path:
        return self.home / "run"

    @property
    def agent_dir(self) -> Path:
        """What the Agent Runtime generates on each start (``PI_CODING_AGENT_DIR``)."""
        return self.run_dir / "pi-agent"

    @property
    def agent_work_dir(self) -> Path:
        """The Agent Runtime's working directory (``AGENT_WORK_DIR``)."""
        return self.run_dir / "agent-workspace"

    @property
    def empty_ui_dir(self) -> Path:
        """An empty static root for an instance that serves no web UI."""
        return self.run_dir / "empty-ui"

    @property
    def state_file(self) -> Path:
        return self.run_dir / "server.json"

    @property
    def lock_file(self) -> Path:
        return self.run_dir / "server.lock"

    @property
    def venv_dir(self) -> Path:
        """The instance's own Python environment, which :meth:`create` never makes."""
        return self.home / "venv"

    @property
    def venv_python(self) -> Path:
        return self.venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    @property
    def venv_metadata_file(self) -> Path:
        """What ``mise run lab`` installed in :attr:`venv_dir`, and from which checkout.

        Its presence marks an environment QDash owns and may replace; one without it is the
        user's.
        """
        return self.venv_dir / ".qdash-venv.json"

    def create(self) -> None:
        """Create the directories; the config directory is private to the user."""
        for directory in (
            self.home,
            self.mongo_dbpath,
            self.prefect_dir,
            self.plugins_data_dir,
            # data/plugins/qubex for a new instance; never brings back data/config-tree.
            self.config_tree_dir,
            self.logs_dir,
            self.run_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.config_dir.chmod(0o700)


VENV_READY = "ready"
VENV_INSTALLING = "installing"
"""The ``state`` in :attr:`InstanceLayout.venv_metadata_file`; only a ready one may be run."""


def read_venv_metadata(layout: InstanceLayout) -> dict[str, str]:
    """What ``mise run lab`` recorded about ``<home>/venv``; empty when it cannot be read."""
    try:
        data = json.loads(layout.venv_metadata_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


@dataclass
class InstanceState:
    """The contents of ``run/server.json``. It never holds a credential."""

    mode: str
    home: str
    ephemeral: bool
    started_at: float
    supervisor: ProcessRecord
    services: list[ProcessRecord] = field(default_factory=list)
    ports: dict[str, int] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    ui: bool = False
    agent_mcp: bool = False
    """Whether the managed Agent Runtime serves ``/mcp``."""
    instance_id: str = ""
    """Unique per run, so ``stop`` never deletes the state of a replacement instance."""
    version: int = STATE_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str) -> InstanceState:
        raw: dict[str, Any] = json.loads(text)
        return cls(
            mode=str(raw["mode"]),
            home=str(raw["home"]),
            ephemeral=bool(raw.get("ephemeral", False)),
            started_at=float(raw.get("started_at", 0.0)),
            supervisor=ProcessRecord(**raw["supervisor"]),
            services=[ProcessRecord(**record) for record in raw.get("services", [])],
            ports={str(key): int(value) for key, value in raw.get("ports", {}).items()},
            paths={str(key): str(value) for key, value in raw.get("paths", {}).items()},
            ui=bool(raw.get("ui", False)),
            agent_mcp=bool(raw.get("agent_mcp", False)),
            instance_id=str(raw.get("instance_id", "")),
            version=int(raw.get("version", STATE_VERSION)),
        )


def write_state(path: Path, state: InstanceState) -> None:
    """Write ``state`` atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(state.to_json(), encoding="utf-8")
    temporary.replace(path)


def read_state(path: Path) -> InstanceState | None:
    """The state at ``path``, or None when there is none.

    Raises :class:`StateReadError` when the file exists but cannot be read or parsed, so a
    corrupt file is never mistaken for a stopped instance.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        msg = f"{path} is corrupt (not UTF-8)"
        raise StateReadError(msg) from exc
    except OSError as exc:
        msg = f"{path} cannot be read: {exc.strerror or exc}"
        raise StateReadError(msg) from exc
    try:
        return InstanceState.from_json(text)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        msg = f"{path} is corrupt ({type(exc).__name__})"
        raise StateReadError(msg) from exc


@contextlib.contextmanager
def instance_lock(layout: InstanceLayout) -> Generator[None]:
    """Hold ``run/server.lock`` for the life of the supervisor; fail if another holds it."""
    from filelock import FileLock, Timeout

    layout.run_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(layout.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        msg = (
            f"another qdash server is already running with home {layout.home}; "
            "see `qdash server status` or stop it with `qdash server stop`"
        )
        raise InstanceLockedError(msg) from exc
    try:
        yield
    finally:
        lock.release()


def lock_is_held(layout: InstanceLayout) -> bool:
    """Whether a running supervisor holds the instance lock."""
    from filelock import FileLock, Timeout

    if not layout.lock_file.exists():
        return False
    lock = FileLock(str(layout.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return True
    lock.release()
    return False


def remove_state_if_current(layout: InstanceLayout, instance_id: str) -> bool:
    """Delete ``server.json`` only if it still describes ``instance_id``; True if deleted.

    A replacement instance that started meanwhile holds the lock and owns the file, so the
    check runs under a non-blocking lock and leaves the file alone when another holds it.
    Without ``server.json`` there is nothing to delete, and the lock is not taken:
    ``FileLock`` creates missing parent directories, so taking it after the supervisor of an
    ephemeral instance deleted its home would bring ``<home>/run`` back.
    """
    from filelock import FileLock, Timeout

    if not layout.state_file.exists():
        return False
    lock = FileLock(str(layout.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return False
    try:
        try:
            current = read_state(layout.state_file)
        except StateReadError:
            return False
        if current is None or current.instance_id != instance_id:
            return False
        layout.state_file.unlink(missing_ok=True)
        return True
    finally:
        lock.release()


def delete_home(home: Path, *, attempts: int = 5, delay: float = 0.2) -> bool:
    """Delete an ephemeral ``home``; True once it is gone.

    A ``qdash server stop`` that is still finishing may recreate an entry, such as
    ``run/server.lock``, while the tree is being deleted, so the deletion is retried instead
    of leaving the home behind silently.
    """
    for attempt in range(attempts):
        shutil.rmtree(home, ignore_errors=True)
        if not home.exists():
            return True
        if attempt + 1 < attempts:
            time.sleep(delay)
    return False
