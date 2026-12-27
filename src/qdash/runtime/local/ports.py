"""The ports of a managed local instance: their defaults, selection, and reservation.

:func:`resolve_ports` turns the options into one port per service, :func:`avoid_busy_defaults`
moves the ports the user did not choose off busy ones, and :func:`reserve_ports` holds them while
the instance (:mod:`qdash.runtime.local.runner`) runs.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.runtime.binaries.vite import VITE_SERVICE
from qdash.runtime.instance import SupervisorError
from qdash.runtime.local.agent_runtime import AGENT_RUNTIME_SERVICE, starts_managed_agent_runtime
from qdash.runtime.local.caddy import PROXIED_API_SERVICE
from qdash.runtime.local.env import (
    LOOPBACK,
    instance_environ,
    public_port_from_env,
    ui_dev_port_from_env,
)
from qdash.runtime.local.mcp import MCP_SERVICE, runs_managed_mcp
from qdash.runtime.port_lock import PortLock, PortReservedError, port_reserved
from qdash.runtime.processes import free_port, port_in_use

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from qdash.runtime.local.runner import LocalOptions
    from qdash.runtime.server import ServerOptions

DEFAULT_API_PORT = 5714
"""The public port of a managed instance, as Docker Compose publishes Caddy (``QDASH_PORT``).

``--external`` and the API container bind ``API_PORT``, 5715 by default, instead."""
DEFAULT_PREFECT_PORT = 4200
DEFAULT_MONGO_PORT = 27018
"""Not 27017, so the local runtime never collides with a system or Compose MongoDB."""
FALLBACK_SCAN = 100
"""How many ports above a busy default are tried before asking the OS for any free one."""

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


def avoid_busy_defaults(
    ports: Ports,
    explicit: set[str],
    *,
    in_use: Callable[[int], bool] = port_in_use,
    pick: Callable[[], int] = free_port,
) -> tuple[Ports, list[str]]:
    """Move each port the user did not choose off a busy or shared port; return the notices.

    A busy default moves to the next free port above it, never onto another service's port.
    A port the user chose is kept as given, so :func:`qdash.runtime.supervisor.check_ports`
    fails on it instead.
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
