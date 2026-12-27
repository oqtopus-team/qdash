"""Check that the native runtime (``qdash server start``) stays in step with Docker Compose.

The native runtime repeats a few things the Compose stack defines elsewhere, so that
``qdash --help`` imports no server or workflow code and no Caddy is needed: the page
redirects and ``runtime-config.js`` of ``config/caddy/``, and constants of the workflow and
plugin modules. These tests fail when one side changes without the other. They also check
that every variable the examples, ``Settings``, and the managed instance use is in
``qdash.common.env_registry``, and that ``qdash server config view`` of a Compose service and
of a managed instance differ only where the topology does.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from typing_extensions import override

from qdash.cli import main as cli
from qdash.cli import server as cli_server
from qdash.cli.config import DEPRECATED_ENVS, view_json
from qdash.common.capabilities import MCP_URL_ENV
from qdash.common.config import paths as common_paths
from qdash.common.env_registry import (
    ENV_VARS,
    client_only_env_names,
    worker_resource_defaults,
)
from qdash.common.plugins import registry as plugin_registry
from qdash.common.work_pools import DEFAULT_WORK_POOL
from qdash.config import Settings
from qdash.runtime import paths as runtime_paths
from qdash.runtime import server, web
from qdash.runtime.binaries import agent_runtime, caddy, mcp
from qdash.runtime.config_view import ConfigOptions, resolve_view
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import agent_runtime as local_agent_runtime
from qdash.runtime.local import caddy as local_caddy
from qdash.runtime.local import env as local_env
from qdash.runtime.local import mcp as local_mcp
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local.mongo import MongoCredentials
from qdash.workflow import start_worker
from qdash.workflow.setup_work_pool import WORK_POOL_ENV

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
CADDYFILE_COMMON = REPO_ROOT / "config" / "caddy" / "Caddyfile.common"
CADDY_ENTRYPOINT = REPO_ROOT / "config" / "caddy" / "entrypoint.sh"
ENV_EXAMPLES = (REPO_ROOT / ".env.example", REPO_ROOT / "deploy" / ".env.example")
COMPOSE = REPO_ROOT / "compose.yaml"
COMPOSE_FILES = (COMPOSE, REPO_ROOT / "deploy" / "compose.yaml")
DOCKERFILE = REPO_ROOT / "Dockerfile"

SYSTEM_ENVS = frozenset({"PATH"})
"""Set by ``service_env`` for the operating system, not QDash: not in the registry."""

_SERVICE_ENV = "the managed instance's own address, login, or directory, from service_env"
WORKER_ENV_EMPTY_BY_DEFAULT = {
    "DEFAULT_BACKEND": "plugins.yaml decides",
    "CALIB_TASKS_EXTRA_PATHS": "no custom tasks",
    "QDASH_DASK_WORKER_MEMORY_LIMIT": "Dask's own limit",
}
"""Variables the Compose worker leaves empty unless the user sets them, and what applies then."""

WORKER_ENV_WITHOUT_NATIVE_DEFAULT = {
    **WORKER_ENV_EMPTY_BY_DEFAULT,
    "MONGO_INITDB_ROOT_USERNAME": _SERVICE_ENV,
    "MONGO_INITDB_ROOT_PASSWORD": _SERVICE_ENV,
    "PREFECT_API_URL": _SERVICE_ENV,
    "QDASH_PORT": _SERVICE_ENV,
    "CALIB_DATA_PATH": _SERVICE_ENV,
    "QDASH_CONFIG_OVERRIDE_DIR": _SERVICE_ENV,
    "QUBEX_CONFIG_PATH": _SERVICE_ENV,
    "CONFIG_PATH": _SERVICE_ENV,
    "QDASH_HOME": _SERVICE_ENV,
    "QDASH_CONFIG_DIR": "the container mount; a host reads the checkout or the bundled tree",
    "PREFECT_LOGGING_SETTINGS_PATH": "the container path; start_worker finds prefect.yaml",
}
"""Variables of the Compose worker that ``local_env.WORKER_DEFAULT_ENV`` leaves out, and why."""

TOPOLOGY_KEYS = frozenset(
    {
        # The mode itself, and the home that only a managed instance has.
        "mode",
        "home",
        # Container mount points against the instance home's directories.
        "paths.config_dir",
        "paths.config_override_dir",
        "paths.log_dir",
        "paths.calib_data_dir",
        "paths.qubex_config_path",
        "paths.config_path",
        "paths.calib_tasks_extra_paths",
        # $QDASH_HOME/data/plugins; Compose sets no QDASH_HOME, so each plugin uses its mount.
        "paths.plugins_data_dir",
        # Read from config_dir: the container's /app/config does not exist on the test host.
        "plugins.default_backend",
        # Both serve browsers on QDASH_PORT, but on another host name (localhost against the
        # managed 127.0.0.1). API_PORT is the internal API port in Compose, and the legacy
        # name of the public port for a managed instance.
        "public.public_url",
        "public.prefect_public_url",
        "ports.api_port",
        # Service names on the Compose network against the managed loopback services, whose
        # login is generated at the first start.
        "mongo.host",
        "mongo.port",
        "mongo.username",
        "mongo.password",
        "prefect.api_url",
        # Compose sets the worker pool on the container; `qdash worker start` sets it when it
        # starts (worker.resource_defaults, which must match, shows the value it applies).
        "mongo.max_pool_size",
        # A managed instance runs its own qdash-mcp; in Compose the optional Agent Runtime
        # serves /mcp, and .env.example configures none.
        "capabilities.mcp.available",
        "capabilities.mcp.reason",
    }
)
"""The ``config view`` keys allowed to differ between Docker Compose and a managed instance."""


def _caddy_redirects() -> dict[str, tuple[str, int]]:
    text = CADDYFILE_COMMON.read_text(encoding="utf-8")
    return {
        path: (target, int(status))
        for path, target, status in re.findall(
            r"^redir (/\S+) (/\S+)\{\?query\} (\d{3})$", text, flags=re.MULTILINE
        )
    }


def test_page_redirects_match_caddy() -> None:
    assert _caddy_redirects() == web.PAGE_REDIRECTS


def test_task_knowledge_topic_redirect_matches_caddy() -> None:
    text = CADDYFILE_COMMON.read_text(encoding="utf-8")
    pattern = re.search(
        r"^@taskKnowledgeTopic path_regexp taskKnowledge (\S+)$", text, re.MULTILINE
    )
    target = re.search(
        r"^redir @taskKnowledgeTopic /knowledge/\{re\.taskKnowledge\.1\}\{\?query\} (\d{3})$",
        text,
        re.MULTILINE,
    )
    assert pattern is not None
    assert target is not None
    assert web._TASK_KNOWLEDGE_TOPIC.pattern == pattern.group(1)
    assert web._redirect_target("/task-knowledge/qubit_freq") == (
        "/knowledge/qubit_freq",
        int(target.group(1)),
    )


class _RecordingEnviron(Mapping[str, str]):
    """An empty mapping that records every name looked up in it."""

    def __init__(self) -> None:
        self.read: list[str] = []

    @override
    def __getitem__(self, key: str) -> str:
        self.read.append(key)
        raise KeyError(key)

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(())

    @override
    def __len__(self) -> int:
        return 0


def _entrypoint_runtime_config() -> tuple[list[str], set[str], str]:
    text = CADDY_ENTRYPOINT.read_text(encoding="utf-8")
    printf = re.search(r'printf "window\.__QDASH_CONFIG__ = \{(.*?)\};', text)
    assert printf is not None
    keys = [str(key) for key in re.findall(r'\\"(\w+)\\":%s', printf.group(1))]
    assignments = re.findall(r'\bRUNTIME_\w+="([^"]*)"', text)
    names = {str(name) for value in assignments for name in re.findall(r"\$\{(\w+)", value)}
    return keys, names, text


def test_runtime_config_keys_match_the_caddy_entrypoint() -> None:
    keys, _names, _text = _entrypoint_runtime_config()
    config = json.loads(
        web.runtime_config_script({}).removeprefix("window.__QDASH_CONFIG__ = ").rstrip(";\n")
    )
    assert list(config) == keys == ["env", "defaultTheme", "apiUrl", "timezone"]


def test_runtime_config_reads_the_entrypoint_variables() -> None:
    _keys, names, text = _entrypoint_runtime_config()
    environ = _RecordingEnviron()
    config = web.runtime_config_script(environ)
    # The native server is the API's origin, so API_URL is always /api there.
    assert set(environ.read) == names - {"API_URL"}
    assert set(environ.read) == {"ENV", "DEFAULT_THEME", "NEXT_PUBLIC_DEFAULT_THEME", "TIMEZONE"}
    assert '"defaultTheme":"light"' in config
    assert "NEXT_PUBLIC_DEFAULT_THEME:-light" in text
    assert f'"apiUrl":"{web.API_PREFIX}"' in config
    assert "API_URL:-/api" in text


def test_copied_runtime_constants_match_their_source() -> None:
    assert cli.PLUGIN_ENTRY_POINT_GROUP == plugin_registry.PLUGIN_ENTRY_POINT_GROUP
    assert cli.WORKER_ROLES == start_worker._ROLES
    assert runtime_paths.CONFIG_DIR_ENV == common_paths.CONFIG_DIR_ENV
    assert runtime_paths.CONFIG_OVERRIDE_DIR_ENV == common_paths.CONFIG_OVERRIDE_DIR_ENV
    assert runtime_paths.CALIB_DATA_PATH_ENV == common_paths.CALIB_DATA_PATH_ENV
    assert runtime_paths.LOG_DIR_ENV == start_worker.LOG_DIR_ENV
    assert local_env.PREFECT_PUBLIC_URL_ENV.lower() in Settings.model_fields
    assert local_plan.DEFAULT_WORK_POOL == DEFAULT_WORK_POOL
    assert worker_resource_defaults() == start_worker.RESOURCE_DEFAULTS


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: str(path.relative_to(REPO_ROOT)))
def test_the_native_worker_has_the_compose_worker_defaults(path: Path) -> None:
    compose = yaml.safe_load(path.read_text(encoding="utf-8"))
    environment = compose["services"]["user-flow-worker"]["environment"]
    defaults = {
        name: _interpolate(value, {})
        for name, value in environment.items()
        if name not in WORKER_ENV_WITHOUT_NATIVE_DEFAULT
    }
    assert defaults == dict(local_env.WORKER_DEFAULT_ENV), (
        "update qdash.runtime.local.env.WORKER_DEFAULT_ENV, or add the variable to "
        "WORKER_ENV_WITHOUT_NATIVE_DEFAULT with the reason a native worker needs no default"
    )
    # ${NAME:-default}: a user's value reaches the worker, and an empty one takes the default.
    for name, default in defaults.items():
        assert _interpolate(environment[name], {name: "user"}) == "user", name
        assert _interpolate(environment[name], {name: ""}) == default, name
    for name in WORKER_ENV_EMPTY_BY_DEFAULT:
        assert _interpolate(environment[name], {}) == "", (
            f"{name} now has a default: move it to qdash.runtime.local.env.WORKER_DEFAULT_ENV"
        )


def test_the_worker_default_allowlist_is_current() -> None:
    names: set[str] = set()
    for path in COMPOSE_FILES:
        compose = yaml.safe_load(path.read_text(encoding="utf-8"))
        names |= compose["services"]["user-flow-worker"]["environment"].keys()
    assert sorted(WORKER_ENV_WITHOUT_NATIVE_DEFAULT.keys() - names) == []


def _example_names(path: Path) -> set[str]:
    """Every variable an example sets or shows commented out, such as ``# NAME=value``."""
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r"^(?:#\s*)?([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))


def _service_env_names(tmp_path: Path) -> set[str]:
    layout = InstanceLayout(tmp_path / "home")
    ports = local_ports.Ports(api=5715, prefect=4200, mongo=27018)
    credentials = MongoCredentials("qdash", "pw")
    proxied = local_env.service_env(layout, ports, credentials, {}, proxy=True)
    with_agent = local_ports.Ports(api=5715, prefect=4200, mongo=27018, agent_internal=8002)
    variants = (
        local_env.service_env(layout, with_agent, credentials, {}),
        local_env.service_env(layout, ports, credentials, {}),
        local_env.service_env(layout, ports, credentials, {}, dev=True, ui_port=5713),
        local_env.service_env(layout, ports, credentials, {}, isolated_demo=True),
        proxied,
        local_caddy.caddy_env(
            proxied,
            layout,
            host="127.0.0.1",
            port=5715,
            api_port=6715,
            prefect_port=4200,
            ui_dir=None,
            vite_port=5713,
        ),
        {"FORWARDED_ALLOW_IPS": "127.0.0.1"},
    )
    return {name for env in variants for name in env} - SYSTEM_ENVS


@pytest.mark.parametrize("example", ENV_EXAMPLES, ids=lambda path: str(path.relative_to(REPO_ROOT)))
def test_env_examples_are_registered(example: Path) -> None:
    assert sorted(_example_names(example) - set(ENV_VARS)) == []


@pytest.mark.parametrize("example", ENV_EXAMPLES, ids=lambda path: str(path.relative_to(REPO_ROOT)))
def test_env_examples_set_the_canonical_names(example: Path) -> None:
    """The templates set QDASH_PORT and show config.d, never the legacy aliases."""
    text = example.read_text(encoding="utf-8")
    active = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))
    assert "QDASH_PORT" in active
    assert active & set(DEPRECATED_ENVS) == set()
    assert "API_PORT" not in _example_names(example)
    assert re.search(r"^# QDASH_CONFIG_OVERRIDE_DIR=\./config\.d$", text, flags=re.MULTILINE)


def test_env_examples_share_the_core_section() -> None:
    """The settings before the first blank line, which every installation sets, agree."""

    def core(path: Path) -> list[str]:
        block = path.read_text(encoding="utf-8").split("\n# Core\n", 1)[1].split("\n\n", 1)[0]
        return [str(name) for name in re.findall(r"^([A-Z][A-Z0-9_]*)=", block, re.MULTILINE)]

    repository, deploy = (core(path) for path in ENV_EXAMPLES)
    assert [name for name in deploy if name != "QDASH_VERSION"] == repository
    assert repository[:3] == ["ENV", "DEFAULT_BACKEND", "QDASH_PORT"]


def test_legacy_aliases_are_registered_with_their_replacements() -> None:
    for name, replacement in DEPRECATED_ENVS.items():
        assert replacement in ENV_VARS, replacement
        assert ENV_VARS[name].description.startswith("Legacy"), name
        assert replacement in ENV_VARS[name].description, name
    assert ENV_VARS["QDASH_PORT"].kind == "port"
    assert ENV_VARS["QDASH_PORT"].default == str(local_ports.DEFAULT_API_PORT)
    assert ENV_VARS["QDASH_CONFIG_OVERRIDE_PATH"].default == "./config.d"


def test_settings_fields_are_registered_with_their_defaults() -> None:
    for name, field in Settings.model_fields.items():
        spec = ENV_VARS.get(name.upper())
        assert spec is not None, f"{name.upper()} is not in qdash.common.env_registry"
        if isinstance(field.default, (str, int)) and spec.default is not None:
            assert spec.default == str(field.default), name.upper()


def test_runtime_variables_are_registered(tmp_path: Path) -> None:
    used = (
        _service_env_names(tmp_path)
        | set(local_env.DEMO_DROPPED_NAMES)
        | set(local_env._INHERITED_PREFECT_NAMES)
        | set(runtime_paths.PATH_ENVS)
        | set(runtime_paths.PATH_LIST_ENVS)
        | {runtime_paths.HOME_ENV, web.UI_DIR_ENV, caddy.CADDY_PATH_ENV}
        | {mcp.MCP_PATH_ENV, mcp.MCP_VERSION_ENV, MCP_URL_ENV}
        | {agent_runtime.AGENT_RUNTIME_PATH_ENV, agent_runtime.AGENT_RUNTIME_VERSION_ENV}
        | set(local_agent_runtime.LLM_PROVIDER_ENVS)
        | set(
            local_agent_runtime.agent_runtime_env(
                {},
                InstanceLayout(tmp_path / "home"),
                api_port=1,
                public_url="http://x",
                agent_port=2,
            )
        )
        | set(local_mcp.mcp_env({}, api_port=1, public_url="http://x", mcp_port=2))
        | {start_worker.WORKER_ROLE_ENV, start_worker.LOG_DIR_ENV, WORK_POOL_ENV}
        | {start_worker._PREFECT_LOG_FILE_ENV, "PREFECT_LOGGING_SETTINGS_PATH"}
        | set(start_worker.RESOURCE_DEFAULTS)
    )
    assert sorted(used - set(ENV_VARS)) == []


def _caddyfile_variables() -> dict[str, str | None]:
    """The ``{$NAME:default}`` variables of the Caddyfiles, with their defaults."""
    found: dict[str, str | None] = {}
    for name in ("Caddyfile", "Caddyfile.common", "Caddyfile.dev"):
        text = (CADDYFILE_COMMON.parent / name).read_text(encoding="utf-8")
        for variable, colon, default in re.findall(r"\{\$(\w+)(:?)([^}]*)\}", text):
            found[variable] = default if colon else None
    return found


def test_caddyfile_variables_are_registered_and_set_by_the_managed_instance(
    tmp_path: Path,
) -> None:
    variables = _caddyfile_variables()
    assert "QDASH_LISTEN_ADDR" in variables
    assert sorted(set(variables) - _service_env_names(tmp_path)) == []
    for name, default in variables.items():
        assert name in ENV_VARS, name
        if default is not None:
            assert ENV_VARS[name].default == default, name


def test_the_managed_prefect_uses_the_compose_proxy_settings(tmp_path: Path) -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    environment = compose["services"]["prefect-server"]["environment"]
    if isinstance(environment, list):
        environment = dict(item.split("=", 1) for item in environment)
    env = local_env.service_env(
        InstanceLayout(tmp_path), local_ports.Ports(5715, 4200, 27018), None, {}, proxy=True
    )
    for name in (
        "PREFECT_SERVER_UI_SERVE_BASE",
        "PREFECT_SERVER_UI_API_URL",
        "PREFECT_SERVER_API_CSRF_PROTECTION_ENABLED",
    ):
        assert env[name] == environment[name], name


def test_managed_instance_never_sets_client_variables(tmp_path: Path) -> None:
    assert _service_env_names(tmp_path) & client_only_env_names() == set()


def _interpolate(value: object, environ: Mapping[str, str]) -> str:
    """Compose's ``${NAME}``, ``${NAME:-default}``, and ``${NAME-default}``, nested defaults too."""

    def replace(match: re.Match[str]) -> str:
        name, colon, default = match.group(1), match.group(2), str(match.group(3) or "")
        if name in environ and (environ[name] or not colon):
            return environ[name]
        return default

    # Innermost first: a default holds no "$", so ${A:-${B:-x}} resolves ${B:-x} first.
    text, previous = str(value), None
    while text != previous:
        previous = text
        text = re.sub(r"\$\{(\w+)(?:(:?)-([^}$]*))?\}", replace, text)
    return text


def _example_env() -> dict[str, str]:
    env: dict[str, str] = {}
    load_env_file(str(ENV_EXAMPLES[0]), env)
    return env


def _compose_worker_env() -> dict[str, str]:
    """The environment of the Compose ``user-flow-worker`` built from ``.env.example``."""
    dotenv = _example_env()
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    service = compose["services"]["user-flow-worker"]["environment"]
    return dotenv | {name: _interpolate(value, dotenv) for name, value in service.items()}


def _native_env() -> dict[str, str]:
    """The same ``.env.example`` for ``--env-file``, without what applies only to Compose."""
    compose_only = {
        "QUBEX_CONFIG_PATH",
        "CONFIG_PATH",
        "MONGO_INITDB_ROOT_USERNAME",
        "MONGO_INITDB_ROOT_PASSWORD",
    }
    return {name: value for name, value in _example_env().items() if name not in compose_only}


def _leaves(data: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _leaves(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def _view(options: ConfigOptions, environ: Mapping[str, str], cwd: Path) -> dict[str, Any]:
    _inputs, _effective, view = resolve_view(options, environ, cwd=cwd)
    # The JSON document of `qdash server config view --json`, through a JSON round trip.
    return json.loads(json.dumps(view_json(view, show_sources=False)))


def test_compose_and_managed_views_differ_only_in_topology(tmp_path: Path) -> None:
    docker = dict(_leaves(_view(ConfigOptions(external=True), _compose_worker_env(), tmp_path)))
    native = dict(_leaves(_view(ConfigOptions(home="home"), _native_env(), tmp_path)))

    assert docker.keys() == native.keys()
    differing = {key for key in docker if docker[key] != native[key]}
    assert sorted(differing - TOPOLOGY_KEYS) == []
    assert native["worker.resource_defaults.QDASH_MONGO_MAX_POOL_SIZE"] == "10"
    assert docker["backend.default_backend"] == native["backend.default_backend"]
    assert docker["mongo.host"] == "mongo"
    assert native["mongo.host"] == "127.0.0.1"
    # One .env: Compose publishes Caddy on QDASH_PORT, and a managed instance serves on it.
    assert docker["ports.public_port"] == native["ports.public_port"] == 5714
    assert docker["public.public_url"] == "http://localhost:5714"
    assert native["public.public_url"] == "http://127.0.0.1:5714"


def _image_api_command() -> list[str]:
    """The ``CMD`` of the Dockerfile's ``api`` stage."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    stage = re.search(r"^FROM \S+ AS api$(.*?)(?=^FROM )", text, flags=re.MULTILINE | re.DOTALL)
    assert stage is not None
    (command,) = re.findall(r"^CMD (\[.*\])$", stage.group(1), flags=re.MULTILINE)
    return [str(argument) for argument in json.loads(command)]


API_SERVER_ENVS = ("API_PORT", "API_WORKERS", "API_LOG_LEVEL")


def _compose_api_service() -> dict[str, Any]:
    service = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["api"]
    assert isinstance(service, dict)
    return service


def _container_options(command: list[str]) -> server.ServerOptions:
    assert command[0] == "qdash"
    options = cli_server._server_options(cli._parser().parse_args(command[1:]))
    server.validate_options(options)
    return options


@pytest.mark.parametrize(
    "environ", [{}, {"API_PORT": "6000", "API_WORKERS": "2", "API_LOG_LEVEL": "debug"}]
)
def test_the_image_command_serves_with_the_settings_compose_passes(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]
) -> None:
    """Compose replaces neither CMD nor ENTRYPOINT; it configures the image's command by env."""
    service = _compose_api_service()
    assert not {"command", "entrypoint"} & set(service)
    for name in API_SERVER_ENVS:
        monkeypatch.delenv(name, raising=False)
    image = _container_options(_image_api_command())
    assert "--log-level" not in server.gunicorn_argv(image)

    for name in API_SERVER_ENVS:
        monkeypatch.setenv(name, _interpolate(service["environment"][name], environ))

    # Migrates first; an ENTRYPOINT would also migrate for one-off commands.
    assert not image.skip_migrations
    port, workers = environ.get("API_PORT", "5715"), environ.get("API_WORKERS", "4")
    assert server.gunicorn_argv(image) == [
        "gunicorn", "qdash.api.main:app", "--workers", workers,
        "--worker-class", "uvicorn.workers.UvicornWorker", "--bind", f"0.0.0.0:{port}",
        "--forwarded-allow-ips=*", "--log-level", environ.get("API_LOG_LEVEL", "info"),
    ]  # fmt: skip


def test_api_container_variables_are_registered_with_their_defaults() -> None:
    environment = _compose_api_service()["environment"]
    defaults = {name: _interpolate(environment[name], {}) for name in API_SERVER_ENVS}
    assert {name: ENV_VARS[name].default for name in defaults} == defaults
    assert ENV_VARS[server.API_WORKERS_ENV].default == str(server.DEFAULT_GUNICORN_WORKERS)


def test_view_names_a_source_for_every_item(tmp_path: Path) -> None:
    _inputs, _effective, view = resolve_view(ConfigOptions(home="home"), {}, cwd=tmp_path)
    leaves = {key for key, _value in _leaves(view.data)} - {"mode"}
    assert sorted(leaves - set(view.sources)) == []
