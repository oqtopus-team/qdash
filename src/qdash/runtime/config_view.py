"""The effective configuration ``qdash server config view`` shows, and where each value is from.

The configuration is resolved on a copy of the environment, never on ``os.environ``:
``--env-file``, or else a managed instance's ``<home>/.env`` when it exists and
``--no-env-file`` is not given, is read with the precedence of ``qdash server start`` (the
shell wins), the
directory options are applied as ``qdash server start`` applies them, and, unless
``--external``, the result is passed through :func:`qdash.runtime.local.env.service_env`, the
function that builds the environment of a managed instance's services. The values are then
read with the resolvers the API and the worker use themselves
(:mod:`qdash.common.config.paths`, :mod:`qdash.dbmodel.mongo_connection`,
:class:`qdash.config.Settings`), so the view cannot drift from what the services do.

Every value is shown through :func:`qdash.common.env_registry.redact_value`: no password,
token, or URL credential is ever printed. The plugin configuration (``app/plugins.yaml`` and
the override layer's ``plugins/<plugin id>.yaml``) is shown by plugin: whether it is enabled
and the names of its ``config`` settings, never their values. ``capabilities`` tells which
optional features the API would report as available (:mod:`qdash.common.capabilities`).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.common.capabilities import UI_DIR_ENV
from qdash.runtime.env_file import normalize_api_port
from qdash.runtime.paths import (
    CONFIG_TREE_ENVS,
    HOME_ENV,
    PathOverrides,
    apply_path_overrides,
    qdash_home,
    select_config_tree,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.config import Settings
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.local.mongo import MongoCredentials

MODE_MANAGED = "managed"
MODE_EXTERNAL = "external"

SOURCE_CLI = "cli"
SOURCE_ENV = "env"
SOURCE_ENV_FILE = "env-file"
SOURCE_INSTANCE = "instance-default"
SOURCE_DEFAULT = "default"
SOURCE_CONFIG_FILE = "config-file"

CONTAINER_LOG_DIR = "/app/logs"
"""Where the API and the worker write their logs without ``QDASH_LOG_DIR``."""
AGENT_RUNTIME_PLACEHOLDER_PORT = 8002
"""Stands for the free port of the managed Agent Runtime, which only a start picks."""


@dataclass(frozen=True)
class ConfigOptions:
    """The options of ``qdash server config view`` and ``validate``."""

    home: str | None = None
    env_file: str | None = None
    no_env_file: bool = False
    """Read no settings file, not even a managed instance's ``<home>/.env``."""
    config_dir: str | None = None
    config_override_dir: str | None = None
    log_dir: str | None = None
    calib_data_dir: str | None = None
    external: bool = False
    """Resolve as ``qdash server start --external`` or a container: no managed instance."""
    proxy: bool = True
    """Resolve as an instance behind the managed Caddy; False as with ``--no-proxy``."""
    mcp: bool = True
    """Resolve as an instance that may serve ``/mcp`` itself; False as with ``--no-mcp``."""
    agent: bool = True
    """Resolve as an instance that may run its Agent Runtime; False as with ``--no-agent``."""
    ui: bool | None = None
    """With ``external``, ``--ui`` or ``--no-ui`` as in ``qdash server start``; else a UI if found."""
    ui_dir: str | None = None
    """With ``external``, ``--ui-dir`` as in ``qdash server start``."""

    def path_overrides(self) -> PathOverrides:
        return PathOverrides(
            config_dir=self.config_dir,
            log_dir=self.log_dir,
            calib_data_dir=self.calib_data_dir,
            config_override_dir=self.config_override_dir,
        )


@dataclass(frozen=True)
class ConfigInputs:
    """The environment a command would start from, and the origin of each variable."""

    mode: str
    home: Path | None
    home_source: str
    environ: Mapping[str, str]
    """The shell, then ``--env-file``, then the directory options, as absolute paths."""
    shell_names: frozenset[str]
    env_file_names: frozenset[str]
    cli_names: frozenset[str]
    proxy: bool = True
    mcp: bool = True
    agent: bool = True
    env_file: Path | None = None
    """The settings file that was read: ``--env-file``, or ``<home>/.env``; None if none."""
    served_ui: Path | None = None
    """With ``--external``, the built UI ``qdash server start`` would serve; None without one."""


@dataclass(frozen=True)
class ConfigView:
    """The redacted configuration, and the source of each item by its dotted key."""

    data: dict[str, Any]
    sources: dict[str, str]
    settings_errors: tuple[tuple[str, str], ...] = ()
    """The variables :class:`qdash.config.Settings` rejects, each with the reason."""


def load_inputs(
    options: ConfigOptions, environ: Mapping[str, str] | None = None, *, cwd: Path | None = None
) -> ConfigInputs:
    """Read the settings file and apply the directory options to a copy of ``environ``.

    The settings file is ``--env-file``, or else, for a managed instance without
    ``--no-env-file``, ``<home>/.env`` when it exists, as ``qdash server start`` reads them.
    The home is then the one resolved before the file was read, so a ``QDASH_HOME`` in the file
    never names another home than the one whose file was read.

    Raises :class:`qdash.runtime.env_file.EnvFileError` when the file cannot be read, and
    :class:`qdash.runtime.server.ServerOptionsError` for an empty ``--env-file`` or ``--home``,
    a home that cannot be expanded, or when no UI matches the UI options.
    """
    from qdash.runtime.env_file import load_env_file, load_instance_env_file
    from qdash.runtime.server import ServerOptionsError

    for flag, value in (("--env-file", options.env_file), ("--home", options.home)):
        if value is not None and not value.strip():
            msg = f"{flag} must not be empty"
            raise ServerOptionsError(msg)
    shell = dict(os.environ if environ is None else environ)
    env = dict(shell)
    added: list[str] = []
    env_file: Path | None = None
    pinned_home: tuple[Path, str] | None = None
    if options.env_file is not None:
        added = load_env_file(options.env_file, env)
        env_file = Path(options.env_file).expanduser()
    elif not (options.no_env_file or options.external):
        pinned_home = _managed_home(options, shell, cwd)
        loaded = load_instance_env_file(pinned_home[0], env)
        if loaded is not None:
            env_file, added = loaded
    normalize_api_port(env)
    overrides = options.path_overrides()
    apply_path_overrides(overrides, env, cwd=cwd)
    cli_names = frozenset(name for name, value in overrides.by_env().items() if value is not None)
    env_file_names = frozenset(added)
    served_ui = _served_ui(options, cwd) if options.external else None
    if options.ui_dir is not None:
        cli_names |= {UI_DIR_ENV}

    def env_source(name: str) -> str:
        if not env.get(name, "").strip():
            return SOURCE_DEFAULT
        return SOURCE_ENV_FILE if name in env_file_names else SOURCE_ENV

    home: Path | None
    try:
        if pinned_home is not None:
            home, home_source = pinned_home
        elif options.home is not None:
            home = _given_home(options.home, cwd)
            home_source = SOURCE_CLI
        elif options.external:
            configured = env.get(HOME_ENV, "").strip()
            home = Path(configured).expanduser().resolve() if configured else None
            home_source = env_source(HOME_ENV)
        else:
            home = qdash_home(env)
            home_source = env_source(HOME_ENV)
    except RuntimeError as exc:  # an unknown ~user, or no home directory to expand ~ against
        raise _home_error(options, exc) from exc
    return ConfigInputs(
        mode=MODE_EXTERNAL if options.external else MODE_MANAGED,
        home=home,
        home_source=home_source,
        environ=env,
        shell_names=frozenset(shell),
        env_file_names=env_file_names,
        cli_names=cli_names,
        proxy=options.proxy,
        mcp=options.mcp,
        agent=options.agent,
        served_ui=served_ui,
        env_file=env_file,
    )


def _given_home(value: str, cwd: Path | None) -> Path:
    base = Path.cwd() if cwd is None else cwd
    given = Path(value).expanduser()
    return (given if given.is_absolute() else base / given).resolve()


def _home_error(options: ConfigOptions, exc: RuntimeError) -> Exception:
    from qdash.runtime.server import ServerOptionsError

    source = "--home" if options.home is not None else "QDASH_HOME or XDG_DATA_HOME"
    return ServerOptionsError(f"the instance home cannot be resolved: {source} {exc}")


def _managed_home(
    options: ConfigOptions, shell: Mapping[str, str], cwd: Path | None
) -> tuple[Path, str]:
    """The managed instance's home before any settings file is read, with its source.

    Raises :class:`qdash.runtime.server.ServerOptionsError` when it cannot be resolved, such
    as for an unknown ``~user``.
    """
    try:
        if options.home is not None:
            return _given_home(options.home, cwd), SOURCE_CLI
        home = qdash_home(dict(shell))
    except RuntimeError as exc:
        raise _home_error(options, exc) from exc
    return home, SOURCE_ENV if shell.get(HOME_ENV, "").strip() else SOURCE_DEFAULT


def _served_ui(options: ConfigOptions, cwd: Path | None) -> Path | None:
    """The UI ``qdash server start --external`` would serve, by its own rules."""
    from qdash.runtime.server import ServerOptions, resolve_ui_dir

    ui_dir = Path(options.ui_dir).expanduser() if options.ui_dir is not None else None
    if ui_dir is not None and cwd is not None:
        ui_dir = cwd / ui_dir
    return resolve_ui_dir(ServerOptions(ui=options.ui, ui_dir=ui_dir))


def stored_credentials(layout: InstanceLayout) -> MongoCredentials | None:
    """The managed MongoDB login of ``layout``, when a start has generated it; never creates it."""
    from qdash.runtime.local.mongo import MongoCredentials

    try:
        raw = json.loads(layout.credentials_file.read_text(encoding="utf-8"))
        return MongoCredentials(username=str(raw["username"]), password=str(raw["password"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def effective_environment(inputs: ConfigInputs) -> dict[str, str]:
    """The environment the services see: :func:`service_env` of a managed instance's defaults.

    ``--external`` adds only the UI the server would serve, as ``start_server`` does for its
    processes, since nothing manages the services.
    """
    if inputs.mode == MODE_EXTERNAL or inputs.home is None:
        served = {UI_DIR_ENV: str(inputs.served_ui)} if inputs.served_ui is not None else {}
        return {**inputs.environ, **served}
    from qdash.runtime.binaries.mcp import unreleased_problem
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.local.agent_runtime import agent_serves_mcp, starts_managed_agent_runtime
    from qdash.runtime.local.env import public_port_from_env, service_env
    from qdash.runtime.local.mcp import runs_managed_mcp
    from qdash.runtime.local.ports import (
        DEFAULT_API_PORT,
        DEFAULT_MONGO_PORT,
        DEFAULT_PREFECT_PORT,
        Ports,
    )
    from qdash.runtime.server import ServerOptionsError

    try:
        api_port = public_port_from_env(inputs.environ) or DEFAULT_API_PORT
    except ServerOptionsError:
        api_port = DEFAULT_API_PORT  # validate reports the invalid QDASH_PORT or API_PORT
    layout = InstanceLayout(inputs.home)
    managed_agent = starts_managed_agent_runtime(inputs.environ, agent_enabled=inputs.agent)
    if managed_agent:
        managed_mcp = agent_serves_mcp(inputs.environ, proxy=inputs.proxy, mcp=inputs.mcp)
    else:
        managed_mcp = (
            runs_managed_mcp(inputs.environ, proxy=inputs.proxy, mcp=inputs.mcp)
            and unreleased_problem(environ=inputs.environ) is None
        )
    ports = Ports(
        api=api_port,
        prefect=DEFAULT_PREFECT_PORT,
        mongo=DEFAULT_MONGO_PORT,
        agent_internal=AGENT_RUNTIME_PLACEHOLDER_PORT if managed_agent else None,
    )
    return service_env(
        layout,
        ports,
        stored_credentials(layout),
        inputs.environ,
        proxy=inputs.proxy,
        managed_mcp=managed_mcp,
    )


def settings_from(environ: Mapping[str, str]) -> Settings:
    """:class:`qdash.config.Settings` read from ``environ`` instead of ``os.environ``.

    Every field is passed explicitly, so no variable of this process leaks in. A complex
    field is decoded from JSON, as ``pydantic-settings`` does. Raises
    :class:`pydantic.ValidationError` for an invalid value.
    """
    from qdash.config import Settings

    lowered = {name.lower(): value for name, value in environ.items()}
    values: dict[str, Any] = {}
    for field_name, field in Settings.model_fields.items():
        if field_name not in lowered:
            continue
        raw = lowered[field_name]
        if isinstance(field.default, (str, int)):
            values[field_name] = raw
        else:
            try:
                values[field_name] = json.loads(raw)
            except ValueError:
                values[field_name] = raw
    for field_name, field in Settings.model_fields.items():
        values.setdefault(field_name, field.default)
    return Settings(**values)


def source_of(names: tuple[str, ...], inputs: ConfigInputs, effective: Mapping[str, str]) -> str:
    """Where the first of ``names`` that is set gets its value; ``default`` when none is."""
    for name in names:
        value = effective.get(name, "")
        if not value.strip():
            continue
        if name in inputs.cli_names:
            return SOURCE_CLI
        if value != inputs.environ.get(name):
            # --external has no instance: the only addition is the built UI found by default.
            return SOURCE_DEFAULT if inputs.mode == MODE_EXTERNAL else SOURCE_INSTANCE
        return SOURCE_ENV_FILE if name in inputs.env_file_names else SOURCE_ENV
    return SOURCE_DEFAULT


def _int_or_raw(name: str, raw: str | None, parse: Callable[[str], int | None]) -> int | str | None:
    """``parse(raw)``, or the redacted text of an invalid value, which validate reports."""
    from qdash.common.env_registry import redact_value

    if raw is None:
        return None
    try:
        return parse(raw)
    except ValueError:
        return f"invalid: {redact_value(name, raw)}"


def _leaf_keys(data: Mapping[str, Any], prefix: str) -> list[str]:
    """The dotted keys of the non-mapping values of ``data``, and of its empty mappings."""
    keys: list[str] = []
    for key, value in data.items():
        if isinstance(value, dict) and value:
            keys.extend(_leaf_keys(value, f"{prefix}{key}."))
        else:
            keys.append(f"{prefix}{key}")
    return keys


def plugins_data_dir(effective: Mapping[str, str]) -> Path | None:
    """``$QDASH_HOME/data/plugins``, the parent of the plugins' data directories, or None.

    Without ``QDASH_HOME`` each plugin falls back to its own container or repository path
    (see ``qdash.plugin_sdk.resolve_plugin_data_dir``), so there is no common directory.
    """
    home = effective.get(HOME_ENV, "")
    # Blank means unset; any other value is a path as given, spaces included, as in the SDK.
    if not home.strip():
        return None
    return Path(home).expanduser().resolve() / "data" / "plugins"


def plugins_section(
    config_dir: Path, override_dir: Path | None, environ: Mapping[str, str]
) -> dict[str, Any]:
    """The plugin configuration the services would load, by plugin, without any setting value.

    ``entries`` maps each plugin ``plugins.yaml`` or a plugin file configures to whether it is
    enabled, the names of its ``config`` settings, and its ``plugins/<plugin id>.yaml``.
    ``error`` says, without quoting a value, why the configuration cannot be loaded.
    """
    from pydantic import ValidationError

    from qdash.common.config.loader import (
        PluginsConfigError,
        list_plugin_override_files,
        load_plugins_layers,
    )
    from qdash.common.config.plugins import PluginsConfig, describe_validation_error

    files = list_plugin_override_files(override_dir)
    by_id = {file.plugin_id: file for file in files if file.plugin_id is not None}
    section: dict[str, Any] = {
        "default_backend": None,
        "override_files": [str(file.path) for file in files],
        "entries": {},
        "error": None,
    }
    try:
        config = PluginsConfig.model_validate(
            load_plugins_layers(config_dir, override_dir, environ)
        )
    except PluginsConfigError as exc:
        section["error"] = str(exc)
    except ValidationError as exc:
        section["error"] = f"Invalid plugin configuration: {describe_validation_error(exc)}"
    except OSError as exc:
        section["error"] = f"app/plugins.yaml cannot be read ({type(exc).__name__})"
    else:
        section["default_backend"] = config.default_backend or None
        section["entries"] = {
            plugin_id: {
                "enabled": entry.enabled,
                "config_keys": sorted(str(key) for key in entry.config),
                "override_file": str(by_id[plugin_id].path) if plugin_id in by_id else None,
            }
            for plugin_id, entry in sorted(config.plugins.items())
        }
    return section


def capabilities_section(
    inputs: ConfigInputs, effective: Mapping[str, str], sources: dict[str, str]
) -> dict[str, Any]:
    """The features the API would report, and in ``sources`` what decides each of them."""
    from qdash.common.capabilities import (
        AGENT_EXEC_SOCKET_ENV,
        AGENT_RUNTIME_URL_ENV,
        AGENT_SANDBOX_SOCKET_ENV,
        MANAGED_MCP_ENV,
        MANAGED_PROXY_ENV,
        MCP_URL_ENV,
        METRIC_RUNNER_MODE_ENV,
        METRIC_RUNNER_SOCKET_ENV,
        resolve_runtime_capabilities,
    )

    decided_by = {
        "agent_runtime": (AGENT_RUNTIME_URL_ENV,),
        "agent_sandbox": (AGENT_SANDBOX_SOCKET_ENV, AGENT_EXEC_SOCKET_ENV, AGENT_RUNTIME_URL_ENV),
        "mcp": (
            MCP_URL_ENV,
            AGENT_RUNTIME_URL_ENV,
            MANAGED_MCP_ENV,
            MANAGED_PROXY_ENV,
            UI_DIR_ENV,
        ),
        "metric_script_runner": (METRIC_RUNNER_MODE_ENV, METRIC_RUNNER_SOCKET_ENV),
        "prefect_proxy": (MANAGED_PROXY_ENV, UI_DIR_ENV),
    }
    section = resolve_runtime_capabilities(effective).model_dump()
    for name, variables in decided_by.items():
        for key in section[name]:
            sources[f"capabilities.{name}.{key}"] = source_of(variables, inputs, effective)
    return section


def build_view(inputs: ConfigInputs, effective: Mapping[str, str]) -> ConfigView:
    """The configuration of ``effective`` as the services resolve it, redacted."""
    from pydantic import ValidationError

    from qdash.common.config.paths import (
        resolve_calib_data_base,
        resolve_config_dir,
        resolve_config_override_dir,
    )
    from qdash.common.env_registry import ENV_VARS, WORKER_RESOURCE_ENVS, redact_value
    from qdash.dbmodel.mongo_connection import (
        COMPOSE_MONGO_HOST,
        MONGO_CONTAINER_PORT,
        parse_max_pool_size,
        resolve_mongo_db_name,
    )

    sources: dict[str, str] = {"home": inputs.home_source}

    def item(key: str, names: tuple[str, ...], value: Any) -> Any:
        sources[key] = source_of(names, inputs, effective)
        if isinstance(value, str) and names:
            return redact_value(names[0], value)
        return value

    def env(name: str) -> str | None:
        value = effective.get(name, "").strip()
        return value or None

    config_dir = resolve_config_dir(effective)
    override_dir = resolve_config_override_dir(config_dir, effective)
    extra = effective.get("CALIB_TASKS_EXTRA_PATHS", "").split(os.pathsep)
    selected = select_config_tree(effective)
    config_tree = selected[1] if selected is not None else None
    tree_names: tuple[str, ...] = CONFIG_TREE_ENVS
    if selected is not None:
        # A managed instance copies the chosen tree into both names; the source is the variable
        # the user gave it in, so a mirrored legacy CONFIG_PATH still reads as env or env-file.
        user_names = [
            name for name in CONFIG_TREE_ENVS if inputs.environ.get(name, "").strip() == config_tree
        ]
        tree_names = (*user_names, selected[0]) if user_names else (selected[0],)
    paths = {
        "config_dir": item("paths.config_dir", ("QDASH_CONFIG_DIR",), str(config_dir)),
        "config_override_dir": item(
            "paths.config_override_dir",
            ("QDASH_CONFIG_OVERRIDE_DIR",),
            str(override_dir) if override_dir is not None else None,
        ),
        "log_dir": item(
            "paths.log_dir", ("QDASH_LOG_DIR",), env("QDASH_LOG_DIR") or CONTAINER_LOG_DIR
        ),
        "calib_data_dir": item(
            "paths.calib_data_dir", ("CALIB_DATA_PATH",), str(resolve_calib_data_base(effective))
        ),
        "qubex_config_path": item("paths.qubex_config_path", tree_names, config_tree),
        # The legacy name of qubex_config_path, kept for scripts that read the JSON view.
        "config_path": item("paths.config_path", tree_names, config_tree),
        "plugins_data_dir": item(
            "paths.plugins_data_dir",
            (HOME_ENV,),
            str(data_dir) if (data_dir := plugins_data_dir(effective)) is not None else None,
        ),
        "calib_tasks_extra_paths": item(
            "paths.calib_tasks_extra_paths",
            ("CALIB_TASKS_EXTRA_PATHS",),
            [entry.strip() for entry in extra if entry.strip()],
        ),
    }

    settings_errors: tuple[tuple[str, str], ...] = ()
    try:
        settings: Settings | None = settings_from(effective)
    except ValidationError as exc:
        settings = None
        # The reason only: the error text of pydantic would repeat the input value.
        settings_errors = tuple(
            (".".join(str(part) for part in error["loc"]).upper(), error["msg"])
            for error in exc.errors()
        )
    public = {
        "public_url": item(
            "public.public_url",
            ("CLIENT_URL", "QDASH_PORT", "UI_PORT", "QDASH_PUBLIC_HOST"),
            settings.public_url if settings else None,
        ),
        "prefect_public_url": item(
            "public.prefect_public_url",
            (
                "QDASH_PREFECT_PUBLIC_URL",
                "CLIENT_URL",
                "QDASH_PORT",
                "UI_PORT",
                "QDASH_PUBLIC_HOST",
            ),
            settings.prefect_public_url if settings else None,
        ),
    }

    host = effective.get("MONGO_HOST", COMPOSE_MONGO_HOST)
    password = effective.get("MONGO_INITDB_ROOT_PASSWORD")
    mongo = {
        "host": item("mongo.host", ("MONGO_HOST",), host),
        "port": item(
            "mongo.port",
            () if host == COMPOSE_MONGO_HOST else ("MONGO_PORT",),
            MONGO_CONTAINER_PORT
            if host == COMPOSE_MONGO_HOST
            else _int_or_raw("MONGO_PORT", effective.get("MONGO_PORT", "27017"), int),
        ),
        "db_name": item("mongo.db_name", ("MONGO_DB_NAME",), resolve_mongo_db_name(effective)),
        "username": item(
            "mongo.username",
            ("MONGO_INITDB_ROOT_USERNAME",),
            effective.get("MONGO_INITDB_ROOT_USERNAME"),
        ),
        "password": item("mongo.password", ("MONGO_INITDB_ROOT_PASSWORD",), password),
        "max_pool_size": item(
            "mongo.max_pool_size",
            ("QDASH_MONGO_MAX_POOL_SIZE",),
            _int_or_raw(
                "QDASH_MONGO_MAX_POOL_SIZE",
                effective.get("QDASH_MONGO_MAX_POOL_SIZE"),
                parse_max_pool_size,
            ),
        ),
    }
    prefect = {
        "api_url": item(
            "prefect.api_url",
            ("PREFECT_API_URL",),
            settings.prefect_api_url if settings else env("PREFECT_API_URL"),
        ),
    }
    ports = {
        "api_port": item("ports.api_port", ("API_PORT",), settings.api_port if settings else None),
        "public_port": item(
            "ports.public_port",
            ("QDASH_PORT", "UI_PORT"),
            settings.public_port if settings else None,
        ),
        "ui_port": item("ports.ui_port", ("UI_PORT",), settings.ui_port if settings else None),
    }
    backend = {
        "default_backend": item(
            "backend.default_backend", ("DEFAULT_BACKEND",), env("DEFAULT_BACKEND")
        ),
    }
    plugins = plugins_section(config_dir, override_dir, effective)
    for key in _leaf_keys(plugins, "plugins."):
        sources[key] = SOURCE_CONFIG_FILE
    resources = {
        name: item(
            f"worker.resource_defaults.{name}",
            (name,),
            env(name) or ENV_VARS[name].default,
        )
        for name in WORKER_RESOURCE_ENVS
    }
    worker = {
        "work_pool": item(
            "worker.work_pool",
            ("QDASH_WORK_POOL",),
            env("QDASH_WORK_POOL") or ENV_VARS["QDASH_WORK_POOL"].default,
        ),
        "role": item(
            "worker.role",
            ("QDASH_WORKER_ROLE",),
            (env("QDASH_WORKER_ROLE") or ENV_VARS["QDASH_WORKER_ROLE"].default or "").lower(),
        ),
        "resource_defaults": resources,
    }
    data: dict[str, Any] = {
        "mode": inputs.mode,
        "home": str(inputs.home) if inputs.home is not None else None,
        "paths": paths,
        "public": public,
        "mongo": mongo,
        "prefect": prefect,
        "ports": ports,
        "backend": backend,
        "plugins": plugins,
        "worker": worker,
        "capabilities": capabilities_section(inputs, effective, sources),
    }
    return ConfigView(data=data, sources=sources, settings_errors=settings_errors)


def resolve_view(
    options: ConfigOptions, environ: Mapping[str, str] | None = None, *, cwd: Path | None = None
) -> tuple[ConfigInputs, dict[str, str], ConfigView]:
    """:func:`load_inputs`, :func:`effective_environment`, and :func:`build_view` in one call."""
    inputs = load_inputs(options, environ, cwd=cwd)
    effective = effective_environment(inputs)
    return inputs, effective, build_view(inputs, effective)
