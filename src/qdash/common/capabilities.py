"""Which optional features this deployment serves, and why one is not available.

Docker Compose runs services that ``qdash server start`` does not: the Agent Runtime with its
remote MCP endpoint, and the isolated metric script runner. A managed instance can use an Agent
Runtime that runs elsewhere, such as its container: ``PI_AGENT_RUNTIME_URL`` names it, and the
managed Caddy then routes ``/mcp`` to it (:func:`agent_runtime_upstream`).
:func:`resolve_runtime_capabilities`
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

import ipaddress
import os
import re
import stat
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
    "The Agent Runtime is not configured on this server. It is part of the Docker Compose setup; "
    "a server without Docker connects to one with PI_AGENT_RUNTIME_URL."
)
AGENT_CREDENTIAL_REASON = (
    "The Agent Runtime has not been started on this server: its credential is missing. With "
    "Docker Compose, an administrator starts it with the agent profile."
)
MCP_AGENT_REASON = "The remote MCP endpoint needs the Agent Runtime, which is not set up."
MCP_PROXY_REASON = (
    "The remote MCP endpoint is not served here: it needs the proxy in front of QDash, which "
    "routes /mcp to the Agent Runtime."
)
METRIC_SCRIPT_RUNNER_REASON = (
    "The isolated metric script runner is not available on this server. It is part of the "
    "Docker Compose setup."
)
PREFECT_PROXY_REASON = (
    "This server runs without its proxy, so /prefect is not served. Open the Prefect server's "
    "own address instead."
)


_HOST_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def agent_runtime_url_problem(url: str) -> str | None:
    """What makes ``url`` unusable as ``PI_AGENT_RUNTIME_URL``, or None; never the value itself.

    The Agent Runtime serves at the root of an ``http`` or ``https`` address, which Caddy must
    also be able to name as an upstream: a host name or an IP address, an optional port, and
    no credentials, path, query, or fragment.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return "is not a valid URL (check the host and the port)"
    if parts.scheme.lower() not in _DEFAULT_PORTS:
        return "must start with http:// or https://"
    host = parts.hostname or ""
    if not host:
        return "names no host"
    if not is_valid_host(host):
        return "names an invalid host"
    if parts.username is not None or parts.password is not None:
        return "must not hold credentials; set AGENT_RUNTIME_TOKEN or AGENT_RUNTIME_TOKEN_FILE"
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return "must name the root of the Agent Runtime, without a path or query"
    if port == 0:
        return "names port 0"
    return None


def is_valid_host(host: str) -> bool:
    """Whether ``host`` is a host name or an IPv6 address a URL may carry, without brackets."""
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return False
        return True
    return bool(_HOST_NAME.match(host))


def agent_runtime_upstream(url: str) -> str | None:
    """The Caddy upstream of ``PI_AGENT_RUNTIME_URL``, such as ``http://127.0.0.1:8002``.

    The port defaults to that of the scheme. None when :func:`agent_runtime_url_problem`
    rejects ``url`` or it is blank.
    """
    from urllib.parse import urlsplit

    if not url.strip() or agent_runtime_url_problem(url) is not None:
        return None
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}:{parts.port or _DEFAULT_PORTS[scheme]}"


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


CREDENTIAL_FILE_MISSING = "missing"
CREDENTIAL_FILE_UNUSABLE = "unusable"


def agent_token_file_problem(value: str) -> tuple[str, str] | None:
    """Why ``AGENT_RUNTIME_TOKEN_FILE`` gives the API no credential, or None when it does.

    Returns the kind, :data:`CREDENTIAL_FILE_MISSING` for a path where nothing exists yet (the
    Agent Runtime of Docker Compose creates it on its first start) or
    :data:`CREDENTIAL_FILE_UNUSABLE`, and a reason that never quotes the file's content. The path
    is read as ``runtime_headers`` in ``pi_chat.config`` reads it: ``~`` is expanded, and a
    relative path is read against the current directory.
    """
    try:
        path = Path(value.strip()).expanduser()
    except RuntimeError:  # an unknown ~user, or no home directory to expand ~ against
        return CREDENTIAL_FILE_UNUSABLE, "names the home directory of an unknown user"
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        # Nothing there yet, or a link to nothing yet: the runtime creates the file, replacing
        # such a link. A loop (ELOOP) or a parent that is a file (ENOTDIR) is no such case.
        return CREDENTIAL_FILE_MISSING, "names no file"
    except NotADirectoryError:
        return CREDENTIAL_FILE_UNUSABLE, "has a parent that is not a directory"
    except PermissionError:
        return CREDENTIAL_FILE_UNUSABLE, "cannot be read"
    except (OSError, ValueError):  # such as a symbolic link loop, or a NUL character
        return CREDENTIAL_FILE_UNUSABLE, "cannot be examined"
    if not stat.S_ISREG(mode):
        return CREDENTIAL_FILE_UNUSABLE, "is not a regular file"
    try:
        content = path.read_text()
    except (OSError, ValueError) as exc:  # ValueError: not text
        reason = "cannot be read as text" if isinstance(exc, ValueError) else "cannot be read"
        return CREDENTIAL_FILE_UNUSABLE, reason
    if not content.strip():
        return CREDENTIAL_FILE_UNUSABLE, "is empty"
    return None


def _has_agent_credential(environ: Mapping[str, str]) -> bool:
    """Whether the API has a credential to send, as ``runtime_headers`` in ``pi_chat.config``.

    The token wins over the file. The Compose files always name the Agent Runtime's address and
    token file; the runtime itself writes the file on its first start, so without it nothing
    has been started. A blank token counts as unset, so the file is read.
    """
    if _value(environ, AGENT_RUNTIME_TOKEN_ENV):
        return True
    token_file = _value(environ, AGENT_RUNTIME_TOKEN_FILE_ENV)
    if not token_file:
        return False
    return agent_token_file_problem(token_file) is None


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
    The proxy of Docker Compose routes ``/mcp`` to its Agent Runtime. The managed Caddy of
    ``qdash server start`` routes it to the Agent Runtime ``PI_AGENT_RUNTIME_URL`` names, when
    that URL is one Caddy can proxy to (:func:`agent_runtime_upstream`).
    """
    env = os.environ if environ is None else environ
    proxied = _behind_proxy(env) if proxy_enabled is None else proxy_enabled
    url = _value(env, AGENT_RUNTIME_URL_ENV)
    addressed = bool(url)
    agent = addressed and _has_agent_credential(env)
    managed = bool(_value(env, MANAGED_PROXY_ENV))
    routes_mcp = proxied and (not managed or agent_runtime_upstream(url) is not None)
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
    parts: list[str] = []
    if not capabilities.agent_runtime.available:
        parts.append(
            "Agent Runtime, remote MCP endpoint (/mcp) (needs an Agent Runtime: "
            "PI_AGENT_RUNTIME_URL)"
        )
    if not capabilities.metric_script_runner.available:
        parts.append("isolated metric script runner (Docker Compose only)")
    needs_proxy = [
        label
        for missing, label in (
            (capabilities.agent_runtime.available and not capabilities.mcp.available,
             "remote MCP endpoint (/mcp)"),
            (not capabilities.prefect_proxy.available, "Prefect UI at /prefect"),
        )
        if missing
    ]  # fmt: skip
    if needs_proxy:
        parts.append(f"{', '.join(needs_proxy)} (needs the proxy)")
    return "; ".join(parts) or None
