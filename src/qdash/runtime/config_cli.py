"""``qdash server config view`` and ``qdash server config validate``.

``view`` prints the configuration a server process would run with (:mod:`qdash.runtime.config_view`):
paths, public URLs, MongoDB and Prefect, ports, the default backend, and the worker defaults,
with ``--show-sources`` naming where each value comes from. ``validate`` checks the same
configuration and exits 1 on an error, 0 otherwise:

- Errors: the home or override directory inside the SDK's ``$XDG_CONFIG_HOME/qdash`` or
  holding a ``config.toml``, an invalid port or count, a value :class:`qdash.config.Settings`
  rejects, a ``QDASH_CADDY_PATH`` that is not an executable file (unless ``--no-proxy`` or
  ``--external``), a ``QDASH_MCP_PATH`` or ``QDASH_MCP_VERSION`` the managed ``qdash-mcp``
  could not use (unless it would not run), a ``QDASH_MCP_URL`` that the managed Caddy could not
  proxy ``/mcp`` to, a ``QDASH_AGENT_RUNTIME_PATH`` or ``QDASH_AGENT_RUNTIME_VERSION`` the managed
  Agent Runtime could not use (unless it would not run), an override YAML file that does not parse, and a plugin configuration that
  cannot be loaded: an ``app/plugins.yaml`` or ``plugins/<plugin id>.yaml`` that holds an unknown or
  invalid setting, a ``config`` that an enabled, installed plugin's ``config_schema``
  rejects, or a plugin file with an invalid name or a link out of the override directory. A
  ``plugins/*.yml`` file, which is never read, and a plugin or schema that cannot be loaded
  to check its ``config`` are warnings.
- Errors: a ``PI_AGENT_RUNTIME_URL`` that is not an ``http``/``https`` URL Caddy can proxy to
  (no host, a path, or credentials), and, without ``AGENT_RUNTIME_TOKEN``, an
  ``AGENT_RUNTIME_TOKEN_FILE`` that is not a readable, non-empty regular file. In a container a
  missing file is accepted: the Agent Runtime creates it on its first start. So is that of a
  managed Agent Runtime, which ``qdash server start`` creates.
- Warnings: an Agent Runtime address without a credential, or a credential without an address
  (:func:`_agent_runtime_findings`).
- Warnings: a legacy variable the user sets (``UI_PORT``, ``QDASH_CONFIG_OVERRIDE_PATH``,
  ``CONFIG_PATH``), which still works, with the name that replaces it (:data:`DEPRECATED_ENVS`),
  and a legacy ``app/workflow.yaml`` in the override directory, whose settings belong in
  ``plugins/qubex.yaml`` (:data:`LEGACY_WORKFLOW_OVERRIDE`), and, for a managed instance
  without ``QUBEX_CONFIG_PATH`` or ``CONFIG_PATH``, a non-empty legacy ``<home>/data/config-tree``
  that is still used instead of ``<home>/data/plugins/qubex`` (:func:`_legacy_config_tree_findings`).
- Warnings, outside a container only: values that belong to Docker Compose, such as
  ``MONGO_HOST=mongo``, a ``prefect-server`` URL, or ``/app/...`` paths that do not exist, and,
  for a managed instance, links that would point at another port than the one serving the UI.

Neither command starts, connects to, or writes anything, and neither prints a secret.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from qdash.common.env_registry import legacy_env_names
from qdash.runtime.config_view import (
    MODE_MANAGED,
    ConfigInputs,
    ConfigOptions,
    ConfigView,
    resolve_view,
)
from qdash.runtime.server import is_decimal

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping

    from qdash.common.config.plugins import PluginsConfig

Level = Literal["error", "warning", "note"]

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_USAGE = 2

COMPOSE_PREFECT_HOST = "prefect-server"
CONTAINER_ROOT = Path("/app")
SDK_CONFIG_FILE = "config.toml"
COMPOSE_PATH_ENVS = (
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_LOG_DIR",
    "CALIB_DATA_PATH",
    "QUBEX_CONFIG_PATH",
    "CONFIG_PATH",
)
"""Directories the Compose files set to container paths under ``/app``."""
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DEPRECATED_ENVS = legacy_env_names()
"""Legacy variables that still work, each with the variable that replaces it."""
LEGACY_WORKFLOW_OVERRIDE = "app/workflow.yaml"
"""The override file whose settings now belong in ``plugins/qubex.yaml``; it still works."""


@dataclass(frozen=True)
class Finding:
    """One result of ``validate``."""

    level: Level
    code: str
    message: str


def in_container(root: Path = Path("/")) -> bool:
    """Whether this process runs in a Docker or Podman container."""
    return (root / ".dockerenv").exists() or (root / "run" / ".containerenv").exists()


def _sdk_findings(inputs: ConfigInputs, effective: Mapping[str, str]) -> Iterator[Finding]:
    from qdash.runtime.paths import CONFIG_OVERRIDE_DIR_ENV, HOME_ENV, sdk_config_conflicts

    home = inputs.home if inputs.mode == MODE_MANAGED else None
    for message in sdk_config_conflicts(home, inputs.environ):
        yield Finding("error", "sdk-config-conflict", message)
    override = effective.get(CONFIG_OVERRIDE_DIR_ENV, "").strip()
    for name, directory in (
        (HOME_ENV, home),
        (CONFIG_OVERRIDE_DIR_ENV, Path(override) if override else None),
    ):
        if directory is not None and (directory / SDK_CONFIG_FILE).is_file():
            yield Finding(
                "error",
                "sdk-config-conflict",
                f"{name} {directory} holds {SDK_CONFIG_FILE}, the QDash SDK's client "
                "configuration; keep server files in a directory of their own",
            )


def _deprecated_findings(inputs: ConfigInputs) -> Iterator[Finding]:
    """A warning for each legacy variable the shell or ``--env-file`` sets; it still works."""
    for name, replacement in DEPRECATED_ENVS.items():
        if inputs.environ.get(name, "").strip():
            yield Finding(
                "warning",
                "deprecated-env-var",
                f"{name} is a legacy name that still works; set {replacement} instead",
            )


def _legacy_workflow_findings(effective: Mapping[str, str]) -> Iterator[Finding]:
    """A warning when the override directory holds the legacy ``app/workflow.yaml``."""
    from qdash.common.config.loader import WORKFLOW_PLUGIN_ID, WORKFLOW_PLUGIN_KEYS
    from qdash.common.config.paths import resolve_config_dir, resolve_config_override_dir

    override_dir = resolve_config_override_dir(resolve_config_dir(effective), effective)
    if override_dir is None or not (override_dir / LEGACY_WORKFLOW_OVERRIDE).is_file():
        return
    keys = ", ".join(WORKFLOW_PLUGIN_KEYS)
    yield Finding(
        "warning",
        "deprecated-config-file",
        f"{override_dir / LEGACY_WORKFLOW_OVERRIDE} is a legacy override that still works; "
        f"move its {keys} settings under config: in "
        f"{override_dir / 'plugins' / f'{WORKFLOW_PLUGIN_ID}.yaml'}, which takes precedence",
    )


def _legacy_config_tree_findings(inputs: ConfigInputs) -> Iterator[Finding]:
    """A warning when a managed instance still uses its legacy ``data/config-tree``."""
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.paths import QUBEX_CONFIG_PATH_ENV, select_config_tree

    if inputs.mode != MODE_MANAGED or inputs.home is None:
        return
    if select_config_tree(inputs.environ) is not None:
        return
    layout = InstanceLayout(inputs.home)
    if not layout.uses_legacy_config_tree():
        return
    yield Finding(
        "warning",
        "deprecated-config-dir",
        f"{layout.legacy_config_tree_dir} is a legacy configuration tree that is still used "
        f"because it holds files; move them to {layout.qubex_config_dir}, the default, or set "
        f"{QUBEX_CONFIG_PATH_ENV} to keep the directory",
    )


def _agent_runtime_findings(effective: Mapping[str, str], *, container: bool) -> Iterator[Finding]:
    """An Agent Runtime the API could not use; never the URL or the token itself."""
    from qdash.common.capabilities import (
        AGENT_RUNTIME_TOKEN_ENV,
        AGENT_RUNTIME_TOKEN_FILE_ENV,
        AGENT_RUNTIME_URL_ENV,
        CREDENTIAL_FILE_MISSING,
        MANAGED_AGENT_RUNTIME_ENV,
        agent_runtime_url_problem,
        agent_token_file_problem,
    )

    url = effective.get(AGENT_RUNTIME_URL_ENV, "").strip()
    token = effective.get(AGENT_RUNTIME_TOKEN_ENV, "").strip()
    token_file = effective.get(AGENT_RUNTIME_TOKEN_FILE_ENV, "").strip()
    if url and (problem := agent_runtime_url_problem(url)) is not None:
        yield Finding("error", "agent-runtime-url", f"{AGENT_RUNTIME_URL_ENV} {problem}")
    problem = agent_token_file_problem(token_file) if token_file and not token else None
    # In a container, the Agent Runtime creates a missing file on its first start; for a managed
    # one, qdash server start does.
    created = container or effective.get(MANAGED_AGENT_RUNTIME_ENV) == "true"
    if problem is not None and not (created and problem[0] == CREDENTIAL_FILE_MISSING):
        yield Finding(
            "error",
            "agent-runtime-token-file",
            f"{AGENT_RUNTIME_TOKEN_FILE_ENV} {token_file} {problem[1]}; write the Agent "
            "Runtime's credential to it, or unset the variable",
        )
    if url and not (token or token_file):
        yield Finding(
            "warning",
            "agent-runtime-credential",
            f"{AGENT_RUNTIME_URL_ENV} is set without {AGENT_RUNTIME_TOKEN_ENV} or "
            f"{AGENT_RUNTIME_TOKEN_FILE_ENV}, so the AI features stay off; set one to the "
            "Agent Runtime's credential",
        )
    elif not url and (token or token_file):
        name = AGENT_RUNTIME_TOKEN_ENV if token else AGENT_RUNTIME_TOKEN_FILE_ENV
        yield Finding(
            "warning",
            "agent-runtime-credential",
            f"{name} is set without {AGENT_RUNTIME_URL_ENV}, so no Agent Runtime is used; set "
            f"{AGENT_RUNTIME_URL_ENV} to its address",
        )


def _number_problem(kind: str, raw: str) -> str | None:
    """What is wrong with ``raw`` as a value of ``kind``, or None; never the value itself."""
    if kind == "port" and not (is_decimal(raw) and 0 < int(raw) < 65536):
        return "must be a port between 1 and 65535"
    if kind == "positive-int" and not (is_decimal(raw) and int(raw) >= 1):
        return "must be an integer of at least 1"
    if kind == "int" and not is_decimal(raw.removeprefix("-")):
        return "must be an integer"
    return None


def _number_findings(
    inputs: ConfigInputs, effective: Mapping[str, str], view: ConfigView
) -> Iterator[Finding]:
    """Invalid numbers, given or set for the services; the value is never repeated.

    The values the user gave are checked as well as the services' environment: a managed
    instance replaces some of them, such as ``API_PORT`` with its default, but
    ``qdash worker start`` and ``--external`` would still read them. A value may hold a
    credential (a URL pasted into the wrong variable), so a finding names only the variable
    and the constraint.
    """
    from qdash.common.env_registry import ENV_REGISTRY

    reported: set[str] = set()
    for spec in ENV_REGISTRY:
        if spec.client_only:
            continue
        values = {inputs.environ.get(spec.name, "").strip(), effective.get(spec.name, "").strip()}
        problems = sorted(
            {
                problem
                for raw in values
                if raw and (problem := _number_problem(spec.kind, raw)) is not None
            }
        )
        if problems:
            reported.add(spec.name)
            yield Finding("error", "invalid-number", f"{spec.name} {problems[0]}")
    # Settings errors carry only the field and pydantic's reason, never the input value.
    for name, reason in view.settings_errors:
        if name not in reported:
            yield Finding("error", "invalid-setting", f"{name}: {reason}")


def _override_yaml_problems(effective: Mapping[str, str]) -> list[tuple[Path, str]]:
    """Each override YAML file that does not parse, with why; never any of its text."""
    import yaml

    from qdash.common.config.loader import YAML_READ_ERRORS, describe_yaml_error
    from qdash.common.config.paths import resolve_config_dir, resolve_config_override_dir

    override_dir = resolve_config_override_dir(resolve_config_dir(effective), effective)
    if override_dir is None or not override_dir.is_dir():
        return []
    problems: list[tuple[Path, str]] = []
    for path in sorted(override_dir.rglob("*")):
        if path.suffix not in {".yaml", ".yml"} or not path.is_file():
            continue
        try:
            yaml.safe_load(path.read_text(encoding="utf-8"))
        except YAML_READ_ERRORS as exc:
            problems.append((path, describe_yaml_error(exc)))
    return problems


def _yaml_findings(problems: list[tuple[Path, str]]) -> Iterator[Finding]:
    for path, problem in problems:
        yield Finding("error", "override-yaml", f"{path} cannot be read as YAML: {problem}")


def _plugin_findings(effective: Mapping[str, str], unparsable: set[Path]) -> Iterator[Finding]:
    """Why the services could not load the plugin configuration; never a setting's value.

    A file in ``unparsable`` is already reported as ``override-yaml`` and is not repeated.
    Unlike the services, which ignore them, unknown settings of ``app/plugins.yaml``, of a
    plugin entry, and of a backend are errors here, as a misspelled ``enabled`` would
    otherwise be ignored without a word. A plugin's own ``config`` is checked by its
    ``config_schema`` instead.
    """
    from pydantic import ValidationError

    from qdash.common.config.loader import (
        PluginsConfigError,
        PluginsConfigYamlError,
        list_plugin_override_files,
        load_plugins_layers,
        read_plugin_override_file,
    )
    from qdash.common.config.paths import resolve_config_dir, resolve_config_override_dir
    from qdash.common.config.plugins import (
        PluginsConfig,
        describe_validation_error,
        unknown_plugin_settings,
    )

    config_dir = resolve_config_dir(effective)
    override_dir = resolve_config_override_dir(config_dir, effective)
    yield from _ignored_plugin_files(override_dir)
    unreadable = False
    for file in list_plugin_override_files(override_dir):
        if file.path in unparsable:
            unreadable = True
            continue
        try:
            read_plugin_override_file(file, effective)
        except PluginsConfigError as exc:
            unreadable = True
            yield Finding("error", "plugin-config", str(exc))
    if unreadable:
        return
    try:
        data = load_plugins_layers(config_dir, override_dir, effective)
        config = PluginsConfig.model_validate(data)
    except PluginsConfigYamlError as exc:
        if exc.path not in unparsable:
            yield Finding("error", "plugin-config", str(exc))
        return
    except PluginsConfigError as exc:
        yield Finding("error", "plugin-config", str(exc))
        return
    except ValidationError as exc:
        message = f"Invalid plugin configuration: {describe_validation_error(exc)}"
        yield Finding("error", "plugin-config", message)
        return
    for setting in unknown_plugin_settings(data):
        message = (
            f"The plugin configuration sets the unknown setting {setting!r}, which QDash "
            "ignores; check its spelling"
        )
        yield Finding("error", "plugin-config", message)
    yield from _plugin_schema_findings(config, effective)


def _ignored_plugin_files(override_dir: Path | None) -> Iterator[Finding]:
    """A warning for each ``plugins/*.yml`` file, which is never read."""
    from qdash.common.config.loader import PLUGIN_OVERRIDE_DIR

    if override_dir is None:
        return
    try:
        paths = sorted((override_dir / PLUGIN_OVERRIDE_DIR).glob("*.yml"))
    except OSError:
        # An unlistable directory is reported with the plugin files.
        return
    for path in paths:
        if not path.name.startswith("."):
            message = f"{path} is never read; name a plugin file <plugin id>.yaml"
            yield Finding("warning", "plugin-config", message)


@contextlib.contextmanager
def _process_environ(environ: Mapping[str, str]) -> Generator[None]:
    """Make ``os.environ`` hold exactly ``environ`` until the block ends, then restore it.

    A plugin's ``config_schema`` may fall back to environment variables, and it reads them
    from ``os.environ``; this lets it see the checked environment, ``--env-file`` included.
    Keep the block free of ``yield`` so no other code runs while the environment is replaced.
    """
    saved = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(environ)
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _plugin_schema_findings(
    config: PluginsConfig, effective: Mapping[str, str]
) -> Iterator[Finding]:
    """Each enabled, installed plugin whose ``config_schema`` rejects its ``config``.

    ``config`` is the plugin configuration of the checked environment, so the enabled plugins
    are those it enables: a disabled plugin's entry point is never loaded. Loading a plugin
    spec and its schema imports the plugin's modules, which only ``validate`` does. Each schema
    runs with ``os.environ`` set to ``effective`` (see :func:`_process_environ`), so one that
    falls back to environment variables, as the Slack plugin's does, reads the checked
    environment, ``--env-file`` included. The messages name the plugin and the rejected
    settings, never a value.
    """
    from qdash.common.plugins.errors import PluginConfigError, describe_error
    from qdash.common.plugins.registry import get_plugin, installed_plugin_ids
    from qdash.common.plugins.targets import validate_plugin_config

    for plugin_id in installed_plugin_ids():
        entry = config.plugins.get(plugin_id)
        if entry is not None and not entry.enabled:
            continue
        try:
            spec = get_plugin(plugin_id, include_disabled=True)
        except Exception as exc:
            message = (
                f"plugin {plugin_id!r} cannot be loaded, so its config was not checked: "
                f"{describe_error(exc)}"
            )
            yield Finding("warning", "plugin-config", message)
            continue
        if spec is None or spec.config_schema is None:
            continue
        raw = dict(entry.config) if entry is not None else {}
        finding: Finding | None = None
        with _process_environ(effective):
            try:
                validate_plugin_config(spec, raw)
            except PluginConfigError as exc:
                finding = Finding("error", "plugin-config", str(exc))
            except Exception as exc:
                message = (
                    f"plugin {plugin_id!r} config schema {spec.config_schema!r} cannot be "
                    f"imported, so its config was not checked: {describe_error(exc)}"
                )
                finding = Finding("warning", "plugin-config", message)
        if finding is not None:
            yield finding


def _under_container_root(value: str) -> bool:
    path = Path(value)
    return path == CONTAINER_ROOT or path.is_relative_to(CONTAINER_ROOT)


def _compose_findings(inputs: ConfigInputs, effective: Mapping[str, str]) -> Iterator[Finding]:
    env = inputs.environ
    replaced = (
        "; a managed instance replaces it, but `qdash worker start` and "
        "`qdash server start --external` would use it"
        if inputs.mode == MODE_MANAGED
        else ""
    )
    if env.get("MONGO_HOST", "").strip() == "mongo":
        yield Finding(
            "warning",
            "compose-value",
            "MONGO_HOST=mongo names the Docker Compose service, which does not resolve "
            f"outside Compose{replaced}",
        )
    prefect_url = env.get("PREFECT_API_URL", "").strip()
    if prefect_url and _hostname(prefect_url) == COMPOSE_PREFECT_HOST:
        yield Finding(
            "warning",
            "compose-value",
            f"PREFECT_API_URL points at {COMPOSE_PREFECT_HOST}, the Docker Compose service, "
            f"which does not resolve outside Compose{replaced}",
        )
    reported: set[str] = set()
    for name in COMPOSE_PATH_ENVS:
        value = effective.get(name, "").strip()
        # A managed instance mirrors QUBEX_CONFIG_PATH into the legacy CONFIG_PATH: one finding.
        if DEPRECATED_ENVS.get(name) in COMPOSE_PATH_ENVS and value in reported:
            continue
        if value and _under_container_root(value) and not Path(value).exists():
            reported.add(value)
            yield _missing_container_path(name, value)
    for raw in effective.get("CALIB_TASKS_EXTRA_PATHS", "").split(os.pathsep):
        entry = raw.strip()
        if entry and _under_container_root(entry) and not Path(entry).exists():
            yield _missing_container_path("CALIB_TASKS_EXTRA_PATHS", entry)
    if inputs.mode == MODE_MANAGED:
        yield from _public_port_findings(env, effective)


def _missing_container_path(name: str, value: str) -> Finding:
    return Finding(
        "warning",
        "compose-value",
        f"{name} names {value}, a Docker Compose container path that does not exist here",
    )


def _hostname(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _public_port_findings(
    env: Mapping[str, str], effective: Mapping[str, str]
) -> Iterator[Finding]:
    """Links built from a Compose ``UI_PORT`` or ``CLIENT_URL`` miss a managed instance's UI.

    A ``QDASH_PORT`` replaces ``UI_PORT`` in the instance, so ``UI_PORT`` is not checked then.
    """
    api_port = effective.get("API_PORT", "").strip()
    client_url = env.get("CLIENT_URL", "").strip()
    if client_url:
        try:
            parts = urlsplit(client_url)
            port = str(parts.port) if parts.port is not None else None
        except ValueError:
            return
        if parts.hostname in _LOOPBACK_HOSTS and port is not None and port != api_port:
            yield Finding(
                "warning",
                "public-url",
                f"CLIENT_URL points at local port {port}, but this instance serves the web UI "
                f"on {api_port}; QDash links would miss it (a Docker Compose .env sets the "
                "Compose UI port)",
            )
        return
    if env.get("QDASH_PORT", "").strip():
        return
    ui_port = env.get("UI_PORT", "").strip()
    # A value that is not a port is an error of its own and is never repeated here.
    if is_decimal(ui_port) and ui_port != api_port:
        yield Finding(
            "warning",
            "public-url",
            f"UI_PORT={ui_port} makes QDash links point at port {ui_port}, but this instance "
            f"serves the web UI on {api_port}; set QDASH_PORT instead, or unset UI_PORT "
            "unless a proxy serves it there",
        )


def _caddy_findings(inputs: ConfigInputs) -> Iterator[Finding]:
    """A ``QDASH_CADDY_PATH`` that ``qdash server start`` would refuse; nothing is downloaded."""
    from qdash.runtime.caddy import CADDY_PATH_ENV, InvalidCaddyPathError, check_executable

    value = inputs.environ.get(CADDY_PATH_ENV, "").strip()
    if inputs.mode != MODE_MANAGED or not inputs.proxy or not value:
        return
    try:
        check_executable(value, CADDY_PATH_ENV)
    except InvalidCaddyPathError as exc:
        yield Finding(
            "error",
            "caddy-path",
            f"{CADDY_PATH_ENV} {exc.reason}; name an executable caddy, unset it to use the "
            "pinned download, or start with --no-proxy",
        )


def _mcp_findings(inputs: ConfigInputs) -> Iterator[Finding]:
    """The ``/mcp`` settings ``qdash server start`` would refuse; nothing is downloaded."""
    from qdash.common.capabilities import MCP_URL_ENV
    from qdash.runtime.local_agent_runtime import starts_managed_agent_runtime
    from qdash.runtime.local_mcp import (
        InvalidMcpUrlError,
        external_mcp_env,
        external_mcp_upstream,
        runs_managed_mcp,
    )
    from qdash.runtime.mcp import (
        MCP_PATH_ENV,
        MCP_VERSION_ENV,
        InvalidMcpPathError,
        McpError,
        check_executable,
        release_version,
    )

    if inputs.mode != MODE_MANAGED or not inputs.proxy:
        return
    # _agent_runtime_findings reports an unusable PI_AGENT_RUNTIME_URL.
    if external_mcp_env(inputs.environ) == MCP_URL_ENV:
        try:
            external_mcp_upstream(inputs.environ)
        except InvalidMcpUrlError as exc:
            yield Finding("error", "mcp-url", str(exc))
    managed_agent = starts_managed_agent_runtime(inputs.environ, agent_enabled=inputs.agent)
    if not runs_managed_mcp(
        inputs.environ, proxy=inputs.proxy, mcp=inputs.mcp, managed_agent=managed_agent
    ):
        return
    path = inputs.environ.get(MCP_PATH_ENV, "").strip()
    if path:
        try:
            check_executable(path, MCP_PATH_ENV)
        except InvalidMcpPathError as exc:
            yield Finding(
                "error",
                "mcp-path",
                f"{MCP_PATH_ENV} {exc.reason}; name an executable qdash-mcp, unset it to use the "
                "binary of this QDash release, or start with --no-mcp",
            )
    elif inputs.environ.get(MCP_VERSION_ENV, "").strip():
        try:
            release_version(inputs.environ)
        except McpError as exc:
            yield Finding("error", "mcp-version", str(exc))


def _managed_agent_findings(inputs: ConfigInputs) -> Iterator[Finding]:
    """The settings of the managed Agent Runtime ``qdash server start`` would refuse."""
    from qdash.runtime.agent_runtime import (
        AGENT_RUNTIME_PATH_ENV,
        AGENT_RUNTIME_VERSION_ENV,
        AgentRuntimeError,
        InvalidAgentRuntimePathError,
        check_executable,
        release_version,
    )
    from qdash.runtime.local_agent_runtime import runs_managed_agent_runtime

    if inputs.mode != MODE_MANAGED or not runs_managed_agent_runtime(
        inputs.environ, agent_enabled=inputs.agent
    ):
        return
    path = inputs.environ.get(AGENT_RUNTIME_PATH_ENV, "").strip()
    if path:
        try:
            check_executable(path, AGENT_RUNTIME_PATH_ENV)
        except InvalidAgentRuntimePathError as exc:
            yield Finding(
                "error",
                "agent-runtime-path",
                f"{AGENT_RUNTIME_PATH_ENV} {exc.reason}; name an executable qdash-agent-runtime, "
                "unset it to use the binary of this QDash release, or start with --no-agent",
            )
    elif inputs.environ.get(AGENT_RUNTIME_VERSION_ENV, "").strip():
        try:
            release_version(inputs.environ)
        except AgentRuntimeError as exc:
            yield Finding("error", "agent-runtime-version", str(exc))


def validate_config(
    inputs: ConfigInputs,
    effective: Mapping[str, str],
    view: ConfigView,
    *,
    container: bool,
) -> list[Finding]:
    """Every problem of the configuration; errors first, then warnings, then notes."""
    yaml_problems = _override_yaml_problems(effective)
    findings = [
        *_sdk_findings(inputs, effective),
        *_number_findings(inputs, effective, view),
        *_caddy_findings(inputs),
        *_mcp_findings(inputs),
        *_managed_agent_findings(inputs),
        *_agent_runtime_findings(effective, container=container),
        *_yaml_findings(yaml_problems),
        *_plugin_findings(effective, {path for path, _problem in yaml_problems}),
        *_deprecated_findings(inputs),
        *_legacy_workflow_findings(effective),
        *_legacy_config_tree_findings(inputs),
    ]
    if container:
        findings.append(
            Finding(
                "note",
                "container",
                "running in a container: Docker Compose values such as MONGO_HOST=mongo and "
                "/app paths are expected here and were not checked",
            )
        )
    else:
        findings.extend(_compose_findings(inputs, effective))
    order = {"error": 0, "warning": 1, "note": 2}
    return sorted(findings, key=lambda finding: order[finding.level])


def _display(value: Any, separator: str = os.pathsep) -> str:
    if value is None:
        return "(unset)"
    if isinstance(value, list):
        return separator.join(str(entry) for entry in value) if value else "(none)"
    return str(value)


def _source(sources: Mapping[str, str], key: str) -> str:
    """The source of ``key``, or of the nearest group above it, such as ``plugins.entries``."""
    while key:
        if key in sources:
            return sources[key]
        key = key.rpartition(".")[0]
    return "default"


def _rows(data: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _rows(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def render_view(view: ConfigView, *, show_sources: bool) -> list[str]:
    """The text of ``view``: one section per group, sources in brackets when asked for."""
    data = view.data
    lines = [f"QDash server configuration ({data['mode']})", f"  home: {_display(data['home'])}"]
    if show_sources:
        lines[-1] += f"  [{view.sources['home']}]"
    for section, values in data.items():
        if not isinstance(values, dict):
            continue
        lines.append(f"{section}:")
        rows = list(_rows(values))
        width = max(len(key) for key, _ in rows)
        for key, value in rows:
            separator = ", " if key.endswith("config_keys") else os.pathsep
            line = f"  {key:<{width}}  {_display(value, separator)}"
            if show_sources:
                line += f"  [{_source(view.sources, f'{section}.{key}')}]"
            lines.append(line)
    return lines


def view_json(view: ConfigView, *, show_sources: bool) -> dict[str, Any]:
    """The JSON document of ``view``; ``sources`` only when asked for."""
    document = dict(view.data)
    if show_sources:
        document["sources"] = dict(sorted(view.sources.items()))
    return document


def _write(text: str) -> None:
    sys.stdout.write(text + "\n")


def _resolve(
    options: ConfigOptions, environ: Mapping[str, str] | None, cwd: Path | None
) -> tuple[ConfigInputs, dict[str, str], ConfigView] | None:
    from qdash.runtime.env_file import EnvFileError
    from qdash.runtime.server import ServerOptionsError

    try:
        return resolve_view(options, environ, cwd=cwd)
    except (EnvFileError, ServerOptionsError) as exc:
        sys.stderr.write(f"qdash: error: {exc}\n")
        return None


def run_view(
    options: ConfigOptions,
    *,
    show_sources: bool = False,
    as_json: bool = False,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> int:
    """``qdash server config view``: 0, or 2 for a bad ``--env-file`` or UI option."""
    resolved = _resolve(options, environ, cwd)
    if resolved is None:
        return EXIT_USAGE
    _inputs, _effective, view = resolved
    if as_json:
        _write(json.dumps(view_json(view, show_sources=show_sources), indent=2))
    else:
        for line in render_view(view, show_sources=show_sources):
            _write(line)
    return EXIT_OK


def run_validate(
    options: ConfigOptions,
    *,
    as_json: bool = False,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    container: bool | None = None,
) -> int:
    """``qdash server config validate``: 0 when valid, 1 on an error, 2 for a bad option."""
    resolved = _resolve(options, environ, cwd)
    if resolved is None:
        return EXIT_USAGE
    inputs, effective, view = resolved
    findings = validate_config(
        inputs, effective, view, container=in_container() if container is None else container
    )
    errors = [finding for finding in findings if finding.level == "error"]
    if as_json:
        document = {
            "ok": not errors,
            "mode": inputs.mode,
            **{
                key: [
                    {"code": finding.code, "message": finding.message}
                    for finding in findings
                    if finding.level == level
                ]
                for key, level in (("errors", "error"), ("warnings", "warning"), ("notes", "note"))
            },
        }
        _write(json.dumps(document, indent=2))
    else:
        for finding in findings:
            _write(f"{finding.level}: {finding.message} [{finding.code}]")
        warnings = sum(finding.level == "warning" for finding in findings)
        if errors:
            _write(f"{len(errors)} error(s), {warnings} warning(s)")
        else:
            _write(f"configuration is valid ({inputs.mode}); {warnings} warning(s)")
    return EXIT_INVALID if errors else EXIT_OK
