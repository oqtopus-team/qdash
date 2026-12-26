"""The remote MCP endpoint of a managed local instance, ``/mcp`` behind its Caddy.

One of these answers ``/mcp``, in this order:

1. ``QDASH_MCP_URL``: an MCP server the user runs.
2. ``PI_AGENT_RUNTIME_URL``: the Agent Runtime the user connected, which serves ``/mcp`` too.
3. The managed ``qdash-mcp`` (:mod:`qdash.runtime.mcp`), a service on a free loopback port that
   calls this instance's API with each caller's own QDash token. ``--no-mcp`` leaves it out.

Without any of them, Caddy sends ``/mcp`` to the API, which answers 404. ``--no-proxy`` runs no
Caddy, so nothing serves ``/mcp``. ``--ephemeral --demo`` ignores both variables, as it does the
host's other services (:data:`qdash.runtime.local_env.DEMO_DROPPED_NAMES`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from qdash.common.capabilities import AGENT_RUNTIME_URL_ENV, MCP_URL_ENV
from qdash.runtime.local_env import LOOPBACK
from qdash.runtime.mcp import McpError
from qdash.runtime.supervisor import ServiceSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from qdash.runtime.supervisor import Reporter

MCP_SERVICE = "Remote MCP (qdash-mcp)"
MCP_PATH = "/mcp"

BASE_URL_ENV = "QDASH_BASE_URL"
WEB_URL_ENV = "QDASH_WEB_URL"

_HOST = re.compile(r"[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\]")
"""A host name, or an IPv6 literal in brackets: nothing a Caddyfile would interpret."""


class InvalidMcpUrlError(McpError):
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

    Caddy forwards the path ``/mcp`` as it is and takes no path in an upstream, so the URL may
    end in ``/mcp`` but have no other path. Raises :class:`InvalidMcpUrlError` for a URL Caddy
    cannot use, without repeating it.
    """
    name = external_mcp_env(environ, isolated_demo=isolated_demo)
    if name is None:
        return None
    msg = (
        f"{name} must be an http:// or https:// address without credentials, a query, or a path "
        f"other than {MCP_PATH}, for Caddy to send {MCP_PATH} to it"
    )
    try:
        url = urlsplit(environ[name].strip())
        port = url.port
    except ValueError as exc:
        raise InvalidMcpUrlError(msg) from exc
    host = url.netloc if port is None else url.netloc.rpartition(":")[0]
    if (
        url.scheme not in {"http", "https"}
        or _HOST.fullmatch(host) is None
        or url.path.rstrip("/") not in {"", MCP_PATH}
        or url.query
        or url.fragment
        or port == 0
    ):
        raise InvalidMcpUrlError(msg)
    if port is None:
        port = 443 if url.scheme == "https" else 80
    return f"{url.scheme}://{host}:{port}"


def runs_managed_mcp(
    environ: Mapping[str, str], *, proxy: bool, mcp: bool, isolated_demo: bool = False
) -> bool:
    """Whether an instance with these options runs its own ``qdash-mcp``."""
    return proxy and mcp and external_mcp_env(environ, isolated_demo=isolated_demo) is None


def prepare_mcp(
    mcp_path: str | None, reporter: Reporter, *, cancelled: Callable[[], bool]
) -> McpPlan:
    """Resolve ``qdash-mcp``, downloading the binary of this QDash release when needed."""
    from qdash.runtime.mcp import mcp_version, resolve_mcp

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

    ``QDASH_MCP_READ_ONLY`` and ``QDASH_MCP_CODE_MODE`` pass through. ``QDASH_BASE_URL`` always
    names this instance's API: an inherited one would send its users' tokens elsewhere.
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
