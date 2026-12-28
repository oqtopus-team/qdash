"""The remote MCP endpoint of a managed local instance, ``/mcp`` behind its Caddy.

One of these answers ``/mcp``, in this order:

1. ``QDASH_MCP_URL``: an MCP server the user runs.
2. ``PI_AGENT_RUNTIME_URL``: the Agent Runtime the user connected, which serves ``/mcp`` too.
3. The managed Agent Runtime (:mod:`qdash.runtime.local.agent_runtime`), when it runs.
4. The managed ``qdash-mcp`` (:mod:`qdash.runtime.binaries.mcp`), a service on a free loopback port
   that calls this instance's API with each caller's own QDash token.

``--no-mcp`` leaves out the last two.

Without any of them, Caddy sends ``/mcp`` to the API, which answers 404. ``--no-proxy`` runs no
Caddy, so nothing serves ``/mcp``. ``--ephemeral --demo`` ignores both variables, as it does the
host's other services (:data:`qdash.runtime.local.env.DEMO_DROPPED_NAMES`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.common.capabilities import (
    AGENT_RUNTIME_URL_ENV,
    MCP_URL_ENV,
    agent_runtime_upstream,
    agent_runtime_url_problem,
    mcp_server_upstream,
)
from qdash.runtime.binaries.caddy import CaddyError
from qdash.runtime.local.env import LOOPBACK
from qdash.runtime.supervisor import ServiceSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from qdash.runtime.supervisor import Reporter

MCP_SERVICE = "Remote MCP (qdash-mcp)"
MCP_PATH = "/mcp"

BASE_URL_ENV = "QDASH_BASE_URL"
WEB_URL_ENV = "QDASH_WEB_URL"


class InvalidMcpUrlError(CaddyError):
    """``QDASH_MCP_URL`` or ``PI_AGENT_RUNTIME_URL`` names no upstream Caddy can proxy to."""


@dataclass(frozen=True)
class McpPlan:
    """The managed ``qdash-mcp`` to run: its binary and version."""

    binary: Path
    version: str


def external_mcp_env(environ: Mapping[str, str], *, isolated_demo: bool = False) -> str | None:
    """The variable whose server answers ``/mcp`` instead of the managed one, or None."""
    if isolated_demo:
        return None
    for name in (MCP_URL_ENV, AGENT_RUNTIME_URL_ENV):
        if environ.get(name, "").strip():
            return name
    return None


def external_mcp_upstream(environ: Mapping[str, str], *, isolated_demo: bool = False) -> str | None:
    """The Caddy upstream of :func:`external_mcp_env`, such as ``http://127.0.0.1:8002``.

    Raises :class:`InvalidMcpUrlError` for a URL Caddy cannot proxy to, without repeating it.
    """
    name = external_mcp_env(environ, isolated_demo=isolated_demo)
    if name is None:
        return None
    url = environ[name]
    if name == MCP_URL_ENV:
        upstream = mcp_server_upstream(url)
        problem = (
            "must be an http:// or https:// address without credentials, a query, or a path "
            f"other than {MCP_PATH}"
        )
    else:
        upstream = agent_runtime_upstream(url)
        problem = agent_runtime_url_problem(url) or ""
    if upstream is None:
        msg = f"{name} {problem}; fix it, unset it, or check it with `qdash server config validate`"
        raise InvalidMcpUrlError(msg)
    return upstream


def runs_managed_mcp(
    environ: Mapping[str, str],
    *,
    proxy: bool,
    mcp: bool,
    isolated_demo: bool = False,
    managed_agent: bool = False,
) -> bool:
    """Whether an instance with these options runs its own ``qdash-mcp``.

    Not with ``managed_agent``, a managed Agent Runtime, which serves ``/mcp`` too.
    """
    if not proxy or not mcp or managed_agent:
        return False
    return external_mcp_env(environ, isolated_demo=isolated_demo) is None


def prepare_mcp(
    mcp_path: str | None, reporter: Reporter, *, cancelled: Callable[[], bool]
) -> McpPlan:
    """Resolve ``qdash-mcp``, downloading the binary of this QDash release when needed."""
    from qdash.runtime.binaries.mcp import mcp_version, resolve_mcp

    reporter.step("Resolving qdash-mcp")
    resolved = resolve_mcp(
        mcp_path,
        on_download=lambda release: reporter.step(f"Downloading {release.url}"),
        cancelled=cancelled,
    )
    version = mcp_version(resolved.path)
    reporter.ok(f"qdash-mcp {version}", f"{resolved.source}: {resolved.path}")
    return McpPlan(resolved.path, version)


def mcp_env(
    base_env: Mapping[str, str], *, api_port: int, public_url: str, mcp_port: int
) -> dict[str, str]:
    """The environment of ``qdash-mcp``, on top of the children's environment ``base_env``.

    ``QDASH_MCP_READ_ONLY``, ``QDASH_MCP_CODE_MODE``, ``QDASH_MCP_FEEDBACK``, and
    ``QDASH_MCP_TELEMETRY`` pass through.
    ``QDASH_BASE_URL`` always names this instance's API: an inherited one would send its users'
    tokens elsewhere.
    """
    return {
        **base_env,
        BASE_URL_ENV: f"http://{LOOPBACK}:{api_port}/api",
        WEB_URL_ENV: base_env.get("CLIENT_URL", "").strip() or public_url,
        "QDASH_MCP_HOST": LOOPBACK,
        "QDASH_MCP_PORT": str(mcp_port),
    }


def mcp_argv(plan: McpPlan, *, host: str = LOOPBACK, port: int) -> list[str]:
    """``qdash-mcp serve`` on the loopback interface."""
    return [str(plan.binary), "serve", "--host", host, "--port", str(port)]


def mcp_service(
    plan: McpPlan,
    *,
    base_env: Mapping[str, str],
    api_port: int,
    public_url: str,
    mcp_port: int,
    ready: Callable[[str], Callable[[], bool]],
) -> ServiceSpec:
    """The supervised ``qdash-mcp``; ``ready(url)`` builds the check that ``url`` answers."""
    address = f"http://{LOOPBACK}:{mcp_port}"
    return ServiceSpec(
        name=MCP_SERVICE,
        argv=mcp_argv(plan, port=mcp_port),
        env=mcp_env(base_env, api_port=api_port, public_url=public_url, mcp_port=mcp_port),
        log_name="mcp.log",
        ready=ready(f"{address}/health"),
        ready_timeout=30.0,
        # qdash-mcp itself gives running requests 5 seconds to finish.
        stop_timeout=10.0,
        address=address,
        starting_message=f"Starting qdash-mcp {plan.version}",
        ready_message="Remote MCP ready",
    )
