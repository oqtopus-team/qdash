"""The managed Agent Runtime of a local instance: agent chat and every other AI feature.

``qdash server start`` runs ``qdash-agent-runtime`` (:mod:`qdash.runtime.binaries.agent_runtime`) on a
free loopback port as soon as a model credential such as ``OPENAI_API_KEY`` is set, or when
``--agent-path`` or ``QDASH_AGENT_RUNTIME_PATH`` names a binary. ``--no-agent`` leaves it out, and
an Agent Runtime the user runs elsewhere, ``PI_AGENT_RUNTIME_URL``, takes its place. The API and
the runtime share a generated secret, ``<home>/config/agent-runtime.token``.

The runtime also serves ``/mcp``, so no ``qdash-mcp`` runs beside it
(:mod:`qdash.runtime.local.mcp`). It has no shell or files, which need the agent-sandbox container,
unless the user sets ``AGENT_SANDBOX_SOCKET``. ``--ephemeral --demo`` drops the host's credentials
(:func:`qdash.runtime.local.env.instance_environ`), so only ``--agent-path`` starts one there.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.common.capabilities import AGENT_RUNTIME_URL_ENV
from qdash.runtime.binaries.agent_runtime import AGENT_RUNTIME_PATH_ENV, unreleased_problem
from qdash.runtime.child_env import agent_env
from qdash.runtime.instance import SupervisorError
from qdash.runtime.local.env import LOOPBACK
from qdash.runtime.local.mcp import BASE_URL_ENV, WEB_URL_ENV, external_mcp_env
from qdash.runtime.paths import CONFIG_DIR_ENV, CONFIG_OVERRIDE_DIR_ENV
from qdash.runtime.supervisor import ServiceSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from qdash.runtime.binaries.agent_runtime import UnreleasedVersionError
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.supervisor import Reporter

AGENT_RUNTIME_SERVICE = "Agent Runtime (qdash-agent-runtime)"

LLM_PROVIDER_ENVS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "AWS_BEARER_TOKEN_BEDROCK",
    "CLASSIFIER_BASE_URL",
    "CLASSIFIER_API_KEY",
)
COMPATIBLE_URL_PREFIX = "OPENAI_COMPATIBLE_BASE_URL_"
COMPATIBLE_KEY_PREFIX = "OPENAI_COMPATIBLE_API_KEY_"
KEYLESS_CREDENTIAL = "openai-compatible"
"""The key of an OpenAI-compatible endpoint without one, as in ``compose.yaml``: Pi hides the
models that have no credential."""


class AgentTokenError(SupervisorError):
    """The file of the shared secret is a link or no regular file."""


@dataclass(frozen=True)
class AgentRuntimePlan:
    """The managed Agent Runtime to run: its binary and version."""

    binary: Path
    version: str
    serves_mcp: bool = False
    """Whether Caddy sends ``/mcp`` to it (:func:`agent_serves_mcp`)."""


def has_llm_provider_config(environ: Mapping[str, str]) -> bool:
    """Whether ``environ`` holds a credential or an address of a model provider."""
    return any(
        value.strip()
        for name, value in environ.items()
        if name in LLM_PROVIDER_ENVS
        or name.startswith((COMPATIBLE_URL_PREFIX, COMPATIBLE_KEY_PREFIX))
    )


def runs_managed_agent_runtime(
    environ: Mapping[str, str], *, agent_enabled: bool, agent_path: str | None = None
) -> bool:
    """Whether an instance with these settings wants an Agent Runtime of its own.

    For ``--ephemeral --demo``, ``environ`` is that of
    :func:`qdash.runtime.local.env.instance_environ`.
    """
    if not agent_enabled or environ.get(AGENT_RUNTIME_URL_ENV, "").strip():
        return False
    return (
        agent_path is not None
        or bool(environ.get(AGENT_RUNTIME_PATH_ENV, "").strip())
        or has_llm_provider_config(environ)
    )


def unreleased_agent_runtime(
    environ: Mapping[str, str], *, agent_enabled: bool, agent_path: str | None = None
) -> UnreleasedVersionError | None:
    """Why the Agent Runtime this instance wants cannot start, or None.

    A source checkout or a beta has no binary to download; the start then goes on without it.
    """
    if not runs_managed_agent_runtime(environ, agent_enabled=agent_enabled, agent_path=agent_path):
        return None
    return unreleased_problem(agent_path, environ)


def starts_managed_agent_runtime(
    environ: Mapping[str, str], *, agent_enabled: bool, agent_path: str | None = None
) -> bool:
    """Whether the instance starts its Agent Runtime: it wants one, and there is a binary."""
    return (
        runs_managed_agent_runtime(environ, agent_enabled=agent_enabled, agent_path=agent_path)
        and unreleased_problem(agent_path, environ) is None
    )


def agent_serves_mcp(environ: Mapping[str, str], *, proxy: bool, mcp: bool) -> bool:
    """Whether a running managed Agent Runtime answers ``/mcp`` behind the managed Caddy.

    Not with ``--no-mcp``, and not in place of the server ``QDASH_MCP_URL`` names.
    """
    return proxy and mcp and external_mcp_env(environ) is None


def _read_private_file(path: Path) -> str:
    """The text of the regular file ``path``, after making it readable by its owner only.

    Every check is of the open descriptor, so ``path`` cannot be swapped between them.
    Raises :class:`FileNotFoundError` without a file, and :class:`AgentTokenError` for a link or
    anything else that is no regular file, which is left as it is.
    """
    try:
        # O_NONBLOCK: opening a FIFO would otherwise wait for a writer.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
        msg = f"{path} is a symbolic link; remove it, and the next start creates the file"
        raise AgentTokenError(msg) from exc
    try:
        mode = os.fstat(descriptor).st_mode
        if not stat.S_ISREG(mode):
            msg = f"{path} is not a regular file; remove it, and the next start creates the file"
            raise AgentTokenError(msg)
        if mode & 0o077:
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, encoding="utf-8", errors="replace", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(descriptor)


def load_or_create_agent_token(path: Path) -> None:
    """Make ``path`` hold the secret the API and the Agent Runtime share; only its owner reads it.

    An existing secret is kept. An empty file, which an interrupted start left, is replaced.
    Raises :class:`AgentTokenError` when ``path`` is a link or no regular file.
    """
    try:
        if _read_private_file(path).strip():
            return
        path.unlink()
    except FileNotFoundError:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # O_EXCL also refuses a link that appeared since.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(secrets.token_hex(32))


def prepare_agent_runtime(
    agent_path: str | None,
    reporter: Reporter,
    *,
    environ: Mapping[str, str] | None = None,
    serves_mcp: bool = False,
    cancelled: Callable[[], bool],
) -> AgentRuntimePlan:
    """Resolve ``qdash-agent-runtime``, downloading the binary of this QDash release if needed."""
    from qdash.runtime.binaries.agent_runtime import agent_runtime_version, resolve_agent_runtime

    reporter.step("Resolving qdash-agent-runtime")
    resolved = resolve_agent_runtime(
        agent_path,
        environ=environ,
        on_download=lambda release: reporter.step(f"Downloading {release.url}"),
        cancelled=cancelled,
    )
    version = agent_runtime_version(resolved.path)
    reporter.ok(f"qdash-agent-runtime {version}", f"{resolved.source}: {resolved.path}")
    return AgentRuntimePlan(resolved.path, version, serves_mcp)


def agent_runtime_env(
    base_env: Mapping[str, str],
    layout: InstanceLayout,
    *,
    api_port: int,
    public_url: str,
    agent_port: int,
) -> dict[str, str]:
    """The environment of the Agent Runtime, from the children's environment ``base_env``.

    ``base_env`` holds the token file. Only :func:`qdash.runtime.child_env.agent_env` passes
    through, such as the model credentials and an ``AGENT_SANDBOX_SOCKET`` the user set. ``QDASH_BASE_URL`` always names this instance's API, as for ``qdash-mcp``.
    """
    from qdash.common.config.paths import resolve_config_dir, resolve_config_override_dir

    env = agent_env(base_env)
    for name in [name for name in env if name.startswith(COMPATIBLE_URL_PREFIX)]:
        key = COMPATIBLE_KEY_PREFIX + name.removeprefix(COMPATIBLE_URL_PREFIX)
        if env[name].strip() and not env.get(key, "").strip():
            env[key] = KEYLESS_CREDENTIAL
    config_dir = resolve_config_dir(base_env)
    override_dir = resolve_config_override_dir(config_dir, base_env)
    if override_dir is not None:
        env[CONFIG_OVERRIDE_DIR_ENV] = str(override_dir.absolute())
    return env | {
        CONFIG_DIR_ENV: str(config_dir.absolute()),
        BASE_URL_ENV: f"http://{LOOPBACK}:{api_port}/api",
        WEB_URL_ENV: base_env.get("CLIENT_URL", "").strip() or public_url,
        "AGENT_RUNTIME_HOST": LOOPBACK,
        "PORT": str(agent_port),
        "AGENT_STATE_DIR": str(layout.agent_state_dir),
        "PI_CODING_AGENT_DIR": str(layout.agent_dir),
        "AGENT_WORK_DIR": str(layout.agent_work_dir),
    }


def agent_runtime_argv(plan: AgentRuntimePlan, *, port: int) -> list[str]:
    """``qdash-agent-runtime`` on the loopback interface."""
    return [str(plan.binary), "--host", LOOPBACK, "--port", str(port)]


def agent_runtime_service(
    plan: AgentRuntimePlan,
    layout: InstanceLayout,
    *,
    base_env: Mapping[str, str],
    api_port: int,
    public_url: str,
    agent_port: int,
    ready: Callable[[str], Callable[[], bool]],
) -> ServiceSpec:
    """The supervised Agent Runtime; ``ready(url)`` builds the check that ``url`` answers."""
    address = f"http://{LOOPBACK}:{agent_port}"
    return ServiceSpec(
        name=AGENT_RUNTIME_SERVICE,
        argv=agent_runtime_argv(plan, port=agent_port),
        env=agent_runtime_env(
            base_env, layout, api_port=api_port, public_url=public_url, agent_port=agent_port
        ),
        log_name="agent-runtime.log",
        ready=ready(f"{address}/health"),
        ready_timeout=60.0,
        # Above its own 10 seconds for running turns and the 2 until it exits by force.
        stop_timeout=15.0,
        address=address,
        starting_message=f"Starting the Agent Runtime {plan.version}",
        ready_message="Agent Runtime ready"
        + (" (AI features and remote MCP)" if plan.serves_mcp else " (AI features)"),
    )
