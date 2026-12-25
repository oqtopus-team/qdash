"""``qdash server start`` in local mode: MongoDB, Prefect, migrations, the server, the worker.

Without Docker, the command runs every dependency itself, as children of one supervisor
(:mod:`qdash.runtime.supervisor`), in this order:

1. ``mongod``, the official MongoDB Community build (:mod:`qdash.runtime.mongod`), on a
   loopback port with access control and generated credentials
   (:mod:`qdash.runtime.local_mongo`).
2. ``prefect server start`` with its own ``PREFECT_HOME`` and SQLite database.
3. The database migrations, ``python -m qdash.dbmodel.migration run --execute``.
4. The first-run setup, ``python -m qdash.runtime.bootstrap`` (:mod:`qdash.runtime.bootstrap`):
   the local admin and its project on an empty database and, with ``--demo``, the
   ``demo_emulator`` chip and tasks. It never overwrites existing users, projects, or chips.
5. ``qdash server start --external`` for the API and the built web UI.
6. With ``--dev`` in a source checkout, unless ``--no-ui`` or ``--ui-dir``: the Vite dev server
   (``bun run --cwd ui dev``) with hot reload, pointed at this instance's API. The API then
   serves no built UI, and lets the Vite origin call it (CORS).
7. ``qdash worker start``, unless ``--no-worker``.

Ctrl-C or SIGTERM stops them in reverse order. ``--ephemeral`` runs the same stack in a new
temporary home that is deleted on exit and, by default, on free ports chosen by the OS.
``--ephemeral --demo`` also keeps the host's hardware configuration and credentials (see
:data:`DEMO_DROPPED_PREFIXES`) out of every child. Every service listens on ``127.0.0.1``
except the API and the Vite dev server, which follow ``--host``.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime import console as ui
from qdash.runtime.instance import (
    InstanceLayout,
    InstanceState,
    StateReadError,
    SupervisorError,
    instance_lock,
    lock_is_held,
    read_state,
    write_state,
)
from qdash.runtime.paths import CONFIG_OVERRIDE_DIR_ENV
from qdash.runtime.processes import ProcessRecord, free_port, port_in_use, process_started
from qdash.runtime.supervisor import (
    ServiceSpec,
    Step,
    Supervisor,
    TaskSpec,
    check_ports,
    service_states,
    stop_instance,
)
from qdash.runtime.vite import (
    VITE_SERVICE,
    api_env_for_vite,
    check_vite_tools,
    managed_ui_checkout,
    validate_vite_options,
    vite_service,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from rich.console import Console

    from qdash.runtime.local_mongo import MongoCredentials
    from qdash.runtime.server import ServerOptions

LOOPBACK = "127.0.0.1"
DEFAULT_API_PORT = 5715
DEFAULT_PREFECT_PORT = 4200
DEFAULT_MONGO_PORT = 27018
"""Not 27017, so the local runtime never collides with a system or Compose MongoDB."""
DEFAULT_WORK_POOL = "user-flows-pool"
"""As in ``qdash.common.work_pools``; repeated so the summary imports no workflow code."""
DEMO_BACKEND = "demo_emulator"
PREFECT_PUBLIC_URL_ENV = "QDASH_PREFECT_PUBLIC_URL"
"""The browser-facing Prefect UI, as ``Settings.qdash_prefect_public_url`` in ``qdash.config``."""
AVAILABLE_BACKENDS_PROBE = (
    "import json\n"
    "from qdash.common.config.plugins import load_plugins_config\n"
    "from qdash.common.plugins import iter_backend_specs\n"
    "names = [backend.name for _plugin, backend in iter_backend_specs()]\n"
    "names += [name for name, definition in load_plugins_config().backends.items()\n"
    "          if definition.adapter]\n"
    "print(json.dumps(names))\n"
)
"""Prints the backends that have an implementation: those the enabled plugins declare and
those ``plugins.yaml`` names with an explicit ``adapter``."""
DEMO_CHIP_ID = "demo-16q"
"""As in ``qdash.runtime.bootstrap``; repeated so the summary imports no database code."""
UNAVAILABLE_FEATURES = (
    "Agent Runtime and its /mcp endpoint, isolated metric script runner (Docker Compose only)"
)

PORT_NAMES = {
    "api": "QDash API/UI",
    "prefect": "Prefect server",
    "mongo": "MongoDB",
    "ui_dev": VITE_SERVICE,
}

DEMO_DROPPED_PREFIXES = (
    "QUBEX_", "QIBOLAB_", "QDASH_SLACK_", "SLACK_", "OPENAI_", "ANTHROPIC_", "GEMINI_",
    "CLASSIFIER_", "CF_ACCESS_", "AWS_",
)  # fmt: skip
"""Hardware-backend settings and service credentials (``AWS_*`` holds the Bedrock token) an
ephemeral demo never inherits."""
DEMO_DROPPED_NAMES = (
    "CONFIG_PATH", "HARDWARE_CONFIG_TYPE", "QDASH_CONFIG_DIR", "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_CONFIG_OVERRIDE_PATH", "CONFIG_REPO_URL", "KNOWLEDGE_REPO_URL", "GITHUB_TOKEN",
    "GITHUB_USER", "QDASH_GIT_TOKEN", "TUNNEL_TOKEN", "AGENT_RUNTIME_TOKEN",
    "AGENT_RUNTIME_TOKEN_FILE", "QDASH_ADMIN_USERNAME", "QDASH_ADMIN_PASSWORD",
    "POSTGRES_USER", "POSTGRES_PASSWORD",
)  # fmt: skip
"""Lab configuration, repository tokens, and admin logins an ephemeral demo never inherits.

Without ``QDASH_CONFIG_DIR`` the demo reads the configuration bundled with QDash."""


@dataclass(frozen=True)
class LocalOptions:
    """The local-runtime options of ``qdash server start``; None picks the default."""

    home: Path | None = None
    ephemeral: bool = False
    worker: bool = True
    mongod_path: str | None = None
    mongo_port: int | None = None
    prefect_port: int | None = None
    demo: bool = False
    """Set up the ``demo_emulator`` chip and make it the default backend."""
    ui_dev_port: int | None = None
    """The port of the managed Vite dev server (``--dev`` in a source checkout)."""


@dataclass(frozen=True)
class Ports:
    """The ports of one instance; ``ui_dev`` only when it runs the Vite dev server."""

    api: int
    prefect: int
    mongo: int
    ui_dev: int | None = None

    def by_name(self) -> dict[str, int]:
        ports = {"api": self.api, "prefect": self.prefect, "mongo": self.mongo}
        if self.ui_dev is not None:
            ports["ui_dev"] = self.ui_dev
        return ports


class ConsoleReporter:
    """A :class:`qdash.runtime.supervisor.Reporter` that prints through ``console``."""

    def __init__(self, console: Console) -> None:
        self.console = console

    def step(self, message: str) -> None:
        ui.step(self.console, message)

    def ok(self, message: str, detail: str = "") -> None:
        ui.ok(self.console, message, detail)

    def warn(self, message: str) -> None:
        ui.warn(self.console, message)

    def fail(self, message: str) -> None:
        ui.fail(self.console, message)


def _port_from_env(name: str, environ: Mapping[str, str] | None) -> int | None:
    from qdash.runtime.server import ServerOptionsError

    env = os.environ if environ is None else environ
    value = env.get(name, "").strip()
    if not value:
        return None
    if not value.isdigit() or not 0 < int(value) < 65536:
        msg = f"{name} must be a port between 1 and 65535, not {value!r}"
        raise ServerOptionsError(msg)
    return int(value)


def api_port_from_env(environ: Mapping[str, str] | None = None) -> int | None:
    """``API_PORT`` as a port, or None when it is unset or blank.

    Raises :class:`qdash.runtime.server.ServerOptionsError` for any other value that is not
    a port between 1 and 65535, instead of silently serving on the default.
    """
    return _port_from_env("API_PORT", environ)


def ui_dev_port_from_env(environ: Mapping[str, str] | None = None) -> int | None:
    """``UI_DEV_PORT`` as a port, or None when it is unset or blank; as :func:`api_port_from_env`."""
    return _port_from_env("UI_DEV_PORT", environ)


def resolve_ports(
    server: ServerOptions,
    local: LocalOptions,
    environ: Mapping[str, str] | None = None,
    *,
    pick: Callable[[], int] = free_port,
    ui_dev: bool = False,
) -> Ports:
    """Explicit ports win. Ephemeral instances pick free ports, persistent ones the defaults.

    The API port also follows ``API_PORT``, in both modes; ``MONGO_PORT`` is not read,
    because in an existing ``.env`` it names the Compose MongoDB. ``ui_dev`` adds the port of
    the managed Vite dev server, which also follows ``UI_DEV_PORT``.
    """
    from qdash.runtime.server import UI_DEV_PORT

    api_port = server.port if server.port is not None else api_port_from_env(environ)
    ui_dev_port = None
    if ui_dev:
        ui_dev_port = local.ui_dev_port or ui_dev_port_from_env(environ)
    if local.ephemeral:
        taken = {
            port
            for port in (api_port, local.prefect_port, local.mongo_port, ui_dev_port)
            if port is not None
        }

        def unique() -> int:
            for _attempt in range(50):
                port = pick()
                if port not in taken:
                    taken.add(port)
                    return port
            msg = "could not find a free loopback port"
            raise SupervisorError(msg)

        return Ports(
            api=api_port or unique(),
            prefect=local.prefect_port or unique(),
            mongo=local.mongo_port or unique(),
            ui_dev=(ui_dev_port or unique()) if ui_dev else None,
        )
    return Ports(
        api=api_port or DEFAULT_API_PORT,
        prefect=local.prefect_port or DEFAULT_PREFECT_PORT,
        mongo=local.mongo_port or DEFAULT_MONGO_PORT,
        ui_dev=(ui_dev_port or UI_DEV_PORT) if ui_dev else None,
    )


FALLBACK_SCAN = 100
"""How many ports above a busy default are tried before asking the OS for any free one."""


def explicit_ports(
    server: ServerOptions,
    local: LocalOptions,
    environ: Mapping[str, str] | None = None,
    *,
    ui_dev: bool = False,
) -> set[str]:
    """The names in :meth:`Ports.by_name` the user chose: an option, ``API_PORT``, or
    ``UI_DEV_PORT`` when ``ui_dev`` runs the Vite dev server."""
    explicit = {
        name
        for name, value in (
            ("api", server.port),
            ("prefect", local.prefect_port),
            ("mongo", local.mongo_port),
            ("ui_dev", local.ui_dev_port if ui_dev else None),
        )
        if value is not None
    }
    if api_port_from_env(environ) is not None:
        explicit.add("api")
    if ui_dev and ui_dev_port_from_env(environ) is not None:
        explicit.add("ui_dev")
    return explicit


def avoid_busy_defaults(
    ports: Ports,
    explicit: set[str],
    *,
    in_use: Callable[[int], bool] = port_in_use,
    pick: Callable[[], int] = free_port,
) -> tuple[Ports, list[str]]:
    """Move each port the user did not choose off a busy or shared port; return the notices.

    A busy default moves to the next free port above it, never onto another service's port.
    A port the user chose is kept as given, so :func:`check_ports` fails on it instead.
    """
    chosen = ports.by_name()
    taken = {port for name, port in chosen.items() if name in explicit}
    notices: list[str] = []
    for name, port in chosen.items():
        if name in explicit:
            continue
        if port not in taken and not in_use(port):
            taken.add(port)
            continue
        candidates = [port + step for step in range(1, FALLBACK_SCAN + 1) if port + step < 65536]
        replacement = next((c for c in candidates if c not in taken and not in_use(c)), None)
        while replacement is None or replacement in taken:
            replacement = pick()
        reason = "is in use" if port not in taken else "is taken by another service"
        notices.append(f"Port {port} for {PORT_NAMES[name]} {reason}; using {replacement} instead.")
        chosen[name] = replacement
        taken.add(replacement)
    return Ports(**chosen), notices


def connect_host(host: str) -> str:
    """The address a local client uses for a server bound to ``host``."""
    return LOOPBACK if host in {"0.0.0.0", "::", ""} else host  # noqa: S104 - comparison


def url_host(host: str) -> str:
    """The host part of a URL for a server bound to ``host``: IPv6 literals in brackets."""
    address = connect_host(host)
    if ":" in address and not address.startswith("["):
        return f"[{address}]"
    return address


def _with_own_bin(env: dict[str, str]) -> dict[str, str]:
    bin_dir = str(Path(sys.executable).parent)
    entries = [entry for entry in env.get("PATH", "").split(os.pathsep) if entry]
    env["PATH"] = os.pathsep.join([bin_dir, *(entry for entry in entries if entry != bin_dir)])
    return env


_INHERITED_PREFECT_PREFIXES = ("PREFECT_SERVER_DATABASE_", "PREFECT_API_DATABASE_")
"""Prefect database settings, under either alias; the managed server owns its SQLite file."""
_INHERITED_PREFECT_NAMES = (
    "PREFECT_API_KEY",
    "PREFECT_API_AUTH_STRING",
    "PREFECT_SERVER_API_AUTH_STRING",
    "PREFECT_PROFILE",
    "PREFECT_PROFILES_PATH",
    "PREFECT_UI_API_URL",
    "PREFECT_SERVER_UI_API_URL",
    "PREFECT_SERVER_UI_SERVE_BASE",
)
"""Inherited Prefect settings that would point the children at another server or profile."""


def prefect_database_url(layout: InstanceLayout) -> str:
    """The SQLite database of the managed Prefect server."""
    return f"sqlite+aiosqlite:///{layout.prefect_dir / 'prefect.db'}"


def service_env(
    layout: InstanceLayout,
    ports: Ports,
    credentials: MongoCredentials | None,
    environ: Mapping[str, str] | None = None,
    *,
    isolated_demo: bool = False,
    public_url: str | None = None,
) -> dict[str, str]:
    """The environment of the children; ``credentials`` only for those that use MongoDB.

    ``public_url`` is the address browsers open the web UI on: it becomes ``CLIENT_URL``,
    which QDash links point at, unless ``CLIENT_URL`` is already set. Flow run links go to
    the managed Prefect server (``QDASH_PREFECT_PUBLIC_URL``), since nothing serves
    ``/prefect`` here, unless that is set too. Site overrides are read from
    ``<home>/config.d`` unless ``QDASH_CONFIG_OVERRIDE_DIR`` names another directory.

    ``isolated_demo`` (``--ephemeral --demo``) also drops the host's configuration
    directories, hardware settings, and service credentials, keeps logs and calibration data in
    the temporary home, and makes ``demo_emulator`` the default backend, so the demo never
    reaches a real device, account, or lab data whatever the shell or ``.env`` exports. Its
    links always point at its own services, and it reads no override directory.
    """
    env = _with_own_bin(dict(os.environ if environ is None else environ))
    for name in ("MONGO_INITDB_ROOT_USERNAME", "MONGO_INITDB_ROOT_PASSWORD"):
        env.pop(name, None)
    if isolated_demo:
        for name in list(env):
            if name.startswith(DEMO_DROPPED_PREFIXES) or name in DEMO_DROPPED_NAMES:
                del env[name]
        env["DEFAULT_BACKEND"] = DEMO_BACKEND
    # Prefect reads PREFECT_SERVER_DATABASE_* before the PREFECT_API_DATABASE_* aliases, so an
    # inherited value under either name would take the managed server off its own database.
    for name in list(env):
        if name.startswith(_INHERITED_PREFECT_PREFIXES) or name in _INHERITED_PREFECT_NAMES:
            del env[name]
    database_url = prefect_database_url(layout)
    env |= {
        "QDASH_HOME": str(layout.home),
        "MONGO_HOST": LOOPBACK,
        "MONGO_PORT": str(ports.mongo),
        "API_PORT": str(ports.api),
        "PREFECT_HOME": str(layout.prefect_dir),
        "PREFECT_API_URL": f"http://{LOOPBACK}:{ports.prefect}/api",
        "PREFECT_SERVER_DATABASE_CONNECTION_URL": database_url,
        "PREFECT_API_DATABASE_CONNECTION_URL": database_url,
        "PREFECT_SERVER_API_HOST": LOOPBACK,
        "PREFECT_SERVER_API_PORT": str(ports.prefect),
    }
    if not env.get("MONGO_DB_NAME", "").strip():
        env["MONGO_DB_NAME"] = "qdash"
    if public_url is not None and (isolated_demo or not env.get("CLIENT_URL", "").strip()):
        env["CLIENT_URL"] = public_url
    if isolated_demo or not env.get(PREFECT_PUBLIC_URL_ENV, "").strip():
        env[PREFECT_PUBLIC_URL_ENV] = f"http://{LOOPBACK}:{ports.prefect}"
    if not isolated_demo and not env.get(CONFIG_OVERRIDE_DIR_ENV, "").strip():
        env[CONFIG_OVERRIDE_DIR_ENV] = str(layout.config_override_dir)
    if isolated_demo or not env.get("QDASH_LOG_DIR", "").strip():
        env["QDASH_LOG_DIR"] = str(layout.logs_dir)
    if isolated_demo or not env.get("CALIB_DATA_PATH", "").strip():
        env["CALIB_DATA_PATH"] = str(layout.calib_dir)
    if credentials is not None:
        env["MONGO_INITDB_ROOT_USERNAME"] = credentials.username
        env["MONGO_INITDB_ROOT_PASSWORD"] = credentials.password
    return env


def available_backends(env: Mapping[str, str]) -> frozenset[str] | None:
    """The backend names the children can use, or None when they cannot be listed.

    A child interpreter with the children's environment lists the backends that have an
    implementation: those the enabled ``qdash.plugins`` plugins declare, by backend name,
    which need not match the plugin id (``minimal_lab`` of the plugin ``minimal-lab``), and
    those ``plugins.yaml`` names with an explicit ``adapter``. A ``plugins.yaml`` entry
    without one, such as the bundled ``qubex`` entry, only configures a plugin's backend
    and counts only while that plugin is installed and enabled. The child reads the same
    configuration and override directories as the children, and the supervisor imports no
    plugin.
    """
    try:
        result = subprocess.run(  # noqa: S603 - this interpreter with a fixed probe
            [sys.executable, "-c", AVAILABLE_BACKENDS_PROBE],
            env=dict(env),
            capture_output=True,
            text=True,
            check=True,
            timeout=120.0,
        )
        names = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    if not isinstance(names, list):
        return None
    return frozenset(name for name in names if isinstance(name, str))


def demo_default_backend(
    local: LocalOptions,
    env: Mapping[str, str],
    available: Callable[[Mapping[str, str]], frozenset[str] | None] | None = None,
) -> tuple[str | None, str | None]:
    """The ``DEFAULT_BACKEND`` ``--demo`` gives the children, and a warning, if any.

    ``env`` is the children's environment. Without ``--demo`` nothing is chosen (None). An
    ephemeral demo, or an unset ``DEFAULT_BACKEND``, uses ``demo_emulator``. An explicit
    ``DEFAULT_BACKEND`` is kept when ``available(env)``, :func:`available_backends` by
    default, lists it, and replaced with ``demo_emulator`` when it does not, such as
    ``qubex`` from a Compose ``.env`` on a host without the Qubex plugin, which would leave
    the demo without a backend to run on. When the backends cannot be listed, the explicit
    value is kept.
    """
    if not local.demo:
        return None, None
    backend = env.get("DEFAULT_BACKEND", "").strip()
    if local.ephemeral or not backend or backend == DEMO_BACKEND:
        return DEMO_BACKEND, None
    names = (available or available_backends)(env)
    if names is None:
        return backend, (
            f"Could not list the available backends; --demo keeps DEFAULT_BACKEND={backend}."
        )
    if backend in names:
        return backend, None
    return DEMO_BACKEND, (
        f"DEFAULT_BACKEND={backend} is not an available backend; --demo uses {DEMO_BACKEND} "
        "instead."
    )


def http_ready(url: str) -> Callable[[], bool]:
    """A readiness check: ``url`` answers 200."""

    def check() -> bool:
        import httpx

        try:
            return httpx.get(url, timeout=2.0).status_code == 200
        except httpx.HTTPError:
            return False

    return check


def api_argv(server: ServerOptions, ui_dir: Path | None, port: int) -> list[str]:
    """``qdash server start --external`` for the managed API/UI child."""
    argv = [
        sys.executable, "-m", "qdash.runtime", "server", "start", "--external",
        "--skip-migrations", "--no-banner", "--host", server.host, "--port", str(port),
        "--workers", str(server.workers),
    ]  # fmt: skip
    if server.dev:
        argv.append("--dev")
    elif server.reload:
        argv.append("--reload")
    if ui_dir is not None:
        argv += ["--ui-dir", str(ui_dir)]
    elif server.ui is False:
        argv.append("--no-ui")
    return argv


def bootstrap_argv(layout: InstanceLayout, *, demo: bool) -> list[str]:
    """``python -m qdash.runtime.bootstrap`` for the instance in ``layout``."""
    argv = [
        sys.executable, "-m", "qdash.runtime.bootstrap",
        "--credentials-file", str(layout.admin_credentials_file),
    ]  # fmt: skip
    if demo:
        argv.append("--demo")
    return argv


def prefect_argv(port: int) -> list[str]:
    """``prefect server start`` on the loopback interface."""
    return [
        sys.executable, "-m", "prefect", "server", "start", "--host", LOOPBACK, "--port", str(port),
    ]  # fmt: skip


@dataclass(frozen=True)
class Plan:
    """Everything resolved before the first process starts."""

    layout: InstanceLayout
    ports: Ports
    mongod: Path
    mongod_version: str
    credentials: MongoCredentials
    ui_dir: Path | None
    ui_checkout: Path | None = None
    """The source checkout whose Vite dev server runs, with ``ports.ui_dev``."""
    bun: str = "bun"
    default_backend: str | None = None
    """The ``DEFAULT_BACKEND`` of the children, when :func:`demo_default_backend` chose one."""


def build_steps(plan: Plan, server: ServerOptions, local: LocalOptions) -> list[Step]:
    """The startup steps, in order."""
    from qdash.runtime.local_mongo import bootstrap_auth, mongo_ping, mongod_argv
    from qdash.runtime.mongod import DATA_MARKER_NAME
    from qdash.runtime.server import dev_cors_environment

    layout, ports = plan.layout, plan.ports
    isolated = local.demo and local.ephemeral
    host = url_host(server.host)
    api_url = f"http://{host}:{ports.api}"
    vite_port = ports.ui_dev if plan.ui_checkout is not None else None
    public_url = api_url if vite_port is None else f"http://{host}:{vite_port}"
    inherited = os.environ
    plain_env = service_env(layout, ports, None, isolated_demo=isolated, public_url=public_url)
    db_env = service_env(
        layout, ports, plan.credentials, isolated_demo=isolated, public_url=public_url
    )
    if plan.default_backend is not None:
        db_env["DEFAULT_BACKEND"] = plan.default_backend
    elif local.demo and not db_env.get("DEFAULT_BACKEND", "").strip():
        db_env["DEFAULT_BACKEND"] = DEMO_BACKEND
    api_env = dict(db_env)
    api_server = server
    if vite_port is not None:
        # The managed Vite serves the UI; the API serves only /api, for that Vite's origin.
        api_server = replace(server, ui=False)
        api_env = api_env_for_vite(db_env, host, vite_port)
    elif server.dev and (isolated or not inherited.get("CLIENT_URL", "").strip()):
        # The API's --dev CORS defaults, for a Vite dev server run by hand, stop at an
        # explicit CLIENT_URL; the one set above only names this instance's own origin.
        api_env |= dev_cors_environment({**api_env, "CLIENT_URL": ""})
    steps: list[Step] = [
        ServiceSpec(
            name="MongoDB",
            argv=mongod_argv(plan.mongod, layout.mongo_dbpath, ports.mongo),
            env=plain_env,
            log_name="mongod.log",
            ready=lambda: mongo_ping(ports.mongo),
            ready_timeout=90.0,
            stop_timeout=30.0,
            after_ready=lambda: bootstrap_auth(
                ports.mongo,
                plan.credentials,
                layout.mongo_dir / DATA_MARKER_NAME,
                plan.mongod_version,
            ),
            address=f"{LOOPBACK}:{ports.mongo}",
            starting_message=f"Starting MongoDB {plan.mongod_version}",
            ready_message="MongoDB ready (access control on)",
        ),
        ServiceSpec(
            name="Prefect server",
            argv=prefect_argv(ports.prefect),
            env=plain_env,
            log_name="prefect-server.log",
            ready=http_ready(f"http://{LOOPBACK}:{ports.prefect}/api/health"),
            ready_timeout=180.0,
            address=f"http://{LOOPBACK}:{ports.prefect}",
            starting_message="Starting Prefect server (SQLite)",
            ready_message="Prefect server ready",
        ),
    ]
    if not server.skip_migrations:
        steps.append(
            TaskSpec(
                name="Database migrations",
                argv=[sys.executable, "-m", "qdash.dbmodel.migration", "run", "--execute"],
                env=db_env,
                log_name="migrations.log",
                starting_message="Applying database migrations",
                done_message="Database migrations applied",
            )
        )
    steps.append(
        TaskSpec(
            name="First-run setup",
            argv=bootstrap_argv(layout, demo=local.demo),
            env=db_env,
            log_name="bootstrap.log",
            starting_message="Checking the local admin" + (" and demo chip" if local.demo else ""),
            done_message="Local admin" + (" and demo chip" if local.demo else "") + " ready",
        )
    )
    steps.append(
        ServiceSpec(
            name="QDash API/UI",
            argv=api_argv(api_server, plan.ui_dir, ports.api),
            env=api_env,
            log_name="server.log",
            ready=http_ready(f"{api_url}/api/health"),
            ready_timeout=180.0,
            address=api_url,
            starting_message="Starting QDash API" + (" and web UI" if plan.ui_dir else ""),
            ready_message="QDash API" + (" and web UI" if plan.ui_dir else "") + " ready",
        )
    )
    if plan.ui_checkout is not None and vite_port is not None:
        steps.append(
            vite_service(
                bun=plan.bun,
                checkout=plan.ui_checkout,
                host=server.host,
                url_host=host,
                port=vite_port,
                env=plain_env,
                api_url=api_url,
                ready=http_ready,
            )
        )
    if local.worker:
        steps.append(
            ServiceSpec(
                name="QDash worker",
                argv=[sys.executable, "-m", "qdash.runtime", "worker", "start"],
                env=db_env,
                # The worker writes its own worker.log there (RotatingFileHandler).
                log_name="worker-stdout.log",
                ready=lambda: True,
                stop_timeout=20.0,
                address=f"pool {DEFAULT_WORK_POOL}",
                starting_message="Starting QDash worker",
                ready_message="QDash worker started",
            )
        )
    return steps


def summary_from_state(
    state: InstanceState, states: Mapping[str, str] | None = None
) -> ui.InstanceSummary:
    """The services table for ``state``; ``states`` adds the State column."""
    endpoints: list[ui.Endpoint] = []
    for record in state.services:
        status = (states or {}).get(record.name, "")
        if record.name == "QDash API/UI":
            if state.ui:
                endpoints.append(ui.Endpoint("Web UI", record.address, record.pid, status))
            endpoints.append(ui.Endpoint("API", f"{record.address}/api", record.pid, status))
        elif record.name == VITE_SERVICE:
            endpoints.append(
                ui.Endpoint("Web UI (Vite, hot reload)", record.address, record.pid, status)
            )
        else:
            endpoints.append(ui.Endpoint(record.name, record.address, record.pid, status))
    if states is not None:
        supervisor = state.supervisor
        endpoints.append(
            ui.Endpoint("Supervisor", "-", supervisor.pid, states.get(supervisor.name, ""))
        )
    return ui.InstanceSummary(
        mode=state.mode, endpoints=tuple(endpoints), paths=tuple(state.paths.items())
    )


@contextlib.contextmanager
def stop_on_signals(event: threading.Event) -> Generator[None]:
    """Turn SIGINT and SIGTERM into ``event`` while the block runs (main thread only)."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous[signum] = signal.signal(signum, lambda _signum, _frame: event.set())
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def prepare(
    server: ServerOptions,
    local: LocalOptions,
    layout: InstanceLayout,
    ports: Ports,
    reporter: ConsoleReporter,
    cancelled: Callable[[], bool] = lambda: False,
) -> Plan:
    """Check the options and ports, resolve ``mongod``, and check its data directory.

    ``cancelled`` is the stop request (Ctrl-C): a mongod download stops at the next chunk.
    """
    from qdash.runtime.local_mongo import load_or_create_credentials
    from qdash.runtime.mongod import (
        DATA_MARKER_NAME,
        DataMarker,
        check_data_compatibility,
        format_version,
        mongod_version,
        read_data_marker,
        resolve_mongod,
        write_data_marker,
    )
    from qdash.runtime.server import resolve_ui_dir, validate_options

    validate_options(server)
    ui_checkout = managed_ui_checkout(server) if ports.ui_dev is not None else None
    # The managed Vite dev server serves the UI, so no built UI is looked for.
    ui_dir = None if ui_checkout is not None else resolve_ui_dir(server)
    bun = check_vite_tools(ui_checkout) if ui_checkout is not None else "bun"
    check_ports({PORT_NAMES[name]: port for name, port in ports.by_name().items()})

    reporter.step("Resolving mongod")
    resolved = resolve_mongod(
        local.mongod_path,
        on_download=lambda release: reporter.step(f"Downloading {release.url}"),
        cancelled=cancelled,
    )
    version = mongod_version(resolved.path)
    reporter.ok(f"mongod {format_version(version)}", f"{resolved.source}: {resolved.path}")

    layout.create()
    marker_path = layout.mongo_dir / DATA_MARKER_NAME
    marker = read_data_marker(marker_path)
    check_data_compatibility(layout.mongo_dbpath, marker, version)
    if marker is None:
        write_data_marker(marker_path, DataMarker(version=format_version(version)))
    credentials = load_or_create_credentials(layout.credentials_file)
    return Plan(
        layout, ports, resolved.path, format_version(version), credentials, ui_dir, ui_checkout, bun
    )


def _state(
    plan: Plan, mode: str, local: LocalOptions, records: list[ProcessRecord], instance_id: str
) -> InstanceState:
    layout = plan.layout
    pid = os.getpid()
    return InstanceState(
        mode=mode,
        home=str(layout.home),
        ephemeral=local.ephemeral,
        started_at=time.time(),
        supervisor=ProcessRecord("Supervisor", pid, process_started(pid)),
        services=records,
        ports=plan.ports.by_name(),
        paths={
            "Home": str(layout.home),
            "Data": str(layout.data_dir),
            "Logs": str(layout.logs_dir),
            "Credentials": f"{layout.credentials_file} (0600, not shown)",
            "Admin login": f"{layout.admin_credentials_file} (0600, not shown)",
            **(
                {"Demo": f"chip {DEMO_CHIP_ID} on {DEMO_BACKEND} (synthetic data, no hardware)"}
                if local.demo
                else {}
            ),
            "Not available": UNAVAILABLE_FEATURES,
        },
        ui=plan.ui_dir is not None,
        instance_id=instance_id,
    )


def _finish(layout: InstanceLayout, supervisor: Supervisor, reporter: ConsoleReporter) -> bool:
    """Remove ``server.json`` unless a process outlived SIGKILL; True when it was removed.

    A survivor, a service or the one-shot task the supervisor still retains, stays recorded
    in its records, so a later ``qdash server stop`` can find and stop it.
    """
    alive = [*supervisor.survivors, *([supervisor.task] if supervisor.task else [])]
    if alive:
        names = ", ".join(record.name for record in alive)
        reporter.fail(f"{names} still running; {layout.state_file} was kept")
        return False
    with contextlib.suppress(FileNotFoundError):
        layout.state_file.unlink()
    return True


def run_local_server(
    server: ServerOptions,
    local: LocalOptions,
    console: Console,
    *,
    version: str = "unknown",
    stop_event: threading.Event | None = None,
) -> int:
    """Run the local instance in the foreground; return the exit status.

    Raises :class:`qdash.runtime.server.ServerOptionsError` for invalid options. Any other
    startup failure is reported, rolled back, and returned as status 1.
    """
    from qdash.runtime.mongod import MongodError

    event = stop_event or threading.Event()
    mode = ui.MODE_EPHEMERAL if local.ephemeral else ui.MODE_PERSISTENT
    if local.ephemeral:
        home = Path(tempfile.mkdtemp(prefix="qdash-ephemeral-"))
    else:
        from qdash.runtime.paths import qdash_home

        home = (local.home or qdash_home()).expanduser().resolve()
    layout = InstanceLayout(home)
    reporter = ConsoleReporter(console)
    instance_id = uuid.uuid4().hex
    keep_home = False
    ui.print_banner(console, version, mode)
    try:
        with stop_on_signals(event), instance_lock(layout):
            vite = validate_vite_options(server, local.ui_dev_port)
            ports, notices = avoid_busy_defaults(
                resolve_ports(server, local, ui_dev=vite),
                explicit_ports(server, local, ui_dev=vite),
            )
            for notice in notices:
                reporter.warn(notice)
            try:
                plan = prepare(server, local, layout, ports, reporter, cancelled=event.is_set)
            except (MongodError, SupervisorError, OSError, subprocess.TimeoutExpired) as exc:
                reporter.fail(str(exc) or type(exc).__name__)
                return 1
            if event.is_set():
                reporter.fail("interrupted before the services started")
                return 1
            isolated = local.demo and local.ephemeral
            child_env = service_env(plan.layout, plan.ports, None, isolated_demo=isolated)
            backend, backend_notice = demo_default_backend(local, child_env)
            if backend_notice is not None:
                reporter.warn(backend_notice)
            plan = replace(plan, default_backend=backend)

            def record(records: list[ProcessRecord]) -> None:
                write_state(layout.state_file, _state(plan, mode, local, records, instance_id))

            supervisor = Supervisor(
                layout, build_steps(plan, server, local), reporter, event, on_change=record
            )
            record([])
            try:
                supervisor.start()
            except (SupervisorError, MongodError):
                keep_home = not _finish(layout, supervisor, reporter)
                return 1
            except Exception as exc:  # reported; start() has already rolled back
                reporter.fail(f"unexpected error: {type(exc).__name__}: {exc}")
                keep_home = not _finish(layout, supervisor, reporter)
                return 1
            # From here on the services run: whatever happens, they are stopped while the
            # lock is still held, before an ephemeral home is deleted.
            status = 0
            try:
                console.print()
                ui.print_summary(
                    console,
                    summary_from_state(
                        _state(plan, mode, local, supervisor.records(), instance_id)
                    ),
                    title="QDash is running. Press Ctrl-C to stop.",
                )
                print_dev_hints(console, server, plan)
                exited = supervisor.wait()
                if exited is not None:
                    reporter.fail(f"{exited} exited unexpectedly; see {layout.logs_dir}")
                    status = 1
            except Exception as exc:  # reported; the finally block stops the services
                reporter.fail(f"unexpected error: {type(exc).__name__}: {exc}")
                status = 1
            finally:
                reporter.step("Shutting down")
                try:
                    supervisor.shutdown()
                except Exception as exc:  # every service was still stopped; see shutdown()
                    reporter.fail(f"shutdown: {type(exc).__name__}: {exc}")
                    status = 1
                finished = _finish(layout, supervisor, reporter)
            if not finished:
                keep_home = True
                return 1
            reporter.ok("QDash stopped")
            return status
    except SupervisorError as exc:
        reporter.fail(str(exc))
        return 1
    finally:
        if local.ephemeral and keep_home:
            ui.warn(console, f"Ephemeral data kept in {home}: QDash processes are still running")
        elif local.ephemeral:
            shutil.rmtree(home, ignore_errors=True)
            ui.ok(console, "Ephemeral data deleted", str(home))


def dev_hints(
    server: ServerOptions, api_url: str, checkout: Path | None, vite_url: str | None = None
) -> list[str]:
    """What ``--dev`` reloads, and how to reach or run the web UI with hot reload.

    ``vite_url`` is the Vite dev server the instance runs; without it, a checkout gets the
    command to run one by hand.
    """
    if not server.dev:
        return []
    from qdash.runtime.server import UI_DEV_PORT, hmr_command

    hints = ["The API restarts when QDash or editable plugin sources change."]
    if vite_url is not None:
        hints.append(
            f"Web UI with hot reload: open {vite_url} (it calls the API at {api_url}/api)."
        )
    elif (
        checkout is not None and server.ui is not False and (checkout / "ui/package.json").is_file()
    ):
        hints += [
            f"Web UI with hot reload: run `{hmr_command(api_url)}` in {checkout}",
            f"then open http://localhost:{UI_DEV_PORT} (the API stays at {api_url}/api).",
        ]
    return hints


def print_dev_hints(console: Console, server: ServerOptions, plan: Plan) -> None:
    """Print :func:`dev_hints` for the running instance."""
    from qdash.runtime.server import checkout_root

    api_url = f"http://{url_host(server.host)}:{plan.ports.api}"
    from rich.markup import escape

    vite_url = None
    if plan.ui_checkout is not None and plan.ports.ui_dev is not None:
        vite_url = f"http://{url_host(server.host)}:{plan.ports.ui_dev}"
    for hint in dev_hints(server, api_url, checkout_root(), vite_url):
        console.print(f"  {escape(hint)}")
    if server.dev:
        console.print()


def server_status(home: Path, console: Console) -> int:
    """Print the instance in ``home``; 0 when it runs or is starting, 3 when it does not run.

    An unreadable ``server.json`` returns 1, whether or not a supervisor holds the lock.
    """
    layout = InstanceLayout(home)
    held = lock_is_held(layout)
    try:
        state = read_state(layout.state_file)
    except StateReadError as exc:
        if held:
            ui.fail(console, f"{exc}, while a QDash supervisor holds {layout.lock_file}")
        else:
            ui.fail(console, f"{exc}; no QDash supervisor is running")
        return 1
    if state is None:
        if held:
            ui.warn(
                console,
                f"A QDash server in {home} is starting (for example, downloading mongod) and "
                "has not recorded its processes yet",
            )
            return 0
        ui.warn(console, f"No local QDash server is recorded in {home}")
        return 3
    states = service_states(state)
    running = states.get(state.supervisor.name) == "running" or held
    ui.print_summary(
        console,
        summary_from_state(state, states),
        title="QDash is running" if running else "QDash is not running (stale state)",
    )
    return 0 if running else 3


def server_stop(home: Path, console: Console, *, timeout: float = 60.0) -> int:
    """Stop the instance in ``home``; 0 when it stopped or none was recorded, else 1."""
    layout = InstanceLayout(home)
    try:
        stopped = stop_instance(layout, ConsoleReporter(console), timeout=timeout)
    except SupervisorError as exc:
        ui.fail(console, str(exc))
        return 1
    if not stopped:
        ui.warn(console, f"No local QDash server is recorded in {home}")
        return 0
    ui.ok(console, "QDash stopped")
    return 0
