"""``qdash server start`` in local mode: MongoDB, Prefect, migrations, the API, Caddy, the worker.

Without Docker, the command runs every dependency itself, as children of one supervisor
(:mod:`qdash.runtime.supervisor`), in this order:

1. ``mongod``, the official MongoDB Community build (:mod:`qdash.runtime.binaries.mongod`), on a
   loopback port with access control and generated credentials
   (:mod:`qdash.runtime.local.mongo`).
2. ``prefect server start`` with its own ``PREFECT_HOME`` and SQLite database.
3. The database migrations, ``python -m qdash.dbmodel.migration run --execute``.
4. The first-run setup, ``python -m qdash.runtime.bootstrap`` (:mod:`qdash.runtime.bootstrap`):
   the local admin and its project on an empty database and, with ``--demo``, the
   ``qubex_emulator`` chip and tasks. It never overwrites existing users, projects, or chips.
5. ``qdash server start --external`` for the API, on a free loopback port.
6. With ``--dev`` in a source checkout, unless ``--no-ui`` or ``--ui-dir``: the Vite dev server
   (``bun run --cwd ui dev``) with hot reload, on a loopback port.
7. ``qdash-mcp`` (:mod:`qdash.runtime.local.mcp`), the remote MCP server, on a free loopback
   port, unless ``--no-mcp``, an external MCP server or Agent Runtime, or the next service.
8. ``qdash-agent-runtime`` (:mod:`qdash.runtime.local.agent_runtime`), the AI features and
   ``/mcp``, on a free loopback port, once a model credential is set and unless ``--no-agent``.
9. Caddy (:mod:`qdash.runtime.local.caddy`), the public port: the web UI at ``/``, the API at
   ``/api``, Prefect at ``/prefect``, and the remote MCP endpoint at ``/mcp``, with the routes
   of the Docker Compose stack.
10. ``qdash worker start``, unless ``--no-worker``.

``--no-proxy`` starts no Caddy: the API listens on the public port and serves the built web UI
itself, ``/prefect`` and ``/mcp`` are not served, and the managed Vite is a second public port whose origin
the API allows (CORS).

Ctrl-C or SIGTERM stops them in reverse order. ``--ephemeral`` runs the same stack in a new
temporary home that is deleted on exit and, by default, on free ports chosen by the OS.
``--ephemeral --demo`` also keeps the host's hardware configuration and credentials (see
:data:`qdash.runtime.local.env.DEMO_DROPPED_PREFIXES`) out of every child. Every service listens
on ``127.0.0.1`` except Caddy, or the API and the Vite dev server with ``--no-proxy``, which
follow ``--host``.
"""

from __future__ import annotations

import contextlib
import json
import os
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

from qdash.common.capabilities import AGENT_RUNTIME_URL_ENV
from qdash.runtime import console as ui
from qdash.runtime.binaries.vite import (
    VITE_SERVICE,
    api_env_for_vite,
    check_vite_tools,
    managed_ui_checkout,
    validate_vite_options,
    vite_service,
)
from qdash.runtime.dev_reload import WorkerReload
from qdash.runtime.instance import (
    InstanceLayout,
    InstanceState,
    StateReadError,
    SupervisorError,
    delete_home,
    instance_lock,
    lock_is_held,
    read_state,
    write_state,
)
from qdash.runtime.local.agent_runtime import (
    AGENT_RUNTIME_SERVICE,
    AgentRuntimePlan,
    agent_runtime_service,
    agent_serves_mcp,
    load_or_create_agent_token,
    prepare_agent_runtime,
    runs_managed_agent_runtime,
    starts_managed_agent_runtime,
    unreleased_agent_runtime,
)
from qdash.runtime.local.caddy import (
    PROXIED_API_SERVICE,
    ProxyPlan,
    caddy_service,
    prepare_proxy,
    proxied_endpoints,
)
from qdash.runtime.local.env import (
    DEMO_BACKEND,
    LOOPBACK,
    explicit_ports,
    instance_environ,
    public_port_from_env,
    service_env,
    ui_dev_port_from_env,
    worker_env,
)
from qdash.runtime.local.mcp import (
    MCP_SERVICE,
    McpPlan,
    external_mcp_env,
    external_mcp_upstream,
    mcp_service,
    prepare_mcp,
    runs_managed_mcp,
)
from qdash.runtime.port_lock import PortLock, PortReservedError, port_reserved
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

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from rich.console import Console
    from rich.progress import Progress

    from qdash.runtime.local.mongo import MongoCredentials
    from qdash.runtime.server import ServerOptions

DEFAULT_API_PORT = 5714
"""The public port of a managed instance, as Docker Compose publishes Caddy (``QDASH_PORT``).

``--external`` and the API container bind ``API_PORT``, 5715 by default, instead."""
DEFAULT_PREFECT_PORT = 4200
DEFAULT_MONGO_PORT = 27018
"""Not 27017, so the local runtime never collides with a system or Compose MongoDB."""
DEFAULT_WORK_POOL = "user-flows-pool"
"""As in ``qdash.common.work_pools``; repeated so the summary imports no workflow code."""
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

PORT_NAMES = {
    "api": "QDash API/UI",
    "api_internal": PROXIED_API_SERVICE,
    "prefect": "Prefect server",
    "mongo": "MongoDB",
    "ui_dev": VITE_SERVICE,
    "mcp_internal": MCP_SERVICE,
    "agent_internal": AGENT_RUNTIME_SERVICE,
}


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
    """Set up the ``qubex_emulator`` demo chip and make it the default backend."""
    ui_dev_port: int | None = None
    """The port of the managed Vite dev server (``--dev`` in a source checkout)."""
    proxy: bool = True
    """Serve the web UI, the API, and Prefect behind the managed Caddy."""
    caddy_path: str | None = None
    mcp: bool = True
    """Serve ``/mcp`` with ``qdash-mcp`` or the Agent Runtime, unless with an external server."""
    mcp_path: str | None = None
    mcp_port: int | None = None
    agent: bool = True
    """Run the Agent Runtime once a model credential is set, unless an external one is."""
    agent_path: str | None = None
    agent_port: int | None = None
    show_login: bool | None = None
    """True shows the login of a disposable dev instance, False never shows one, and None shows
    a generated admin login once, on the start that created it."""

    @property
    def isolated_demo(self) -> bool:
        """``--ephemeral --demo``, which keeps the host's services and credentials out."""
        return self.demo and self.ephemeral


@dataclass(frozen=True)
class Ports:
    """The ports of one instance; ``ui_dev`` only when it runs the Vite dev server."""

    api: int
    """The public port: Caddy's, or the API's own with ``--no-proxy``."""
    prefect: int
    mongo: int
    ui_dev: int | None = None
    api_internal: int | None = None
    """The loopback port of the API behind Caddy; None with ``--no-proxy``."""
    mcp_internal: int | None = None
    """The loopback port of the managed ``qdash-mcp``; None when it does not run."""
    agent_internal: int | None = None
    """The loopback port of the managed Agent Runtime; None when it does not run."""

    def by_name(self) -> dict[str, int]:
        ports = {"api": self.api, "prefect": self.prefect, "mongo": self.mongo}
        if self.ui_dev is not None:
            ports["ui_dev"] = self.ui_dev
        if self.api_internal is not None:
            ports["api_internal"] = self.api_internal
        if self.mcp_internal is not None:
            ports["mcp_internal"] = self.mcp_internal
        if self.agent_internal is not None:
            ports["agent_internal"] = self.agent_internal
        return ports


class ConsoleReporter:
    """A :class:`qdash.runtime.supervisor.Reporter` that prints through ``console``."""

    def __init__(self, console: Console, *, starting: bool = False) -> None:
        self.console = console
        self.starting = starting
        self.progress: Progress | None = None

    def stop_progress(self) -> None:
        if self.progress is not None:
            self.progress.stop()
            self.progress = None

    def step(self, message: str) -> None:
        self.stop_progress()
        if self.starting:
            self.progress = ui.startup_progress(self.console, message)
        if self.progress is None:
            ui.step(self.console, message)

    def ok(self, message: str, detail: str = "") -> None:
        self.stop_progress()
        ui.ok(self.console, message, detail)

    def warn(self, message: str) -> None:
        self.stop_progress()
        ui.warn(self.console, message)

    def fail(self, message: str) -> None:
        self.starting = False
        self.stop_progress()
        ui.fail(self.console, message)


def resolve_ports(
    server: ServerOptions,
    local: LocalOptions,
    environ: Mapping[str, str] | None = None,
    *,
    pick: Callable[[], int] = free_port,
    ui_dev: bool = False,
) -> Ports:
    """Explicit ports win. Ephemeral instances pick free ports, persistent ones the defaults.

    The public (API) port follows ``--port``, then ``QDASH_PORT``, then the legacy
    ``API_PORT``, in both modes; ``MONGO_PORT`` is not read,
    because in an existing ``.env`` it names the Compose MongoDB. ``ui_dev`` adds the port of
    the managed Vite dev server, which also follows ``UI_DEV_PORT``. With the proxy, the API
    port is Caddy's, and the API itself always gets a free loopback port, as does the managed
    ``qdash-mcp`` unless ``--mcp-port`` names one, and the Agent Runtime unless ``--agent-port``
    does.
    """
    from qdash.runtime.server import UI_DEV_PORT

    api_port = server.port if server.port is not None else public_port_from_env(environ)
    ui_dev_port = None
    if ui_dev:
        ui_dev_port = local.ui_dev_port or ui_dev_port_from_env(environ)
    given = instance_environ(
        os.environ if environ is None else environ, isolated_demo=local.isolated_demo
    )
    managed_agent = starts_managed_agent_runtime(
        given, agent_enabled=local.agent, agent_path=local.agent_path
    )
    managed_mcp = runs_managed_mcp(
        given, proxy=local.proxy, mcp=local.mcp, managed_agent=managed_agent
    )
    prefect_port, mongo_port = local.prefect_port, local.mongo_port
    if not local.ephemeral:
        api_port = api_port or DEFAULT_API_PORT
        prefect_port = prefect_port or DEFAULT_PREFECT_PORT
        mongo_port = mongo_port or DEFAULT_MONGO_PORT
        if ui_dev:
            ui_dev_port = ui_dev_port or UI_DEV_PORT
    taken = {
        port
        for port in (
            api_port,
            prefect_port,
            mongo_port,
            ui_dev_port,
            local.mcp_port,
            local.agent_port,
        )
        if port is not None
    }

    def unique() -> int:
        """A free port that no other service of this instance has."""
        for _attempt in range(50):
            port = pick()
            if port not in taken:
                taken.add(port)
                return port
        msg = "could not find a free loopback port"
        raise SupervisorError(msg)

    return Ports(
        api=api_port or unique(),
        prefect=prefect_port or unique(),
        mongo=mongo_port or unique(),
        ui_dev=(ui_dev_port or unique()) if ui_dev else None,
        api_internal=unique() if local.proxy else None,
        mcp_internal=(local.mcp_port or unique()) if managed_mcp else None,
        agent_internal=(local.agent_port or unique()) if managed_agent else None,
    )


FALLBACK_SCAN = 100
"""How many ports above a busy default are tried before asking the OS for any free one."""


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


@contextlib.contextmanager
def reserve_ports(
    chosen: Ports, explicit: set[str]
) -> Generator[tuple[Ports, list[str], PortLock]]:
    """Reserve every port for the block; yield the ports, the notices, and the API port's lock.

    Another instance may reserve a port after :func:`avoid_busy_defaults` found it free. A port
    the user did not choose then counts as busy, and the selection runs again; one the user chose
    raises :class:`qdash.runtime.port_lock.PortReservedError`.
    """
    held: dict[int, PortLock] = {}
    lost: set[int] = set()

    def in_use(port: int) -> bool:
        return port not in held and (port in lost or port_in_use(port) or port_reserved(port))

    def reserve(ports: Ports) -> bool:
        for name, port in ports.by_name().items():
            if port in held:
                continue
            lock = PortLock(port)
            try:
                lock.acquire()
            except PortReservedError:
                if name in explicit:
                    raise
                lost.add(port)
                return False
            held[port] = lock
        return True

    try:
        ports, notices = avoid_busy_defaults(chosen, explicit, in_use=in_use)
        while not reserve(ports):
            ports, notices = avoid_busy_defaults(chosen, explicit, in_use=in_use)
        # A busy default freed before the last selection is chosen again; its stand-in is not.
        for port in held.keys() - set(ports.by_name().values()):
            held.pop(port).release()
        yield ports, notices, held[ports.api]
    finally:
        for lock in held.values():
            lock.release()


def connect_host(host: str) -> str:
    """The address a local client uses for a server bound to ``host``."""
    return LOOPBACK if host in {"0.0.0.0", "::", ""} else host  # noqa: S104 - comparison


def url_host(host: str) -> str:
    """The host part of a URL for a server bound to ``host``: IPv6 literals in brackets."""
    address = connect_host(host)
    if ":" in address and not address.startswith("["):
        return f"[{address}]"
    return address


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
    ephemeral demo, or an unset ``DEFAULT_BACKEND``, uses :data:`DEMO_BACKEND`
    (``qubex_emulator``). An explicit ``DEFAULT_BACKEND`` is kept when ``available(env)``,
    :func:`available_backends` by default, lists it, and replaced with :data:`DEMO_BACKEND`
    when it does not, such as ``qubex`` from a Compose ``.env`` on a host without the Qubex
    plugin, which would leave the demo without a backend to run on. When the backends cannot
    be listed, the explicit value is kept.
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
        "--workers", str(server.workers or 1),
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


def bootstrap_argv(layout: InstanceLayout, *, demo: bool, workflow: bool = False) -> list[str]:
    """``python -m qdash.runtime.bootstrap`` for the instance in ``layout``."""
    argv = [
        sys.executable, "-m", "qdash.runtime.bootstrap",
        "--credentials-file", str(layout.admin_credentials_file),
    ]  # fmt: skip
    if demo:
        argv.append("--demo")
        if workflow:
            argv.append("--demo-workflow")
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
    proxy: ProxyPlan | None = None
    """The managed Caddy, with ``ports.api_internal``; None with ``--no-proxy``."""
    mcp: McpPlan | None = None
    """The managed ``qdash-mcp``, with ``ports.mcp_internal``; None when it does not run."""
    agent: AgentRuntimePlan | None = None
    """The managed Agent Runtime, with ``ports.agent_internal``; None when it does not run."""
    port_lock: PortLock | None = None
    """The reservation of ``ports.api`` that :func:`run_local_server` holds for Caddy."""

    @property
    def agent_mcp(self) -> bool:
        """Whether the managed Agent Runtime serves ``/mcp``."""
        return self.agent is not None and self.agent.serves_mcp

    @property
    def managed_mcp(self) -> bool:
        """Whether this instance serves ``/mcp`` itself."""
        return self.mcp is not None or self.agent_mcp


def build_steps(plan: Plan, server: ServerOptions, local: LocalOptions) -> list[Step]:
    """The startup steps, in order."""
    from qdash.runtime.binaries.mongod import DATA_MARKER_NAME
    from qdash.runtime.local.mongo import bootstrap_auth, mongo_ping, mongod_argv

    layout, ports = plan.layout, plan.ports
    vite_port = ports.ui_dev if plan.ui_checkout is not None else None
    host = url_host(server.host)
    plain_env, db_env = (
        service_env(
            layout,
            ports,
            credentials,
            dev=server.dev,
            ui_port=vite_port,
            isolated_demo=local.isolated_demo,
            proxy=plan.proxy is not None,
            managed_mcp=plan.managed_mcp,
            public_host=host,
        )
        for credentials in (None, plan.credentials)
    )
    if plan.default_backend is not None:
        db_env["DEFAULT_BACKEND"] = plan.default_backend
    elif local.demo and not db_env.get("DEFAULT_BACKEND", "").strip():
        db_env["DEFAULT_BACKEND"] = DEMO_BACKEND
    public_url = f"http://{host}:{ports.api}"
    api_url, api_port, api_ui_dir = public_url, ports.api, plan.ui_dir
    api_env = dict(db_env)
    api_server = server
    if plan.proxy is not None:
        if ports.api_internal is None:
            msg = "the API behind Caddy needs a port of its own"
            raise SupervisorError(msg)
        api_port, api_ui_dir = ports.api_internal, None
        api_url = f"http://{LOOPBACK}:{api_port}"
        api_server = replace(server, host=LOOPBACK, ui=False, ui_dir=None)
        # uvicorn takes the browser's scheme from Caddy's X-Forwarded-Proto only when it
        # trusts the peer; an inherited value could name another proxy.
        api_env["FORWARDED_ALLOW_IPS"] = LOOPBACK
    elif vite_port is not None:
        # The managed Vite serves the UI; the API serves only /api, for that Vite's origin.
        api_server = replace(server, ui=False)
        api_env = api_env_for_vite(db_env, host, vite_port)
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
    demo_workflow = server.dev and local.isolated_demo and local.worker
    setup = "Local admin"
    if local.demo:
        setup += ", demo chip and workflow" if demo_workflow else " and demo chip"
    steps.append(
        TaskSpec(
            name="First-run setup",
            argv=bootstrap_argv(layout, demo=local.demo, workflow=demo_workflow),
            env=db_env,
            log_name="bootstrap.log",
            starting_message=f"Checking the {setup.lower()}",
            done_message=f"{setup} ready",
        )
    )
    steps.append(
        ServiceSpec(
            name="QDash API/UI" if plan.proxy is None else PROXIED_API_SERVICE,
            argv=api_argv(api_server, api_ui_dir, api_port),
            env=api_env,
            log_name="server.log",
            ready=http_ready(f"{api_url}/api/health"),
            ready_timeout=180.0,
            address=api_url,
            starting_message="Starting QDash API" + (" and web UI" if api_ui_dir else ""),
            ready_message="QDash API" + (" and web UI" if api_ui_dir else "") + " ready",
        )
    )
    if plan.ui_checkout is not None and vite_port is not None:
        steps.append(
            vite_service(
                bun=plan.bun,
                checkout=plan.ui_checkout,
                host=server.host if plan.proxy is None else LOOPBACK,
                url_host=host if plan.proxy is None else LOOPBACK,
                port=vite_port,
                env=plain_env,
                api_url=api_url if plan.proxy is None else "",
                ready=http_ready,
            )
        )
    if plan.agent is not None:
        if ports.agent_internal is None:
            msg = "the managed Agent Runtime needs a port of its own"
            raise SupervisorError(msg)
        steps.append(
            agent_runtime_service(
                plan.agent,
                layout,
                base_env=plain_env,
                api_port=api_port,
                public_url=public_url,
                agent_port=ports.agent_internal,
                ready=http_ready,
            )
        )
    if plan.proxy is not None:
        # Only an Agent Runtime the user names is an upstream of /mcp by its address; whether the
        # managed one serves it is mcp_port, so --no-mcp holds for it too.
        caddy_base = dict(plain_env)
        if plan.agent is not None:
            del caddy_base[AGENT_RUNTIME_URL_ENV]
        if plan.mcp is not None:
            if ports.mcp_internal is None:
                msg = "the managed qdash-mcp needs a port of its own"
                raise SupervisorError(msg)
            steps.append(
                mcp_service(
                    plan.mcp,
                    base_env=plain_env,
                    api_port=api_port,
                    public_url=public_url,
                    mcp_port=ports.mcp_internal,
                    ready=http_ready,
                )
            )
        steps.append(
            caddy_service(
                plan.proxy,
                layout,
                base_env=caddy_base,
                host=server.host,
                public_url=public_url,
                port=ports.api,
                api_port=api_port,
                prefect_port=ports.prefect,
                ui_dir=plan.ui_dir,
                vite_port=vite_port,
                mcp_port=ports.agent_internal if plan.agent_mcp else ports.mcp_internal,
                ready=http_ready,
                port_lock=plan.port_lock,
                watch=server.dev,
            )
        )
    if local.worker:
        w_env = worker_env(db_env)
        steps.append(
            ServiceSpec(
                name="QDash worker",
                reload_requested=WorkerReload(w_env) if server.dev else None,
                argv=[sys.executable, "-m", "qdash.runtime", "worker", "start"],
                env=w_env,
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
    proxied = proxied_endpoints(state, states or {})
    endpoints: list[ui.Endpoint] = proxied or []
    for record in state.services if proxied is None else ():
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


def _prepare_managed_mcp(
    local: LocalOptions, reporter: ConsoleReporter, cancelled: Callable[[], bool]
) -> McpPlan | None:
    """The ``qdash-mcp`` to run, or None, with a warning, for a QDash build without a release.

    A source checkout or a beta has no binary to download. Only ``/mcp`` is missing then, so the
    start goes on, unless ``--mcp-port`` asked for the server.
    """
    from qdash.runtime.binaries.mcp import unreleased_problem

    problem = unreleased_problem(local.mcp_path, os.environ)
    if problem is None:
        return prepare_mcp(local.mcp_path, reporter, cancelled=cancelled)
    if local.mcp_port is not None:
        raise problem
    if local.ephemeral or os.environ.get("QDASH_LAB_MODE") == "1":
        ui.step(
            reporter.console,
            "Optional remote MCP is off for this build (use --mcp-path to enable it)",
        )
    else:
        reporter.warn(f"Starting without the remote MCP endpoint (/mcp): {problem}")
    return None


def _prepare_managed_agent(
    local: LocalOptions,
    ports: Ports,
    environ: Mapping[str, str],
    reporter: ConsoleReporter,
    cancelled: Callable[[], bool],
) -> AgentRuntimePlan | None:
    """The Agent Runtime to run, with a port in ``ports``, or None.

    A QDash build without a release has no binary to download. Only the AI features are missing
    then, so the start goes on with a warning, or for a temporary instance a note, unless
    ``--agent-port`` asked for the server.
    """
    if ports.agent_internal is not None:
        serves_mcp = agent_serves_mcp(environ, proxy=local.proxy, mcp=local.mcp)
        return prepare_agent_runtime(
            local.agent_path,
            reporter,
            environ=environ,
            serves_mcp=serves_mcp,
            cancelled=cancelled,
        )
    problem = unreleased_agent_runtime(
        environ, agent_enabled=local.agent, agent_path=local.agent_path
    )
    if problem is None:
        return None
    if local.agent_port is not None:
        raise problem
    if local.ephemeral or os.environ.get("QDASH_LAB_MODE") == "1":
        ui.step(
            reporter.console,
            "Optional Agent Runtime is off for this build (use --agent-path to enable it)",
        )
    else:
        reporter.warn(f"Starting without the Agent Runtime (AI features): {problem}")
    return None


def _warn_unused_options(
    local: LocalOptions, ports: Ports, environ: Mapping[str, str], reporter: ConsoleReporter
) -> None:
    """Name the ``--mcp-*`` and ``--agent-*`` options that this start does not use."""
    external_agent = bool(environ.get(AGENT_RUNTIME_URL_ENV, "").strip())
    if local.agent_path is not None or local.agent_port is not None:
        if external_agent:
            reporter.warn(
                f"{AGENT_RUNTIME_URL_ENV} names the Agent Runtime; --agent-path and --agent-port "
                "are not used"
            )
        elif not runs_managed_agent_runtime(
            environ, agent_enabled=local.agent, agent_path=local.agent_path
        ):
            reporter.warn(
                "No Agent Runtime starts, so --agent-port is not used: set a model credential "
                "such as OPENAI_API_KEY, or pass --agent-path"
            )
    if local.proxy and (local.mcp_path is not None or local.mcp_port is not None):
        serving = external_mcp_env(environ)
        if serving is None and ports.agent_internal is not None:
            serving = "The managed Agent Runtime"
        if serving is not None:
            reporter.warn(f"{serving} serves /mcp; --mcp-path and --mcp-port are not used")


def prepare(
    server: ServerOptions,
    local: LocalOptions,
    layout: InstanceLayout,
    ports: Ports,
    reporter: ConsoleReporter,
    cancelled: Callable[[], bool] = lambda: False,
) -> Plan:
    """Check the options and ports, resolve the binaries, check the data directory.

    ``cancelled`` is the stop request (Ctrl-C): a download stops at the next chunk.
    """
    from qdash.runtime.binaries.mongod import (
        DATA_MARKER_NAME,
        DataMarker,
        check_data_compatibility,
        format_version,
        mongod_version,
        read_data_marker,
        resolve_mongod,
        write_data_marker,
    )
    from qdash.runtime.local.mongo import load_or_create_credentials
    from qdash.runtime.server import resolve_ui_dir, validate_options

    validate_options(server)
    if server.dev and not local.isolated_demo:
        # Uvicorn can only watch directories that exist when the API starts.
        layout.config_override_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    ui_checkout = managed_ui_checkout(server) if ports.ui_dev is not None else None
    # The managed Vite dev server serves the UI, so no built UI is looked for.
    ui_dir = None if ui_checkout is not None else resolve_ui_dir(server)
    bun = check_vite_tools(ui_checkout) if ui_checkout is not None else "bun"
    check_ports({PORT_NAMES[name]: port for name, port in ports.by_name().items()})
    environ = instance_environ(os.environ, isolated_demo=local.isolated_demo)
    if local.proxy:
        # Refuses an unusable address before anything is downloaded.
        external_mcp_upstream(environ)
    _warn_unused_options(local, ports, environ, reporter)

    reporter.step("Resolving mongod")
    resolved = resolve_mongod(
        local.mongod_path,
        on_download=lambda release: reporter.step(f"Downloading {release.url}"),
        cancelled=cancelled,
    )
    version = mongod_version(resolved.path)
    reporter.ok(f"mongod {format_version(version)}", f"{resolved.source}: {resolved.path}")
    proxy = None
    if local.proxy:
        proxy = prepare_proxy(
            local.caddy_path, reporter, dev=ui_checkout is not None, cancelled=cancelled
        )
    mcp = None
    if ports.mcp_internal is not None:
        mcp = _prepare_managed_mcp(local, reporter, cancelled)
        if mcp is None:
            ports = replace(ports, mcp_internal=None)
    agent = _prepare_managed_agent(local, ports, environ, reporter, cancelled)

    layout.create()
    marker_path = layout.mongo_dir / DATA_MARKER_NAME
    marker = read_data_marker(marker_path)
    check_data_compatibility(layout.mongo_dbpath, marker, version)
    if marker is None:
        write_data_marker(marker_path, DataMarker(version=format_version(version)))
    credentials = load_or_create_credentials(layout.credentials_file)
    if agent is not None:
        load_or_create_agent_token(layout.agent_token_file)
    return Plan(
        layout=layout,
        ports=ports,
        mongod=resolved.path,
        mongod_version=format_version(version),
        credentials=credentials,
        ui_dir=ui_dir,
        ui_checkout=ui_checkout,
        bun=bun,
        proxy=proxy,
        mcp=mcp,
        agent=agent,
    )


def unavailable_features(plan: Plan, local: LocalOptions) -> str | None:
    """What this instance does not serve, by the environment its API gets; None when nothing."""
    from qdash.common.capabilities import format_unavailable_features, resolve_runtime_capabilities

    env = service_env(
        plan.layout,
        plan.ports,
        None,
        isolated_demo=local.isolated_demo,
        proxy=plan.proxy is not None,
        managed_mcp=plan.managed_mcp,
    )
    return format_unavailable_features(resolve_runtime_capabilities(env))


def _state(
    plan: Plan, mode: str, local: LocalOptions, records: list[ProcessRecord], instance_id: str
) -> InstanceState:
    layout = plan.layout
    unavailable = unavailable_features(plan, local)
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
                {"Demo": f"chip {DEMO_CHIP_ID} on {DEMO_BACKEND} (simulated, no hardware)"}
                if local.demo
                else {}
            ),
            **({"Not available": unavailable} if unavailable is not None else {}),
        },
        ui=plan.ui_dir is not None,
        agent_mcp=plan.agent_mcp,
        instance_id=instance_id,
    )


def _show_dev_login(
    console: Console, server: ServerOptions, local: LocalOptions, layout: InstanceLayout
) -> None:
    """Only the interactive startup terminal may receive a disposable, generated login."""
    if not (local.show_login is True and local.ephemeral and server.dev and console.file.isatty()):
        return
    if server.host not in {"127.0.0.1", "::1", "localhost"} or "CI" in os.environ:
        return
    from qdash.runtime.bootstrap import BootstrapError, read_admin_credentials

    try:
        login = read_admin_credentials(layout.admin_credentials_file)
    except (BootstrapError, OSError):
        ui.warn(console, "Could not read the temporary admin login")
        return
    if login is not None:
        console.print(f"  User ID      {login.username}", markup=False)
        console.print(f"  Password     {login.password}", markup=False)
        console.print()


def _show_initial_login(console: Console, layout: InstanceLayout) -> None:
    """Show the admin login this start generated, on an interactive terminal only.

    The caller checks that this start wrote the credentials file. The password goes to
    ``console`` alone, never through the reporter, the instance state, or a log.
    """
    # Not console.is_terminal, which follows the colour preference such as NO_COLOR.
    if not console.file.isatty() or "CI" in os.environ:
        return
    from qdash.runtime.bootstrap import BootstrapError, read_admin_credentials

    try:
        login = read_admin_credentials(layout.admin_credentials_file)
    except (BootstrapError, OSError):
        ui.warn(console, f"Could not read the admin login in {layout.admin_credentials_file}")
        return
    if login is None:
        return
    console.print("  Initial admin login (shown only this once)")
    console.print(f"  User ID      {login.username}", markup=False)
    console.print(f"  Password     {login.password}", markup=False)
    console.print("  Change the password in Settings after you sign in.")
    console.print()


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
    from qdash.runtime.binaries.mongod import MongodError
    from qdash.runtime.server import validate_managed_options

    validate_managed_options(server)
    event = stop_event or threading.Event()
    mode = ui.MODE_EPHEMERAL if local.ephemeral else ui.MODE_PERSISTENT
    if local.ephemeral:
        home = Path(tempfile.mkdtemp(prefix="qdash-ephemeral-"))
    else:
        from qdash.runtime.paths import qdash_home

        home = (local.home or qdash_home()).expanduser().resolve()
    layout = InstanceLayout(home)
    reporter = ConsoleReporter(console, starting=True)
    instance_id = uuid.uuid4().hex
    keep_home = False
    ui.print_banner(console, version, mode, dev=server.dev)
    try:
        with (
            stop_on_signals(event),
            instance_lock(layout),
            contextlib.ExitStack() as reservations,
        ):
            vite = validate_vite_options(server, local.ui_dev_port, proxy=local.proxy)
            # Held from the first check of the ports until every service has stopped.
            ports, notices, port_lock = reservations.enter_context(
                reserve_ports(
                    resolve_ports(server, local, ui_dev=vite),
                    explicit_ports(server, local, ui_dev=vite),
                )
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
            child_env = service_env(
                plan.layout, plan.ports, None, isolated_demo=local.isolated_demo
            )
            backend, backend_notice = demo_default_backend(local, child_env)
            if backend_notice is not None:
                reporter.warn(backend_notice)
            plan = replace(plan, default_backend=backend, port_lock=port_lock)

            def record(records: list[ProcessRecord]) -> None:
                write_state(layout.state_file, _state(plan, mode, local, records, instance_id))

            supervisor = Supervisor(
                layout,
                build_steps(plan, server, local),
                reporter,
                event,
                on_change=record,
                ephemeral=local.ephemeral,
            )
            record([])
            # The bootstrap step writes this file only when it generates the local admin.
            had_admin_login = layout.admin_credentials_file.exists()
            try:
                supervisor.start()
            except (SupervisorError, MongodError):
                keep_home = not _finish(layout, supervisor, reporter)
                return 1
            except Exception as exc:  # reported; start() has already rolled back
                reporter.fail(f"unexpected error: {type(exc).__name__}: {exc}")
                keep_home = not _finish(layout, supervisor, reporter)
                return 1
            reporter.starting = False
            reporter.stop_progress()
            # From here on the services run: whatever happens, they are stopped while the
            # lock is still held, before an ephemeral home is deleted.
            status = 0
            try:
                console.print()
                state = _state(plan, mode, local, supervisor.records(), instance_id)
                summary = summary_from_state(state)
                lab = server.dev and os.environ.get("QDASH_LAB_MODE") == "1"
                if (local.ephemeral or lab) and plan.ui_checkout is not None:
                    ui.print_dev_summary(
                        console,
                        summary,
                        home=str(layout.home),
                        login=str(layout.admin_credentials_file.relative_to(layout.home)),
                        demo=state.paths.get("Demo"),
                        persistent=not local.ephemeral,
                    )
                else:
                    ui.print_summary(
                        console, summary, title="QDash is running. Press Ctrl-C to stop."
                    )
                    print_dev_hints(console, server, plan)
                if local.show_login is True:
                    _show_dev_login(console, server, local, layout)
                elif local.show_login is None and not had_admin_login:
                    _show_initial_login(console, layout)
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
        reporter.stop_progress()
        if local.ephemeral and keep_home:
            ui.warn(console, f"Ephemeral data kept in {home}: QDash processes are still running")
        elif local.ephemeral and delete_home(home):
            ui.ok(console, "Ephemeral data deleted", str(home))
        elif local.ephemeral:
            ui.warn(console, f"Ephemeral data could not be deleted: remove {home} yourself")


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

    hints = ["The API reloads QDash and editable plugin sources and YAML configuration."]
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
        vite_port = plan.ports.ui_dev if plan.proxy is None else plan.ports.api
        vite_url = f"http://{url_host(server.host)}:{vite_port}"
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
