"""The canonical list of the environment variables QDash reads or sets.

Each :class:`EnvVarSpec` records who reads the variable (``owners``), the default its owner
applies, and whether its value is a secret. ``tests/infra/test_runtime_parity.py`` checks that
every variable of ``.env.example``, ``deploy/.env.example``, :class:`qdash.config.Settings`,
and :func:`qdash.runtime.local.env.service_env` is registered here, so a new variable cannot
reach one deployment (Docker Compose or ``qdash server start``) without the other being
considered.

``client_only`` variables belong to the SDK and the API clients (``QDASH_BASE_URL``,
``QDASH_API_TOKEN``); a server process never reads them and the managed instance never sets
them. ``host_only`` variables only make sense outside a container, such as ``QDASH_HOME``.

:func:`redact_value` is the one way to print a variable's value: a secret becomes ``***`` and
a URL loses its credentials.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

if TYPE_CHECKING:
    from collections.abc import Mapping

Category = Literal[
    "paths",
    "public",
    "api",
    "ui",
    "mongo",
    "prefect",
    "worker",
    "agent",
    "backend",
    "auth",
    "integration",
    "client",
    "compose",
    "system",
]
Owner = Literal[
    "api", "worker", "runtime", "caddy", "agent-runtime", "mcp", "compose", "client", "plugin"
]
Kind = Literal["string", "path", "path-list", "url", "port", "positive-int", "int", "bool"]

REDACTED = "***"


@dataclass(frozen=True)
class EnvVarSpec:
    """One environment variable: its name, who reads it, and how to show its value."""

    name: str
    category: Category
    owners: tuple[Owner, ...]
    default: str | None = None
    """The value the owner uses when the variable is unset; None when there is none."""
    kind: Kind = "string"
    secret: bool = False
    host_only: bool = False
    client_only: bool = False
    description: str = ""
    replaced_by: str | None = None
    """The variable that replaces this legacy name; ``config validate`` warns when it is set."""


_API_WORKER: tuple[Owner, ...] = ("api", "worker")
_SERVER: tuple[Owner, ...] = ("api", "worker", "runtime")
_AGENT: tuple[Owner, ...] = ("agent-runtime",)


def _specs() -> tuple[EnvVarSpec, ...]:
    s = EnvVarSpec
    return (
        # Directories
        s("QDASH_HOME", "paths", ("runtime", "compose"), kind="path", host_only=True,
          description="Home of a managed local instance; default $XDG_DATA_HOME/qdash. For "
          "Compose, the host root of data/ and config.d/; default the project directory"),
        s("QDASH_CONFIG_DIR", "paths", (*_SERVER, "agent-runtime"), kind="path",
          description="QDash configuration tree; Compose sets /app/config"),
        s("QDASH_CONFIG_OVERRIDE_DIR", "paths", (*_SERVER, "agent-runtime", "compose"),
          kind="path",
          description="Site overrides merged over the configuration tree; in .env, the host "
          "directory Compose mounts at /app/config.d (default ./config.d)"),
        s("QDASH_CONFIG_OVERRIDE_PATH", "compose", ("compose",), default="./config.d",
          kind="path", host_only=True,
          description="Legacy Compose alias of QDASH_CONFIG_OVERRIDE_DIR",
          replaced_by="QDASH_CONFIG_OVERRIDE_DIR"),
        s("QDASH_LOG_DIR", "paths", _SERVER, kind="path", description="Log file directory"),
        s("CALIB_DATA_PATH", "paths", (*_SERVER, "compose"), default="./data/calib",
          kind="path",
          description="Calibration data; a host path in .env, /app/calib_data in Compose"),
        s("QUBEX_CONFIG_PATH", "paths", ("worker", "runtime", "compose", "plugin"), kind="path",
          description="Qubex configuration tree (chip directories); in .env, the host "
          "directory Compose mounts at /app/config/qubex-config"),
        s("CONFIG_PATH", "paths", ("worker", "runtime", "compose", "plugin"), kind="path",
          description="Legacy name of QUBEX_CONFIG_PATH", replaced_by="QUBEX_CONFIG_PATH"),
        s("CALIB_TASKS_EXTRA_PATHS", "paths", _SERVER, kind="path-list",
          description="Custom calibration task directories, os.pathsep-separated"),
        s("CALIB_TASKS_PATH", "paths", ("api", "compose"), kind="path",
          description="Mounted custom task source; set only by Compose"),
        s("CALIBTASKS_PATH", "paths", ("compose",), kind="path",
          description="Legacy name of CALIB_TASKS_PATH"),
        s("MONGO_DATA_PATH", "compose", ("compose",), default="./data/mongo/db",
          kind="path", host_only=True),
        s("POSTGRES_DATA_PATH", "compose", ("compose",), default="./data/postgres",
          kind="path", host_only=True),
        s("QDASH_UI_DIR", "paths", ("runtime",), kind="path", host_only=True,
          description="Built web UI the native server serves"),
        s("QDASH_MONGOD_PATH", "paths", ("runtime",), kind="path", host_only=True,
          description="mongod binary instead of the pinned download"),
        s("QDASH_CADDY_PATH", "paths", ("runtime",), kind="path", host_only=True,
          description="caddy binary instead of the pinned download"),
        s("QDASH_MCP_PATH", "paths", ("runtime",), kind="path", host_only=True,
          description="qdash-mcp binary instead of the one of the QDash release"),
        s("QDASH_AGENT_RUNTIME_PATH", "paths", ("runtime",), kind="path", host_only=True,
          description="qdash-agent-runtime binary instead of the one of the QDash release; the "
          "managed instance then runs it without a model credential too"),
        s("XDG_DATA_HOME", "system", ("runtime",), kind="path", host_only=True),
        s("XDG_CONFIG_HOME", "system", ("runtime", "client"), kind="path", host_only=True),
        s("XDG_STATE_HOME", "system", ("worker",), kind="path", host_only=True),
        # Public addresses and the web UI
        s("CLIENT_URL", "public", ("api", "caddy", "compose"), default="", kind="url",
          description="Browser-facing QDash URL"),
        s("QDASH_PORT", "public", ("api", "compose", "runtime"), default="5714", kind="port",
          description="Port browsers open: Compose publishes Caddy on it, and qdash server "
          "start serves on it; the base of public_url"),
        s("UI_PORT", "public", ("api", "compose", "runtime"), default="5714", kind="port",
          description="Legacy Compose alias of QDASH_PORT; the public_url port without it",
          replaced_by="QDASH_PORT"),
        s("QDASH_PUBLIC_HOST", "public", ("api", "runtime"), default="localhost", host_only=True,
          description="Host of public_url without CLIENT_URL; a managed instance sets it"),
        s("QDASH_PREFECT_PUBLIC_URL", "public", ("api", "runtime"), default="", kind="url",
          description="Browser-facing Prefect UI; empty means <public_url>/prefect"),
        s("QDASH_MANAGED_PROXY", "public", ("api", "runtime"), kind="bool", host_only=True,
          description="Whether the managed instance runs its Caddy; the instance sets it"),
        # Remote MCP: in the Agent Runtime, or qdash-mcp beside a managed instance
        s("QDASH_CF_ISSUER", "public", ("api",), kind="url",
          description="Cloudflare Access team issuer for Remote MCP"),
        s("QDASH_CF_WEB_AUD", "public", ("api",),
          description="Access audience for account linking on the web application"),
        s("QDASH_CF_MCP_AUD", "public", ("api", "agent-runtime"),
          description="Distinct Access audience for read-only /mcp/<project-id>"),
        s("QDASH_MANAGED_MCP", "public", ("api", "runtime"), kind="bool", host_only=True,
          description="Whether the managed instance serves /mcp with its qdash-mcp or Agent "
          "Runtime; the instance sets it"),
        s("QDASH_MCP_URL", "public", ("api", "runtime"), kind="url", host_only=True,
          description="MCP server the managed Caddy serves at /mcp instead of its qdash-mcp"),
        s("QDASH_MCP_VERSION", "public", ("runtime",), host_only=True,
          description="QDash release whose qdash-mcp is downloaded; default the installed one"),
        s("QDASH_MCP_HOST", "public", ("mcp",), default="127.0.0.1",
          description="Interface qdash-mcp serve binds"),
        s("QDASH_MCP_PORT", "public", ("mcp",), default="8003", kind="port",
          description="Port qdash-mcp serve binds"),
        s("QDASH_MCP_READ_ONLY", "public", ("mcp", "agent-runtime"), kind="bool",
          description="1 or true offers MCP clients the read-only tools, plus qdash_give_feedback "
          "unless QDASH_MCP_FEEDBACK=0"),
        s("QDASH_MCP_CODE_MODE", "public", ("mcp", "agent-runtime"), kind="bool",
          description="0 or false leaves out qdash_search and qdash_execute"),
        s("QDASH_MCP_FEEDBACK", "public", ("mcp", "agent-runtime", "api"), default="1",
          kind="bool",
          description="0 or false leaves out qdash_give_feedback and refuses agent feedback, "
          "whatever mode a user chose"),
        s("QDASH_MCP_TELEMETRY", "public", ("mcp", "agent-runtime"), default="1", kind="bool",
          description="0 or false logs no JSON line per MCP tool call, counts none in the "
          "project's MCP usage, and adds no recent tool calls to agent feedback"),
        s("QDASH_WEB_URL", "public", ("mcp", "agent-runtime"), kind="url",
          description="QDash web UI address for links in MCP tool results"),
        s("API_CORS_ORIGINS", "api", ("api",), description="Allowed CORS origins"),
        s("UI_DEV_PORT", "ui", ("runtime",), default="5713", kind="port", host_only=True,
          description="Vite dev server of qdash server start --dev"),
        s("DEFAULT_THEME", "ui", ("caddy", "runtime", "compose"), default="light"),
        s("NEXT_PUBLIC_DEFAULT_THEME", "ui", ("caddy", "runtime"), default="light",
          description="Legacy name of DEFAULT_THEME"),
        s("API_URL", "ui", ("caddy",), default="/api", kind="url",
          description="API base URL the browser uses"),
        # Caddy, config/caddy: set by Compose or by the managed instance, not by users
        s("QDASH_LISTEN_ADDR", "public", ("caddy", "runtime"), default=":80",
          description="Site address Caddy serves, without a host name"),
        s("QDASH_LISTEN_HOST", "public", ("caddy", "runtime"), default="",
          description="Interface Caddy binds; empty means every interface"),
        s("QDASH_STATIC_ROOT", "ui", ("caddy", "runtime"), default="/srv", kind="path",
          description="Built web UI Caddy serves"),
        s("QDASH_RUNTIME_CONFIG_DIR", "ui", ("caddy", "runtime"), default="/srv", kind="path",
          description="Directory of runtime-config.js; the image uses QDASH_STATIC_ROOT"),
        s("QDASH_API_UPSTREAM", "public", ("caddy", "runtime", "compose"),
          description="host:port of the API behind Caddy"),
        s("QDASH_PREFECT_UPSTREAM", "public", ("caddy", "runtime"),
          default="prefect-server:4200", description="host:port of Prefect behind Caddy"),
        s("QDASH_UI_UPSTREAM", "public", ("caddy", "runtime", "compose"),
          description="host:port of the Vite dev server behind Caddyfile.dev"),
        s("QDASH_AGENT_RUNTIME_UPSTREAM", "public", ("caddy", "runtime", "compose"),
          default="agent-runtime:8002", description="host:port that serves /mcp"),
        # API
        s("ENV", "api", ("api", "caddy", "compose", "runtime", "mcp", "agent-runtime"),
          default="dev",
          description="Environment badge, Compose project name, and remote MCP server title"),
        s("API_PORT", "api", ("api", "runtime", "compose"), default="5715", kind="port",
          description="Port the API binds in a container or with --external; legacy alias of "
          "QDASH_PORT for qdash server start"),
        s("API_WORKERS", "api", ("runtime", "compose"), default="4", kind="positive-int",
          description="gunicorn processes of the API container; uvicorn ignores it"),
        s("API_LOG_LEVEL", "api", ("runtime", "compose"), default="info",
          description="gunicorn log level of the API container; uvicorn ignores it"),
        s("FORWARDED_ALLOW_IPS", "api", ("api", "runtime"), default="127.0.0.1",
          description="Peers whose X-Forwarded headers uvicorn or gunicorn trusts"),
        s("LOG_LEVEL", "api", _SERVER, default="INFO"),
        s("TIMEZONE", "api", ("api", "caddy", "runtime"), default="Asia/Tokyo"),
        s("QDASH_SLOW_REQUEST_MS", "api", ("api",), default="500", kind="int"),
        s("QDASH_FIGURE_PREVIEW_CACHE_DIR", "api", ("api",), kind="path",
          description="Disk cache of resized figures; default .figure-preview-cache in "
          "CALIB_DATA_PATH, which a relative path is read against too; off, none, or 0 turns "
          "it off"),
        s("QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES", "api", ("api",), default="536870912",
          kind="int", description="Size limit of that disk cache; 0 turns it off"),
        s("PI_AGENT_RUNTIME_URL", "agent", ("api", "compose"), kind="url",
          description="Agent Runtime the API calls; without it, qdash server start runs its "
          "own once a model credential is set, and the AI features are off otherwise"),
        s("QDASH_AGENT_RUNTIME_VERSION", "agent", ("runtime",), host_only=True,
          description="QDash release whose qdash-agent-runtime is downloaded; default the "
          "installed one"),
        s("QDASH_MANAGED_AGENT_RUNTIME", "agent", ("api", "runtime"), kind="bool",
          host_only=True,
          description="Whether the managed instance runs its Agent Runtime; the instance sets it"),
        s("METRIC_RUNNER_MODE", "api", ("api",), default="socket",
          description="local runs metric scripts inside the API process, for development"),
        s("METRIC_RUNNER_SOCKET", "api", ("api",), default="/run/metric-runner/metric.sock",
          kind="path", description="Unix socket of the isolated metric script runner"),
        s("QDASH_VERSION", "compose", ("compose",), default="latest",
          description="Image tag of the published qdash-* images, such as beta or latest"),
        s("QDASH_WHEEL_VERSION", "compose", ("compose",),
          description="PEP 440 version of the qdash wheels deploy/compose.build.yaml builds; "
          "unset, the build derives one"),
        s("QDASH_LOCAL_IMAGE_TAG", "compose", ("compose",), default="local",
          description="Tag of the images deploy/compose.build.yaml builds from source"),
        s("QDASH_BUILD_REVISION", "compose", ("compose",), default="",
          description="Commit recorded as the org.opencontainers.image.revision label of the "
          "images deploy/compose.build.yaml builds; the source tasks set it from Git"),
        s("QDASH_IMAGE_REGISTRY", "compose", ("compose",), default="ghcr.io/oqtopus-team"),
        s("MONGO_EXPRESS_PORT", "compose", ("compose",), default="8081", kind="port"),
        s("POSTGRES_PORT", "compose", ("compose",), default="5432", kind="port"),
        s("TUNNEL_TOKEN", "compose", ("compose",), secret=True),
        # MongoDB
        s("MONGO_HOST", "mongo", _SERVER, default="mongo",
          description="MongoDB host; mongo is the Compose service"),
        s("MONGO_PORT", "mongo", (*_SERVER, "compose"), default="27017", kind="port",
          description="Ignored when MONGO_HOST is mongo, which listens on 27017"),
        s("MONGO_DB_NAME", "mongo", _SERVER, default="qdash"),
        s("MONGO_INITDB_ROOT_USERNAME", "mongo", (*_SERVER, "compose")),
        s("MONGO_INITDB_ROOT_PASSWORD", "mongo", (*_SERVER, "compose"), secret=True),
        s("MONGO_VERSION", "compose", ("compose",), description="MongoDB image tag"),
        s("QDASH_MONGO_MAX_POOL_SIZE", "worker", ("worker",), default="10",
          kind="positive-int", description="MongoDB pool of each worker process"),
        # Prefect
        s("PREFECT_API_URL", "prefect", _SERVER, default="http://prefect-server:4200/api",
          kind="url"),
        s("PREFECT_PORT", "compose", ("compose",), default="4200", kind="port"),
        s("PREFECT_HOME", "prefect", ("runtime", "worker"), kind="path"),
        s("PREFECT_SERVER_DATABASE_CONNECTION_URL", "prefect", ("runtime",), kind="url",
          secret=True),
        s("PREFECT_API_DATABASE_CONNECTION_URL", "prefect", ("runtime", "compose"),
          kind="url", secret=True),
        s("PREFECT_SERVER_API_HOST", "prefect", ("runtime",)),
        s("PREFECT_SERVER_API_PORT", "prefect", ("runtime",), kind="port"),
        s("PREFECT_API_KEY", "prefect", _SERVER, secret=True),
        s("PREFECT_API_AUTH_STRING", "prefect", _SERVER, secret=True),
        s("PREFECT_SERVER_API_AUTH_STRING", "prefect", ("runtime",), secret=True),
        s("PREFECT_PROFILE", "prefect", _SERVER),
        s("PREFECT_PROFILES_PATH", "prefect", _SERVER, kind="path"),
        s("PREFECT_UI_API_URL", "prefect", ("runtime", "compose"), kind="url"),
        s("PREFECT_SERVER_UI_API_URL", "prefect", ("runtime", "compose"), kind="url"),
        s("PREFECT_SERVER_UI_SERVE_BASE", "prefect", ("runtime", "compose")),
        s("PREFECT_SERVER_UI_STATIC_DIRECTORY", "prefect", ("runtime",), kind="path",
          description="Where Prefect builds the copy of its UI for the base path"),
        s("PREFECT_SERVER_API_CSRF_PROTECTION_ENABLED", "prefect", ("runtime", "compose"),
          kind="bool"),
        s("PREFECT_LOGGING_SETTINGS_PATH", "prefect", ("worker", "compose"), kind="path"),
        s("PREFECT_LOGGING_HANDLERS_FILE_FILENAME", "prefect", ("worker",), kind="path"),
        s("POSTGRES_USER", "compose", ("compose",), default="postgres"),
        s("POSTGRES_PASSWORD", "compose", ("compose",), secret=True),
        s("POSTGRES_DB", "compose", ("compose",), default="prefect"),
        # Worker
        s("QDASH_WORK_POOL", "worker", ("worker",), default="user-flows-pool"),
        s("QDASH_WORKER_ROLE", "worker", ("worker",), default="default"),
        s("OMP_NUM_THREADS", "worker", ("worker", "compose"), default="1",
          kind="positive-int"),
        s("OPENBLAS_NUM_THREADS", "worker", ("worker", "compose"), default="1",
          kind="positive-int"),
        s("MKL_NUM_THREADS", "worker", ("worker", "compose"), default="1",
          kind="positive-int"),
        s("NUMEXPR_NUM_THREADS", "worker", ("worker", "compose"), default="1",
          kind="positive-int"),
        s("QDASH_MAX_PARALLEL_WORKERS", "worker", _API_WORKER, kind="positive-int"),
        s("QDASH_SKIP_FIGURE_PNG_EXPORT", "worker", _API_WORKER, default="false",
          kind="bool"),
        s("QDASH_DASK_WORKER_MEMORY_LIMIT", "worker", ("worker",)),
        # Backends
        s("DEFAULT_BACKEND", "backend", _SERVER,
          description="Empty leaves the choice to default_backend in plugins.yaml"),
        s("QUBEX_CONFIGURATION_MODE", "backend", ("plugin",)),
        s("HARDWARE_CONFIG_TYPE", "backend", ("plugin",)),
        # Sign-in and service credentials
        s("QDASH_ADMIN_USERNAME", "auth", ("api", "runtime")),
        s("QDASH_ADMIN_PASSWORD", "auth", ("api", "runtime"), secret=True),
        s("AGENT_RUNTIME_TOKEN", "auth", ("api", "agent-runtime"), secret=True),
        s("AGENT_RUNTIME_TOKEN_FILE", "auth", ("api", "agent-runtime"), kind="path"),
        # Agent Runtime: set by Compose, its image, or the managed instance
        s("AGENT_RUNTIME_HOST", "agent", _AGENT,
          description="Interface the Agent Runtime binds; empty means every interface"),
        s("PORT", "agent", _AGENT, default="8002", kind="port",
          description="Port the Agent Runtime binds"),
        s("AGENT_STATE_DIR", "agent", _AGENT, default="/app/state", kind="path",
          description="Durable conversations"),
        s("PI_CODING_AGENT_DIR", "agent", _AGENT, default="/app/.pi-agent", kind="path",
          description="Generated model settings"),
        s("AGENT_WORK_DIR", "agent", _AGENT, default="/app/workspace", kind="path",
          description="Working directory of the agent's own process"),
        s("AGENT_SANDBOX_SOCKET", "agent", ("api", *_AGENT, "compose"), kind="path",
          description="Socket of the agent-sandbox container; without it the agent has no shell "
          "or files"),
        s("AGENT_EXEC_SOCKET", "agent", ("api", *_AGENT, "compose"), kind="path",
          description="Legacy name of AGENT_SANDBOX_SOCKET"),
        # Agent models
        s("QDASH_AGENT_PROFILE", "agent", _AGENT),
        s("OPENAI_API_KEY", "agent", _AGENT, secret=True),
        s("ANTHROPIC_API_KEY", "agent", _AGENT, secret=True),
        s("GEMINI_API_KEY", "agent", _AGENT, secret=True),
        *(
            spec
            for suffix in ("CHAT", "EVALUATION", "DEEPSEEK")
            for spec in (
                s(f"OPENAI_COMPATIBLE_BASE_URL_{suffix}", "agent", _AGENT, kind="url"),
                s(f"OPENAI_COMPATIBLE_API_KEY_{suffix}", "agent", _AGENT, secret=True),
            )
        ),
        s("CLASSIFIER_BASE_URL", "agent", _AGENT, kind="url"),
        s("CLASSIFIER_API_KEY", "agent", _AGENT, secret=True),
        s("CF_ACCESS_CLIENT_ID", "agent", _AGENT, secret=True),
        s("CF_ACCESS_CLIENT_SECRET", "agent", _AGENT, secret=True),
        s("AWS_REGION", "agent", _AGENT),
        s("AWS_BASE_URL", "agent", _AGENT, kind="url"),
        s("AWS_BEARER_TOKEN_BEDROCK", "agent", _AGENT, secret=True),
        # Integrations
        s("QDASH_SLACK_WEBHOOK_URL", "integration", ("plugin",), kind="url", secret=True),
        s("QDASH_SLACK_BOT_TOKEN", "integration", ("plugin",), secret=True),
        s("QDASH_SLACK_CHANNEL_ID", "integration", ("plugin",)),
        s("QDASH_SLACK_AGENT_CHANNEL_ID", "integration", ("plugin",)),
        s("QDASH_SLACK_EVENTS", "integration", ("plugin",)),
        s("CONFIG_REPO_URL", "integration", ("api",), kind="url"),
        s("KNOWLEDGE_REPO_URL", "integration", ("api", "compose"), kind="url"),
        s("GITHUB_TOKEN", "integration", ("api",), secret=True),
        s("GITHUB_USER", "integration", ("api",)),
        s("QDASH_GIT_TOKEN", "integration", ("api",), secret=True),
        # SDK and API clients; never read by a server process
        s("QDASH_BASE_URL", "client", ("client", "agent-runtime", "mcp"), kind="url",
          client_only=True),
        s("QDASH_API_TOKEN", "client", ("client",), secret=True, client_only=True),
        s("QDASH_USERNAME", "client", ("client",), client_only=True),
        s("QDASH_PASSWORD", "client", ("client",), secret=True, client_only=True),
        s("QDASH_PASSWORD_ENV", "client", ("client",), default="QDASH_PASSWORD",
          client_only=True),
        s("QDASH_PROJECT_ID", "client", ("client",), client_only=True),
        s("QDASH_CF_ACCESS_CLIENT_ID", "client", ("client",), secret=True, client_only=True),
        s("QDASH_CF_ACCESS_CLIENT_SECRET", "client", ("client",), secret=True,
          client_only=True),
        s("QDASH_TIMEOUT_SECONDS", "client", ("client",), default="30", client_only=True),
        s("QDASH_VERIFY_TLS", "client", ("client",), default="true", kind="bool",
          client_only=True),
        s("QDASH_PROXY", "client", ("client",), kind="url", client_only=True),
        s("QDASH_USER_AGENT", "client", ("client",), client_only=True),
        s("QDASH_RETRY_MAX_ATTEMPTS", "client", ("client",), default="3", kind="int",
          client_only=True),
        s("QDASH_LOCAL_TOKEN", "client", ("client",), secret=True, client_only=True),
    )  # fmt: skip


ENV_REGISTRY: tuple[EnvVarSpec, ...] = _specs()
"""Every registered variable, in a stable order."""

ENV_VARS: Mapping[str, EnvVarSpec] = MappingProxyType({spec.name: spec for spec in ENV_REGISTRY})
"""The registered variables by name."""

WORKER_RESOURCE_ENVS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "QDASH_MONGO_MAX_POOL_SIZE",
)
"""The variables ``qdash.workflow.start_worker.RESOURCE_DEFAULTS`` sets when they are unset."""


def worker_resource_defaults() -> dict[str, str]:
    """The registered defaults of :data:`WORKER_RESOURCE_ENVS`, as the worker applies them."""
    return {name: ENV_VARS[name].default or "" for name in WORKER_RESOURCE_ENVS}


def legacy_env_names() -> dict[str, str]:
    """Each legacy variable that still works, with the variable that replaces it."""
    return {spec.name: spec.replaced_by for spec in ENV_REGISTRY if spec.replaced_by is not None}


def client_only_env_names() -> frozenset[str]:
    """The variables only the SDK and the API clients read."""
    return frozenset(spec.name for spec in ENV_REGISTRY if spec.client_only)


_SECRET_NAME = re.compile(
    r"(?:^|_)(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|PRIVATE_KEY|ACCESS_KEY|AUTH_STRING"
    r"|CREDENTIALS?)(?:_|$)"
)
"""Name components that mark a secret even when the variable is not registered."""


def is_secret_env(name: str) -> bool:
    """Whether the value of ``name`` is a secret: registered as one, or named like one."""
    spec = ENV_VARS.get(name)
    return (spec is not None and spec.secret) or _SECRET_NAME.search(name.upper()) is not None


def redact_url(text: str) -> str:
    """``text`` with URL credentials hidden: the userinfo and every query value become ``***``.

    A value that is not a URL is returned as it is, except that a bare ``user:pw@host`` loses
    its userinfo. A URL that cannot be parsed is replaced as a whole.
    """
    if "://" not in text:
        if "@" in text and " " not in text:
            return f"{REDACTED}@{text.rsplit('@', 1)[1]}"
        return text
    try:
        parts = urlsplit(text)
    except ValueError:
        return REDACTED
    netloc = parts.netloc
    if not netloc and "@" in parts.path:
        return REDACTED
    if "@" in netloc:
        netloc = f"{REDACTED}@{netloc.rsplit('@', 1)[1]}"
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        query = urlencode([(key, REDACTED) for key, _value in pairs], safe="*") or REDACTED
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def redact_value(name: str, value: str | None) -> str | None:
    """``value`` safe to print as the value of ``name``.

    A secret that is set becomes ``***`` (an empty one stays empty, so "set but blank" still
    shows); a registered path is shown as it is; any other value has its URL credentials
    hidden by :func:`redact_url`.
    """
    if value is None:
        return None
    if is_secret_env(name):
        return REDACTED if value else ""
    spec = ENV_VARS.get(name)
    if spec is not None and spec.kind in {"path", "path-list"}:
        return value  # a directory may contain "@", which is not a URL credential
    return redact_url(value)
