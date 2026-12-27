"""The environment of the children of a managed local instance (:mod:`qdash.runtime.local.runner`).

Every child inherits the shell's environment with the instance's own ports, homes, and Prefect
database, so it never reaches another instance's services; ``QDASH_PORT`` (or the legacy
``API_PORT``) and ``UI_DEV_PORT`` count as ports the user chose. ``--ephemeral --demo`` also drops
the host's hardware configuration and credentials (:func:`instance_environ`).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from qdash.common.env_registry import worker_resource_defaults
from qdash.runtime.child_env import is_provider_env
from qdash.runtime.env_file import API_PORT_ENV, PUBLIC_PORT_ENV, normalize_api_port
from qdash.runtime.paths import CONFIG_OVERRIDE_DIR_ENV, CONFIG_TREE_ENVS, select_config_tree

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.local.mongo import MongoCredentials
    from qdash.runtime.local.ports import Ports
    from qdash.runtime.local.runner import LocalOptions
    from qdash.runtime.server import ServerOptions

LOOPBACK = "127.0.0.1"
DEMO_BACKEND = "qubex_emulator"
PUBLIC_HOST_ENV = "QDASH_PUBLIC_HOST"
"""The host of the links the API returns, as ``Settings.qdash_public_host``."""
PREFECT_PUBLIC_URL_ENV = "QDASH_PREFECT_PUBLIC_URL"
"""The browser-facing Prefect UI, as ``Settings.qdash_prefect_public_url`` in ``qdash.config``."""
PREFECT_UI_API_URL_ENV = "PREFECT_SERVER_UI_API_URL"
"""The Prefect API address the Prefect UI calls from the browser."""
MANAGED_PROXY_ENV = "QDASH_MANAGED_PROXY"
"""Tells the API whether the managed Caddy runs, as in ``qdash.common.capabilities``."""
MANAGED_MCP_ENV = "QDASH_MANAGED_MCP"
"""Tells the API whether the instance serves ``/mcp`` itself, with its ``qdash-mcp`` or Agent
Runtime, as in ``qdash.common.capabilities``."""
MANAGED_AGENT_RUNTIME_ENV = "QDASH_MANAGED_AGENT_RUNTIME"
"""Tells the API whether the managed Agent Runtime runs, as in ``qdash.common.capabilities``."""
PREFECT_SERVE_BASE = "/prefect"
"""Where Caddy serves Prefect; ``compose.yaml`` sets the same base path."""

WORKER_DEFAULT_ENV: Mapping[str, str] = MappingProxyType(
    {
        **worker_resource_defaults(),
        "QDASH_MAX_PARALLEL_WORKERS": "16",
        "QDASH_SKIP_FIGURE_PNG_EXPORT": "false",
    }
)
"""The defaults ``compose.yaml`` gives ``user-flow-worker``: thread caps and resource limits.

``tests/infra/test_runtime_parity.py`` checks them against the Compose files."""

DEMO_DROPPED_PREFIXES = (
    "QUBEX_", "QIBOLAB_", "QDASH_SLACK_", "SLACK_", "METRIC_RUNNER_", "AGENT_RUNTIME_",
    "AGENT_SANDBOX_", "QDASH_AGENT_",
)  # fmt: skip
"""Hardware-backend settings, service credentials, and the host's metric script runner and Agent
Runtime settings, which an ephemeral demo never inherits. Nor does it inherit the variables of
model providers (:func:`qdash.runtime.child_env.is_provider_env`)."""
DEMO_DROPPED_NAMES = (
    "QUBEX_CONFIG_PATH", "CONFIG_PATH", "HARDWARE_CONFIG_TYPE", "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR", "QDASH_CONFIG_OVERRIDE_PATH", "CONFIG_REPO_URL",
    "KNOWLEDGE_REPO_URL", "GITHUB_TOKEN", "GITHUB_USER", "QDASH_GIT_TOKEN", "TUNNEL_TOKEN",
    "PI_AGENT_RUNTIME_URL", "AGENT_RUNTIME_TOKEN", "AGENT_RUNTIME_TOKEN_FILE", "QDASH_MCP_URL",
    "AGENT_EXEC_SOCKET",
    "QDASH_ADMIN_USERNAME", "QDASH_ADMIN_PASSWORD", "POSTGRES_USER", "POSTGRES_PASSWORD",
)  # fmt: skip
"""Lab configuration, service addresses, tokens, and admin logins an ephemeral demo never inherits.

Without ``QDASH_CONFIG_DIR`` the demo reads the configuration bundled with QDash."""


def instance_environ(environ: Mapping[str, str], *, isolated_demo: bool) -> dict[str, str]:
    """``environ`` as this instance may use it: ``isolated_demo`` drops the host's settings."""
    if not isolated_demo:
        return dict(environ)
    return {
        name: value
        for name, value in environ.items()
        if not name.startswith(DEMO_DROPPED_PREFIXES)
        and name not in DEMO_DROPPED_NAMES
        and not is_provider_env(name)
    }


def _with_own_bin(env: dict[str, str]) -> dict[str, str]:
    bin_dir = str(Path(sys.executable).parent)
    entries = [entry for entry in env.get("PATH", "").split(os.pathsep) if entry]
    env["PATH"] = os.pathsep.join([bin_dir, *(entry for entry in entries if entry != bin_dir)])
    return env


_INHERITED_PREFECT_PREFIXES = ("PREFECT_SERVER_DATABASE_", "PREFECT_API_DATABASE_")
"""Prefect database settings, under either alias; the managed server owns its SQLite file."""
_INHERITED_PREFECT_NAMES = (
    "PREFECT_API_KEY",
    "PREFECT_API_AUTH_STRING",
    "PREFECT_SERVER_API_AUTH_STRING",
    "PREFECT_PROFILE",
    "PREFECT_PROFILES_PATH",
    "PREFECT_UI_API_URL",
    "PREFECT_SERVER_UI_API_URL",
    "PREFECT_SERVER_UI_SERVE_BASE",
)
"""Inherited Prefect settings that would point the children at another server or profile."""


def prefect_database_url(layout: InstanceLayout) -> str:
    """The SQLite database of the managed Prefect server."""
    return f"sqlite+aiosqlite:///{layout.prefect_dir / 'prefect.db'}"


def service_env(
    layout: InstanceLayout,
    ports: Ports,
    credentials: MongoCredentials | None,
    environ: Mapping[str, str] | None = None,
    *,
    dev: bool = False,
    ui_port: int | None = None,
    isolated_demo: bool = False,
    proxy: bool = False,
    managed_mcp: bool = False,
    public_host: str = LOOPBACK,
) -> dict[str, str]:
    """The environment of the children; ``credentials`` only for those that use MongoDB.

    With ``proxy``, ``ports.api`` is Caddy's public port: ``UI_PORT`` becomes it, and Prefect
    serves its UI under ``/prefect`` as in ``compose.yaml``, so flow run links, which default
    to ``<public URL>/prefect``, reach it through Caddy.

    Without ``proxy``, ``UI_PORT`` becomes ``ui_port`` (the managed Vite), else the API port,
    except that ``--dev`` (``dev``) without a managed Vite leaves it as inherited. Flow run
    links go to the managed Prefect server (``QDASH_PREFECT_PUBLIC_URL``), since nothing serves
    ``/prefect`` then, unless that is set; when it is, the Prefect UI calls its API at
    ``<that URL>/api``, so a reverse proxy in front of the Prefect server serves both.

    ``managed_mcp`` says whether the instance serves ``/mcp`` itself behind that Caddy. With
    ``ports.agent_internal``, the API uses the managed Agent Runtime on that port, with the
    secret in ``<home>/config/agent-runtime.token`` instead of an inherited one.

    ``public_host`` is the host of the address the services table shows. Links to the port this
    instance serves use it, because the sign-in cookie belongs to one host: ``localhost`` and
    ``127.0.0.1`` do not share it.

    ``QDASH_PORT`` and ``UI_PORT`` become the port that serves the UI, the same value, so
    ``Settings.public_url`` points at it. A ``QDASH_PORT`` the shell sets has already chosen
    ``ports.api`` (:func:`public_port_from_env`) and replaces a legacy ``UI_PORT``; without
    it, ``UI_PORT``, ``CLIENT_URL``, and ``QDASH_PREFECT_PUBLIC_URL`` are kept when set. Site
    overrides are read from ``<home>/config.d`` unless ``QDASH_CONFIG_OVERRIDE_DIR`` names
    another directory. ``isolated_demo``
    (``--ephemeral --demo``) also drops the host's configuration directories, hardware
    settings, and service credentials, keeps logs, calibration data, and the configuration tree
    in the temporary home, and makes ``qubex_emulator`` the default backend, so the demo never
    reaches a real device, account, or lab data whatever the shell or ``.env`` exports. Its
    Prefect links always point at its own server, and it reads no override directory: its
    ``QDASH_CONFIG_OVERRIDE_DIR`` is the temporary home's ``config.d``, which nothing creates.
    Leaving the variable unset would not do, because ``resolve_config_override_dir`` then falls
    back to a container's ``/app/config.d``.
    """
    given = os.environ if environ is None else environ
    env = _with_own_bin(instance_environ(given, isolated_demo=isolated_demo))
    # Another spelling would compete with the API_PORT set below.
    normalize_api_port(env)
    for name in ("MONGO_INITDB_ROOT_USERNAME", "MONGO_INITDB_ROOT_PASSWORD"):
        env.pop(name, None)
    if isolated_demo:
        env["DEFAULT_BACKEND"] = DEMO_BACKEND
    # Prefect reads PREFECT_SERVER_DATABASE_* before the PREFECT_API_DATABASE_* aliases, so an
    # inherited value under either name would take the managed server off its own database.
    for name in list(env):
        if name.startswith(_INHERITED_PREFECT_PREFIXES) or name in _INHERITED_PREFECT_NAMES:
            del env[name]
    database_url = prefect_database_url(layout)
    env |= {
        "QDASH_HOME": str(layout.home),
        "MONGO_HOST": LOOPBACK,
        "MONGO_PORT": str(ports.mongo),
        API_PORT_ENV: str(ports.api),
        "PREFECT_HOME": str(layout.prefect_dir),
        "PREFECT_API_URL": f"http://{LOOPBACK}:{ports.prefect}/api",
        "PREFECT_SERVER_DATABASE_CONNECTION_URL": database_url,
        "PREFECT_API_DATABASE_CONNECTION_URL": database_url,
        "PREFECT_SERVER_API_HOST": LOOPBACK,
        "PREFECT_SERVER_API_PORT": str(ports.prefect),
        MANAGED_PROXY_ENV: "true" if proxy else "false",
        MANAGED_MCP_ENV: "true" if managed_mcp else "false",
        MANAGED_AGENT_RUNTIME_ENV: "true" if ports.agent_internal is not None else "false",
    }
    if ports.agent_internal is not None:
        # The API and the runtime would prefer an inherited token to the file.
        env.pop("AGENT_RUNTIME_TOKEN", None)
        env["AGENT_RUNTIME_TOKEN_FILE"] = str(layout.agent_token_file)
        env["PI_AGENT_RUNTIME_URL"] = f"http://{LOOPBACK}:{ports.agent_internal}"
    if not env.get("MONGO_DB_NAME", "").strip():
        env["MONGO_DB_NAME"] = "qdash"
    if isolated_demo or not env.get("QDASH_LOG_DIR", "").strip():
        env["QDASH_LOG_DIR"] = str(layout.logs_dir)
    if isolated_demo or not env.get("CALIB_DATA_PATH", "").strip():
        env["CALIB_DATA_PATH"] = str(layout.calib_dir)
    # The configuration tree root that tree-based backends such as qubex_emulator resolve:
    # <home>/data/plugins/qubex by default. The legacy CONFIG_PATH mirrors it, so a plugin that
    # still reads only that name agrees.
    selected = select_config_tree(env)
    config_tree = selected[1] if selected is not None else str(layout.config_tree_dir)
    for name in CONFIG_TREE_ENVS:
        env[name] = config_tree
    # settings.public_url, the base of the links the API returns, defaults to the Compose UI
    # port 5714; a managed instance serves the UI from Caddy, the API, or the managed Vite.
    if proxy:
        served_on: int | None = ports.api
    else:
        served_on = ui_port if ui_port is not None else None if dev else ports.api
    # An inherited QDASH_PORT already chose ports.api; it never names another port here.
    public_port_given = bool(env.pop(PUBLIC_PORT_ENV, "").strip())
    legacy_ui_port = bool(env.get("UI_PORT", "").strip()) and not public_port_given
    explicit = legacy_ui_port or bool(env.get("CLIENT_URL", "").strip())
    if served_on is not None and not legacy_ui_port:
        # Kept with CLIENT_URL too: that names the links, this the port the instance serves.
        env[PUBLIC_PORT_ENV] = str(served_on)
    if served_on is not None and not explicit:
        env["UI_PORT"] = str(served_on)
    # Another UI_PORT is an address this instance does not serve or show.
    if served_on is not None and env.get("UI_PORT", "").strip() in {"", str(served_on)}:
        env[PUBLIC_HOST_ENV] = public_host
    prefect_public_url = env.get(PREFECT_PUBLIC_URL_ENV, "").strip()
    if proxy:
        env |= {
            PREFECT_UI_API_URL_ENV: f"{PREFECT_SERVE_BASE}/api",
            "PREFECT_SERVER_UI_SERVE_BASE": PREFECT_SERVE_BASE,
            "PREFECT_SERVER_UI_STATIC_DIRECTORY": str(layout.prefect_ui_dir),
            # The browser reaches Prefect with a cookie; require CSRF tokens, as Compose does.
            "PREFECT_SERVER_API_CSRF_PROTECTION_ENABLED": "true",
        }
        if isolated_demo:
            # Explicit, because an inherited CLIENT_URL would point the links elsewhere.
            env[PREFECT_PUBLIC_URL_ENV] = f"http://{public_host}:{ports.api}{PREFECT_SERVE_BASE}"
    elif isolated_demo or not prefect_public_url:
        env[PREFECT_PUBLIC_URL_ENV] = f"http://{LOOPBACK}:{ports.prefect}"
    else:
        # Prefect gives its UI PREFECT_API_URL, a loopback address, unless this is set; a
        # browser that reaches the UI through a proxy must call the API through it too.
        env[PREFECT_UI_API_URL_ENV] = f"{prefect_public_url.rstrip('/')}/api"
    if isolated_demo or not env.get(CONFIG_OVERRIDE_DIR_ENV, "").strip():
        env[CONFIG_OVERRIDE_DIR_ENV] = str(layout.config_override_dir)
    if credentials is not None:
        env["MONGO_INITDB_ROOT_USERNAME"] = credentials.username
        env["MONGO_INITDB_ROOT_PASSWORD"] = credentials.password
    return env


def worker_env(db_env: Mapping[str, str]) -> dict[str, str]:
    """The environment of the worker: ``db_env`` with :data:`WORKER_DEFAULT_ENV`.

    A default applies only to a variable that is unset or blank (empty or only whitespace); any
    other value from the shell or ``.env`` wins.
    """
    env = dict(db_env)
    for name, value in WORKER_DEFAULT_ENV.items():
        if not env.get(name, "").strip():
            env[name] = value
    return env


def _port_from_env(name: str, environ: Mapping[str, str] | None) -> int | None:
    from qdash.runtime.server import parse_port

    env = os.environ if environ is None else environ
    value = env.get(name, "")
    return parse_port(name, value) if value.strip() else None


def api_port_from_env(environ: Mapping[str, str] | None = None) -> int | None:
    """``API_PORT``, in any case, as a port, or None when it is unset or blank.

    Raises :class:`qdash.runtime.server.ServerOptionsError` for any other value that is not
    a port between 1 and 65535, instead of silently serving on the default.
    """
    env = dict(os.environ if environ is None else environ)
    normalize_api_port(env)
    return _port_from_env(API_PORT_ENV, env)


def public_port_from_env(environ: Mapping[str, str] | None = None) -> int | None:
    """The public port a managed instance serves: ``QDASH_PORT``, else ``API_PORT``, or None.

    Raises :class:`qdash.runtime.server.ServerOptionsError` for a value that is not a port,
    as :func:`api_port_from_env`; ``API_PORT`` is not read when ``QDASH_PORT`` is set.
    """
    env = os.environ if environ is None else environ
    public = _port_from_env(PUBLIC_PORT_ENV, env)
    return public if public is not None else api_port_from_env(env)


def ui_dev_port_from_env(environ: Mapping[str, str] | None = None) -> int | None:
    """``UI_DEV_PORT`` as a port, or None when it is unset or blank; as :func:`api_port_from_env`."""
    return _port_from_env("UI_DEV_PORT", environ)


def explicit_ports(
    server: ServerOptions,
    local: LocalOptions,
    environ: Mapping[str, str] | None = None,
    *,
    ui_dev: bool = False,
) -> set[str]:
    """The names in :meth:`Ports.by_name` the user chose: an option, ``QDASH_PORT`` or
    ``API_PORT``, or ``UI_DEV_PORT`` when ``ui_dev`` runs the Vite dev server."""
    explicit = {
        name
        for name, value in (
            ("api", server.port),
            ("prefect", local.prefect_port),
            ("mongo", local.mongo_port),
            ("ui_dev", local.ui_dev_port if ui_dev else None),
            ("mcp_internal", local.mcp_port),
            ("agent_internal", local.agent_port),
        )
        if value is not None
    }
    # An option wins without reading the variables, so an invalid one never stops the start.
    if server.port is None and public_port_from_env(environ) is not None:
        explicit.add("api")
    if ui_dev and ui_dev_port_from_env(environ) is not None:
        explicit.add("ui_dev")
    return explicit
