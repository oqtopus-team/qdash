"""Which optional features this deployment serves, and why one is not available.

Docker Compose runs services that ``qdash server start`` does not: the isolated metric script
runner and the agent sandbox, where the Agent's shell and file tools run. A managed instance runs
its own Agent Runtime once a model credential is set
(:mod:`qdash.runtime.local.agent_runtime`), or uses one that runs elsewhere, such as its container,
which ``PI_AGENT_RUNTIME_URL`` names. The remote MCP endpoint is there with either: the Agent
Runtime serves it in Docker Compose, and the managed Caddy routes ``/mcp`` to the server
``QDASH_MCP_URL`` names, that Agent Runtime, or a managed ``qdash-mcp``
(:mod:`qdash.runtime.local.mcp`). :func:`resolve_runtime_capabilities`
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
AGENT_SANDBOX_SOCKET_ENV = "AGENT_SANDBOX_SOCKET"
"""The socket of the agent sandbox, which only the Agent Runtime connects to; empty turns the
workspace tools off."""
AGENT_EXEC_SOCKET_ENV = "AGENT_EXEC_SOCKET"
"""The name of :data:`AGENT_SANDBOX_SOCKET_ENV` before the rename, read when that is unset."""
METRIC_RUNNER_MODE_ENV = "METRIC_RUNNER_MODE"
METRIC_RUNNER_SOCKET_ENV = "METRIC_RUNNER_SOCKET"
MANAGED_PROXY_ENV = "QDASH_MANAGED_PROXY"
"""Set by ``qdash server start`` for its services: ``true`` behind its Caddy, ``false`` with
``--no-proxy``. Unset in every other deployment, such as Docker Compose."""
MANAGED_MCP_ENV = "QDASH_MANAGED_MCP"
"""Set by ``qdash server start`` for its services: whether it serves ``/mcp`` itself, with its
``qdash-mcp`` or its Agent Runtime; ``false`` with ``--no-mcp``."""
MANAGED_AGENT_RUNTIME_ENV = "QDASH_MANAGED_AGENT_RUNTIME"
"""Set by ``qdash server start`` for its services: whether it runs its own Agent Runtime."""
MCP_URL_ENV = "QDASH_MCP_URL"
"""An MCP server the user runs, which the managed Caddy serves at ``/mcp``."""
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
    agent_sandbox: FeatureAvailability
    """The Agent's isolated workspace: its shell and file tools."""
    mcp: FeatureAvailability
    """The remote MCP endpoint at ``/mcp``."""
    metric_script_runner: FeatureAvailability
    """Validating and evaluating metric scripts."""
    prefect_proxy: FeatureAvailability
    """The Prefect UI at ``/prefect``."""


AGENT_RUNTIME_REASON = (
    "The Agent Runtime is not running on this server. qdash server start runs it when a model "
    "credential such as OPENAI_API_KEY is set, unless it was started with --no-agent or no "
    "qdash-agent-runtime binary is released for its QDash version; PI_AGENT_RUNTIME_URL connects "
    "one that runs elsewhere."
)
AGENT_CREDENTIAL_REASON = (
    "The Agent Runtime has not been started on this server: its credential is missing. With "
    "Docker Compose, an administrator starts it with the agent profile."
)
AGENT_SANDBOX_AGENT_REASON = (
    "The Agent workspace (shell and file tools) needs the Agent Runtime, which is not set up."
)
AGENT_SANDBOX_REASON = (
    "The isolated Agent workspace (shell and file tools) is not available on this server. It is "
    "part of the Docker Compose setup, or enabled by setting AGENT_SANDBOX_SOCKET."
)
MCP_AGENT_REASON = "The remote MCP endpoint needs the Agent Runtime, which is not set up."
MCP_PROXY_REASON = (
    "The remote MCP endpoint is not served here: this server runs without its proxy, which "
    "routes /mcp."
)
MCP_DISABLED_REASON = (
    "The remote MCP endpoint is off: this server runs without a managed MCP server, because it "
    "was started with --no-mcp or no qdash-mcp binary is released for its QDash version."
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


def mcp_server_upstream(url: str) -> str | None:
    """The Caddy upstream of ``QDASH_MCP_URL``, or None when it is blank or Caddy cannot use it.

    The rules are those of :func:`agent_runtime_upstream`, except that the URL may end in
    ``/mcp``, as MCP clients write it: Caddy forwards that path as it is.
    """
    from urllib.parse import urlsplit, urlunsplit

    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.path.rstrip("/") == "/mcp":
        url = urlunsplit(parts._replace(path=""))
    return agent_runtime_upstream(url)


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


def _managed_agent_runtime(environ: Mapping[str, str]) -> bool:
    return _value(environ, MANAGED_AGENT_RUNTIME_ENV).lower() == "true"


def _mcp_feature(environ: Mapping[str, str], *, proxied: bool, agent: bool) -> FeatureAvailability:
    """Whether a proxy routes ``/mcp`` to a server; ``agent`` is the Agent Runtime's own state.

    The managed Caddy prefers ``QDASH_MCP_URL``, then ``PI_AGENT_RUNTIME_URL``, to its own
    Agent Runtime or ``qdash-mcp`` (:mod:`qdash.runtime.local.mcp`). The credential of the Agent
    Runtime does not matter there: MCP clients send their own QDash tokens. The managed Agent
    Runtime serves ``/mcp`` unless ``QDASH_MANAGED_MCP`` says that ``--no-mcp`` left it out.
    """
    if not proxied:
        return _feature(False, MCP_PROXY_REASON)
    managed_mcp = _value(environ, MANAGED_MCP_ENV).lower()
    managed_agent = _managed_agent_runtime(environ)
    if (
        managed_mcp == "true"
        or (managed_agent and not managed_mcp)
        or mcp_server_upstream(_value(environ, MCP_URL_ENV)) is not None
    ):
        return _feature(True, "")
    if managed_agent:
        return _feature(False, MCP_DISABLED_REASON)
    if _value(environ, MANAGED_PROXY_ENV).lower() == "true":
        upstream = agent_runtime_upstream(_value(environ, AGENT_RUNTIME_URL_ENV))
        return _feature(upstream is not None, MCP_DISABLED_REASON)
    return _feature(agent, MCP_AGENT_REASON)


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


def _agent_sandbox_feature(environ: Mapping[str, str], *, agent: bool) -> FeatureAvailability:
    """Whether the Agent has a workspace; ``agent`` is the Agent Runtime's own state.

    The names and their precedence are those of ``sandboxConfigFromEnv`` in
    ``agent-runtime/src/workspace/sandbox-env.ts``: an empty ``AGENT_SANDBOX_SOCKET`` turns the
    workspace off, whatever the legacy name holds. The path is not examined, because the socket
    is mounted into the Agent Runtime only and the API must not reach the sandbox.
    """
    if not agent:
        return _feature(False, AGENT_SANDBOX_AGENT_REASON)
    name = (
        AGENT_SANDBOX_SOCKET_ENV if AGENT_SANDBOX_SOCKET_ENV in environ else AGENT_EXEC_SOCKET_ENV
    )
    return _feature(bool(_value(environ, name)), AGENT_SANDBOX_REASON)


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

    ``proxy_enabled`` says whether a proxy routes ``/prefect`` and ``/mcp``; None reads it from
    ``environ``. The proxy of Docker Compose routes ``/mcp`` to its Agent Runtime;
    :func:`_mcp_feature` says where the managed Caddy of ``qdash server start`` routes it.
    """
    env = os.environ if environ is None else environ
    proxied = _behind_proxy(env) if proxy_enabled is None else proxy_enabled
    url = _value(env, AGENT_RUNTIME_URL_ENV)
    addressed = bool(url)
    # A managed instance writes the credential of its Agent Runtime before it starts the API.
    agent = _managed_agent_runtime(env) or (addressed and _has_agent_credential(env))
    return RuntimeCapabilities(
        agent_runtime=_feature(
            agent, AGENT_CREDENTIAL_REASON if addressed else AGENT_RUNTIME_REASON
        ),
        agent_sandbox=_agent_sandbox_feature(env, agent=agent),
        mcp=_mcp_feature(env, proxied=proxied, agent=agent),
        metric_script_runner=_feature(_metric_runner_available(env), METRIC_SCRIPT_RUNNER_REASON),
        prefect_proxy=_feature(proxied, PREFECT_PROXY_REASON),
    )


_MCP_LABEL = "remote MCP endpoint (/mcp)"


def format_unavailable_features(capabilities: RuntimeCapabilities) -> str | None:
    """The missing features on one line for a CLI summary, or None when nothing is missing."""
    parts: list[str] = []
    if not capabilities.agent_runtime.available:
        why = (
            "AGENT_RUNTIME_TOKEN or AGENT_RUNTIME_TOKEN_FILE"
            if capabilities.agent_runtime.reason == AGENT_CREDENTIAL_REASON
            else f"a model credential such as OPENAI_API_KEY, or {AGENT_RUNTIME_URL_ENV}"
        )
        parts.append(f"Agent Runtime (needs {why})")
    elif not capabilities.agent_sandbox.available:
        parts.append(
            "isolated Agent workspace with shell and file tools (Docker Compose only, or set "
            f"{AGENT_SANDBOX_SOCKET_ENV})"
        )
    if not capabilities.metric_script_runner.available:
        parts.append("isolated metric script runner (Docker Compose only)")
    needs_proxy = []
    if not capabilities.mcp.available:
        if capabilities.mcp.reason == MCP_PROXY_REASON:
            needs_proxy.append(_MCP_LABEL)
        else:
            why = (
                "needs an Agent Runtime"
                if capabilities.mcp.reason == MCP_AGENT_REASON
                else "managed qdash-mcp is off"
            )
            parts.append(f"{_MCP_LABEL} ({why})")
    if not capabilities.prefect_proxy.available:
        needs_proxy.append("Prefect UI at /prefect")
    if needs_proxy:
        parts.append(f"{', '.join(needs_proxy)} (needs the proxy)")
    return "; ".join(parts) or None
