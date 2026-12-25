"""Which optional features this deployment serves, and why one is not available.

Docker Compose runs services that ``qdash server start`` does not: the Agent Runtime with its
remote MCP endpoint, and the isolated metric script runner. :func:`resolve_runtime_capabilities`
is the one place that decides, from the environment of the API, which of them are there. The
API publishes the result with ``GET /config/all`` so the web UI can explain a missing feature
instead of offering a control that fails, ``qdash server config view`` shows it, and
``qdash server start`` lists the missing features in its services table.

The result says what a deployment is set up to serve, not whether a service is healthy: nothing
is contacted, so an Agent Runtime that was set up and then stopped still counts as available and
its requests fail with the API's own error. A path that cannot be examined counts as missing, so
resolving never raises. This module imports neither FastAPI nor the database.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Mapping

AGENT_RUNTIME_URL_ENV = "PI_AGENT_RUNTIME_URL"
AGENT_RUNTIME_TOKEN_ENV = "AGENT_RUNTIME_TOKEN"  # noqa: S105 - the name of a variable
AGENT_RUNTIME_TOKEN_FILE_ENV = "AGENT_RUNTIME_TOKEN_FILE"  # noqa: S105 - the name of a variable
METRIC_RUNNER_MODE_ENV = "METRIC_RUNNER_MODE"
METRIC_RUNNER_SOCKET_ENV = "METRIC_RUNNER_SOCKET"
MANAGED_PROXY_ENV = "QDASH_MANAGED_PROXY"
"""Set by ``qdash server start`` for its services: ``true`` behind its Caddy, ``false`` with
``--no-proxy``. Unset in every other deployment, such as Docker Compose."""
UI_DIR_ENV = "QDASH_UI_DIR"
"""As in ``qdash.runtime.web``: set while the API process serves the web UI without a proxy."""

METRIC_RUNNER_LOCAL_MODE = "local"
DEFAULT_METRIC_RUNNER_SOCKET = "/run/metric-runner/metric.sock"
"""As in ``qdash.api.metric_runtime.executor.settings``, which this module cannot import."""


class FeatureAvailability(BaseModel):
    """Whether a feature can be used here."""

    available: bool
    reason: str | None = None
    """Why the feature is not available, for users; None when it is."""


class RuntimeCapabilities(BaseModel):
    """The optional features of a deployment."""

    agent_runtime: FeatureAvailability
    """Agent chat and every other AI feature."""
    mcp: FeatureAvailability
    """The remote MCP endpoint at ``/mcp``."""
    metric_script_runner: FeatureAvailability
    """Validating and evaluating metric scripts."""
    prefect_proxy: FeatureAvailability
    """The Prefect UI at ``/prefect``."""


AGENT_RUNTIME_REASON = (
    "The Agent Runtime is not configured on this server. It is part of the Docker Compose setup."
)
AGENT_CREDENTIAL_REASON = (
    "The Agent Runtime has not been started on this server: its credential is missing. With "
    "Docker Compose, an administrator starts it with the agent profile."
)
MCP_AGENT_REASON = "The remote MCP endpoint needs the Agent Runtime, which is not set up."
MCP_PROXY_REASON = (
    "The remote MCP endpoint is not served here. The proxy of the Docker Compose setup serves it."
)
METRIC_SCRIPT_RUNNER_REASON = (
    "The isolated metric script runner is not available on this server. It is part of the "
    "Docker Compose setup."
)
PREFECT_PROXY_REASON = (
    "This server runs without its proxy, so /prefect is not served. Open the Prefect server's "
    "own address instead."
)


def _value(environ: Mapping[str, str], name: str) -> str:
    return environ.get(name, "").strip()


def _feature(available: bool, reason: str) -> FeatureAvailability:
    return FeatureAvailability(available=available, reason=None if available else reason)


def _behind_proxy(environ: Mapping[str, str]) -> bool:
    """Whether a proxy routes ``/prefect``: the managed instance says so, others are inferred."""
    managed = _value(environ, MANAGED_PROXY_ENV).lower()
    if managed:
        return managed == "true"
    return not _value(environ, UI_DIR_ENV)


def _has_agent_credential(environ: Mapping[str, str]) -> bool:
    """Whether the API has a credential to send, as ``runtime_headers`` in ``pi_chat.config``.

    The token wins over the file. The Compose files always name the Agent Runtime's address and
    token file; the runtime itself writes the file on its first start, so without it nothing
    has been started. A blank token counts as unset, so the file is read.
    """
    if _value(environ, AGENT_RUNTIME_TOKEN_ENV):
        return True
    token_file = environ.get(AGENT_RUNTIME_TOKEN_FILE_ENV, "")
    if not token_file:
        return False
    try:
        return bool(Path(token_file).read_text().strip())
    except (OSError, ValueError):  # ValueError: not text, or a path with a NUL character
        return False


def _metric_runner_available(environ: Mapping[str, str]) -> bool:
    """Whether metric scripts have somewhere to run, by the rules of the metric runtime.

    Its ``local`` mode needs no runner; any other mode is ``socket``. At the default path the
    directory is enough: it is the volume Compose mounts, while the runner removes the socket
    itself during a restart, which must not turn the feature off for browsers that cache this.
    """
    if _value(environ, METRIC_RUNNER_MODE_ENV).lower() == METRIC_RUNNER_LOCAL_MODE:
        return True
    socket = Path(_value(environ, METRIC_RUNNER_SOCKET_ENV) or DEFAULT_METRIC_RUNNER_SOCKET)
    try:
        if str(socket) == DEFAULT_METRIC_RUNNER_SOCKET:
            return socket.parent.is_dir()
        return socket.is_socket()
    except (OSError, RuntimeError, ValueError):  # such as a name too long for the file system
        return False


def resolve_runtime_capabilities(
    environ: Mapping[str, str] | None = None, *, proxy_enabled: bool | None = None
) -> RuntimeCapabilities:
    """The features available to an API running with ``environ`` (default: ``os.environ``).

    ``proxy_enabled`` says whether a proxy routes ``/prefect``; None reads it from ``environ``.
    The managed Caddy of ``qdash server start`` never routes ``/mcp`` to an Agent Runtime, so
    there the endpoint is missing even when ``PI_AGENT_RUNTIME_URL`` names one.
    """
    env = os.environ if environ is None else environ
    proxied = _behind_proxy(env) if proxy_enabled is None else proxy_enabled
    addressed = bool(_value(env, AGENT_RUNTIME_URL_ENV))
    agent = addressed and _has_agent_credential(env)
    routes_mcp = proxied and not _value(env, MANAGED_PROXY_ENV)
    return RuntimeCapabilities(
        agent_runtime=_feature(
            agent, AGENT_CREDENTIAL_REASON if addressed else AGENT_RUNTIME_REASON
        ),
        mcp=_feature(agent and routes_mcp, MCP_PROXY_REASON if agent else MCP_AGENT_REASON),
        metric_script_runner=_feature(_metric_runner_available(env), METRIC_SCRIPT_RUNNER_REASON),
        prefect_proxy=_feature(proxied, PREFECT_PROXY_REASON),
    )


def format_unavailable_features(capabilities: RuntimeCapabilities) -> str | None:
    """The missing features on one line for a CLI summary, or None when nothing is missing."""
    compose_only = [
        label
        for feature, label in (
            (capabilities.agent_runtime, "Agent Runtime"),
            (capabilities.mcp, "remote MCP endpoint (/mcp)"),
            (capabilities.metric_script_runner, "isolated metric script runner"),
        )
        if not feature.available
    ]
    parts = [f"{', '.join(compose_only)} (Docker Compose only)"] if compose_only else []
    if not capabilities.prefect_proxy.available:
        parts.append("Prefect UI at /prefect (needs the proxy)")
    return "; ".join(parts) or None
