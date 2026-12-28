"""The Caddy that serves a managed local instance from one public port.

Unless ``--no-proxy``, the local runtime (:mod:`qdash.runtime.local.runner`) runs the official Caddy
(:mod:`qdash.runtime.binaries.caddy`) as its last service before the worker, with the
``config/caddy`` files of the Docker Compose stack, unchanged. Caddy listens on ``--host`` and the public port
and serves the web UI at ``/``, the API at ``/api``, and Prefect at ``/prefect`` after a QDash
access check, and the remote MCP endpoint at ``/mcp`` (:mod:`qdash.runtime.local.mcp`); the API,
Prefect, ``qdash-mcp``, and the Agent Runtime listen on loopback only. The environment tells the
Caddyfiles where this instance's upstreams and files are, so instances share nothing.

With ``--dev`` and a managed Vite dev server, ``Caddyfile.dev`` takes the place of
``Caddyfile``: the UI is that Vite instead of a build.

``/mcp`` goes to the server that ``QDASH_MCP_URL`` names, else to the external Agent Runtime
that ``PI_AGENT_RUNTIME_URL`` names, such as the Agent Runtime container, else to the managed
Agent Runtime or ``qdash-mcp`` (:func:`mcp_upstream`). Without any of them, it goes to this instance's own API,
which answers 404, so the bearer tokens it carries never leave the instance.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime import console as ui
from qdash.runtime.binaries.caddy import CaddyError
from qdash.runtime.binaries.vite import VITE_SERVICE, WILDCARD_HOSTS
from qdash.runtime.local.agent_runtime import AGENT_RUNTIME_SERVICE
from qdash.runtime.local.env import LOOPBACK, PREFECT_SERVE_BASE
from qdash.runtime.local.mcp import MCP_PATH, MCP_SERVICE, external_mcp_upstream
from qdash.runtime.port_lock import PortLock
from qdash.runtime.supervisor import ServiceSpec, StartupError, check_ports

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.runtime.instance import InstanceLayout, InstanceState
    from qdash.runtime.supervisor import Reporter

CADDY_SERVICE = "Proxy (Caddy)"
PROXIED_API_SERVICE = "QDash API"
"""The API behind Caddy; without a proxy the ``QDash API/UI`` service is the public one."""

CADDYFILE = "Caddyfile"
DEV_CADDYFILE = "Caddyfile.dev"
SHARED_CADDYFILE = "Caddyfile.common"
"""The routes both Caddyfiles import from their own directory."""

BUNDLED_CADDY_DIR = Path(__file__).resolve().parents[2] / "_resources" / "caddy"
"""``Caddyfile`` and ``Caddyfile.common`` in the installed wheel (``hatch_build.py``)."""

RUNTIME_CONFIG_NAME = "runtime-config.js"
IDENTITY_PROBES = 8
"""Connections that must all reach this instance's Caddy: with ``SO_REUSEPORT``, Linux spreads
them over every Caddy on the port."""


@dataclass(frozen=True)
class ProxyPlan:
    """The Caddy to run: its binary, version, and Caddyfile."""

    caddy: Path
    version: str
    caddyfile: Path


def resolve_caddyfile(*, dev: bool) -> Path:
    """The Caddyfile to run: the source checkout's ``config/caddy``, else the bundled one."""
    from qdash.runtime.server import checkout_root

    root = checkout_root()
    directory = BUNDLED_CADDY_DIR if root is None else root / "config" / "caddy"
    caddyfile = directory / (DEV_CADDYFILE if dev else CADDYFILE)
    for path in (caddyfile, directory / SHARED_CADDYFILE):
        if not path.is_file():
            msg = (
                f"{path} is missing from this QDash installation; reinstall it, or pass --no-proxy"
            )
            raise CaddyError(msg)
    return caddyfile


def prepare_proxy(
    caddy_path: str | None, reporter: Reporter, *, dev: bool, cancelled: Callable[[], bool]
) -> ProxyPlan:
    """Resolve the Caddyfile and ``caddy``, downloading the pinned release when needed."""
    from qdash.runtime.binaries.caddy import caddy_version, resolve_caddy

    caddyfile = resolve_caddyfile(dev=dev)
    reporter.step("Resolving caddy")
    resolved = resolve_caddy(
        caddy_path,
        on_download=lambda release: reporter.step(f"Downloading {release.url}"),
        cancelled=cancelled,
    )
    version = caddy_version(resolved.path)
    reporter.ok(f"caddy {version}", f"{resolved.source}: {resolved.path}")
    return ProxyPlan(resolved.path, version, caddyfile)


def _caddyfile_path(path: Path) -> str:
    """``path`` for a quoted Caddyfile value; refuse characters Caddy would interpret."""
    text = str(path)
    if any(character in text for character in '"{}\n'):
        msg = f"Caddy cannot serve files from {text!r}: use a path without quotes or braces"
        raise CaddyError(msg)
    return text


def mcp_upstream(base: Mapping[str, str], api: str, mcp_port: int | None = None) -> str:
    """Where Caddy sends ``/mcp``.

    The server of ``QDASH_MCP_URL``, else the Agent Runtime of ``PI_AGENT_RUNTIME_URL``, else the
    managed server on ``mcp_port``, else ``api``. Raises :class:`CaddyError` for a URL
    Caddy cannot proxy to; the message never repeats it.
    """
    managed = None if mcp_port is None else f"{LOOPBACK}:{mcp_port}"
    return external_mcp_upstream(base) or managed or api


def caddy_env(
    base: Mapping[str, str],
    layout: InstanceLayout,
    *,
    host: str,
    port: int,
    api_port: int,
    prefect_port: int,
    ui_dir: Path | None,
    vite_port: int | None,
    mcp_port: int | None = None,
) -> dict[str, str]:
    """The variables the Caddyfiles read, on top of the children's environment ``base``.

    ``mcp_port`` is the port of the managed ``qdash-mcp`` or Agent Runtime that serves ``/mcp``;
    None when neither does.
    """
    api = f"{LOOPBACK}:{api_port}"
    vite = {} if vite_port is None else {"QDASH_UI_UPSTREAM": f"{LOOPBACK}:{vite_port}"}
    return {
        **base,
        # A site address without a host name: Caddy answers any Host header, such as that of a
        # TLS proxy in front, and binds only the interface QDASH_LISTEN_HOST names.
        "QDASH_LISTEN_ADDR": f":{port}",
        "QDASH_LISTEN_HOST": host.strip("[]"),
        "QDASH_STATIC_ROOT": _caddyfile_path(ui_dir or layout.empty_ui_dir),
        "QDASH_RUNTIME_CONFIG_DIR": _caddyfile_path(layout.run_dir),
        "QDASH_API_UPSTREAM": api,
        "QDASH_PREFECT_UPSTREAM": f"{LOOPBACK}:{prefect_port}",
        **vite,
        # Never the Compose default name: it could resolve to a foreign host on the local
        # network and receive bearer tokens.
        "QDASH_AGENT_RUNTIME_UPSTREAM": mcp_upstream(base, api, mcp_port),
        "XDG_CONFIG_HOME": str(layout.caddy_dir / "config"),
        "XDG_DATA_HOME": str(layout.caddy_dir / "data"),
    }


def write_runtime_config(
    layout: InstanceLayout, environ: Mapping[str, str], marker: str = ""
) -> Path:
    """Write the UI's ``runtime-config.js`` into the run directory of ``layout``.

    ``marker``, added as a comment, identifies the run to :func:`caddy_ready`.

    Never beside the built UI: an installed wheel may be read-only, and instances that share
    one installation have their own settings.
    """
    from qdash.runtime.web import runtime_config_script

    path = layout.run_dir / RUNTIME_CONFIG_NAME
    temporary = path.with_suffix(".tmp")
    comment = f"// {marker}\n" if marker else ""
    temporary.write_text(runtime_config_script(environ) + comment, encoding="utf-8")
    temporary.replace(path)
    return path


def caddy_ready(health: Callable[[], bool], config_url: str, marker: str) -> Callable[[], bool]:
    """A readiness check: ``health`` passes and this instance's Caddy is the one answering.

    A Caddy that shares the port in spite of :class:`PortLock`, such as one started by hand or
    in a sandbox with a ``/tmp`` of its own, would pass ``health`` too. It serves another
    ``runtime-config.js`` or none, so the start fails instead of splitting the requests.
    """

    def check() -> bool:
        import httpx

        if not health():
            return False
        for _ in range(IDENTITY_PROBES):
            try:
                response = httpx.get(config_url, timeout=2.0)
            except httpx.HTTPError:
                return False
            if response.status_code != 200:
                return False
            if marker not in response.text:
                msg = (
                    f"another server answers at {config_url}, so {CADDY_SERVICE} would share its "
                    "port; stop that server or choose another port with --port"
                )
                raise StartupError(msg)
        return True

    return check


def caddy_argv(plan: ProxyPlan) -> list[str]:
    """``caddy run``, as ``config/caddy/entrypoint.sh`` runs it."""
    return [
        str(plan.caddy), "run", "--config", str(plan.caddyfile), "--adapter", "caddyfile",
    ]  # fmt: skip


def caddy_service(
    plan: ProxyPlan,
    layout: InstanceLayout,
    *,
    base_env: Mapping[str, str],
    host: str,
    public_url: str,
    port: int,
    api_port: int,
    prefect_port: int,
    ui_dir: Path | None,
    vite_port: int | None,
    mcp_port: int | None = None,
    ready: Callable[[str], Callable[[], bool]],
    port_lock: PortLock | None = None,
    watch: bool = False,
) -> ServiceSpec:
    """The supervised Caddy; ``ready(url)`` builds the check that ``url`` answers.

    ``port_lock`` is the reservation of ``port`` the caller holds. Without one, the service
    makes its own when it starts and keeps it until the process exits.
    """
    env = caddy_env(
        base_env,
        layout,
        host=host,
        port=port,
        api_port=api_port,
        prefect_port=prefect_port,
        ui_dir=ui_dir,
        vite_port=vite_port,
        mcp_port=mcp_port,
    )

    reservation = port_lock or PortLock(port)
    marker = f"qdash-instance {uuid.uuid4().hex}"
    is_ready = ready(f"{public_url}/api/health")
    if vite_port is None:
        # With Vite, runtime-config.js is Vite's own, so only the port lock tells them apart.
        is_ready = caddy_ready(is_ready, f"{public_url}/{RUNTIME_CONFIG_NAME}", marker)

    def before_start() -> None:
        # The lock keeps other instances off the port, the check every other program: Caddy
        # binds with SO_REUSEPORT and would not fail on a port that another Caddy took.
        reservation.acquire()
        check_ports({CADDY_SERVICE: port}, LOOPBACK if host in WILDCARD_HOSTS else host.strip("[]"))
        layout.empty_ui_dir.mkdir(parents=True, exist_ok=True)
        write_runtime_config(layout, base_env, marker)

    return ServiceSpec(
        name=CADDY_SERVICE,
        argv=[*caddy_argv(plan), "--watch"] if watch else caddy_argv(plan),
        env=env,
        log_name="caddy.log",
        before_start=before_start,
        ready=is_ready,
        ready_timeout=30.0,
        # Caddy waits for open streams, such as an agent chat, for as long as they last.
        stop_timeout=10.0,
        address=public_url,
        starting_message=f"Starting Caddy {plan.version}",
        ready_message="Web UI, API, and Prefect ready behind Caddy"
        if ui_dir is not None or vite_port is not None
        else "API and Prefect ready behind Caddy",
    )


def proxied_endpoints(state: InstanceState, states: Mapping[str, str]) -> list[ui.Endpoint] | None:
    """The services table of an instance behind Caddy, by public address; None without Caddy.

    None too while the instance starts, before Caddy listens on the public port.
    """
    proxy = next((record for record in state.services if record.name == CADDY_SERVICE), None)
    if proxy is None:
        return None
    public = proxy.address
    endpoints: list[ui.Endpoint] = []
    if state.ui:
        endpoints.append(ui.Endpoint("Web UI", public, proxy.pid, states.get(proxy.name, "")))
    rows = {
        VITE_SERVICE: ("Web UI (Vite, hot reload)", public),
        PROXIED_API_SERVICE: ("API", f"{public}/api"),
        "Prefect server": ("Prefect", f"{public}{PREFECT_SERVE_BASE}"),
        MCP_SERVICE: ("Remote MCP", f"{public}{MCP_PATH}"),
        AGENT_RUNTIME_SERVICE: ("Agent Runtime", ""),
    }
    order = list(rows)
    records = sorted(
        state.services, key=lambda r: order.index(r.name) if r.name in order else len(order)
    )
    for record in records:
        name, address = rows.get(record.name, (record.name, record.address))
        status = states.get(record.name, "")
        endpoints.append(ui.Endpoint(name, address or record.address, record.pid, status))
        if record.name == AGENT_RUNTIME_SERVICE and state.agent_mcp:
            endpoints.append(ui.Endpoint(*rows[MCP_SERVICE], record.pid, status))
    return endpoints
