"""``qdash server start``: apply pending database migrations, then serve the QDash API.

The API is the FastAPI application ``qdash.api.main:app``, served by uvicorn. It is loaded
by its import string, so it runs from any working directory once ``qdash`` is installed, and
``--reload`` and ``--workers`` start their processes the same way. Migrations run once, in
this process, before the server starts.

``--server gunicorn`` is how the API image serves: after the migrations this process is replaced
(``exec``) by gunicorn with uvicorn workers, so in a container gunicorn is PID 1 and receives the
stop signal itself. It serves the API alone, because Caddy serves the UI there, and only with
``--external``. ``--workers`` then defaults to ``API_WORKERS``, else 4, and ``--log-level`` to
``API_LOG_LEVEL``, else gunicorn's own default; uvicorn ignores both variables and keeps one
process.

``--server granian`` is an opt-in alternative that needs the ``granian`` extra. Like gunicorn it
replaces this process, serves the API alone, and takes ``--workers`` and ``--log-level`` from the
same variables. Its workers load ``qdash.runtime.granian_app``, which applies
``FORWARDED_ALLOW_IPS``. It also runs in a managed instance behind Caddy, with one worker unless
``--workers`` is given. On SIGTERM its workers get ``GRANIAN_WORKERS_KILL_TIMEOUT`` seconds to
finish open responses, such as an SSE stream, before they are killed.

When a built web UI is available, the server also serves it from the same origin through
``qdash.runtime.web`` (the UI at ``/``, the API at ``/api``), as Caddy does in the Docker
Compose stack. The UI is the one ``--ui-dir`` names, else the one bundled in the installed
wheel, else, in an editable install from a source checkout, the checkout's built ``ui/dist``.
``--no-ui`` serves the API alone, and ``--ui`` makes a missing UI an error.

``--dev`` is ``--reload`` for development: a single process that restarts when the QDash
sources, editable-installed ``qdash.plugins`` sources, or YAML configuration change, and that lets
the Vite dev server's origin call the API.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn
from urllib.parse import unquote, urlparse

from qdash.runtime.env_file import normalize_api_port

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

APP_IMPORT_STRING = "qdash.api.main:app"
WEB_APP_FACTORY = "qdash.runtime.web:create_web_app_from_environment"
"""The uvicorn factory of the same-origin UI and API; it reads ``QDASH_UI_DIR``."""
DEFAULT_HOST = "127.0.0.1"
"""Loopback by default: exposing the API on other interfaces is an explicit choice."""

# src/qdash, the package tree --reload watches instead of the working directory.
_QDASH_PACKAGE_DIR = Path(__file__).resolve().parents[1]

PLUGIN_ENTRY_POINT_GROUP = "qdash.plugins"
CHECKOUT_PROJECT_NAME = "qdash-app"
"""The ``[project].name`` of the root ``pyproject.toml`` of a QDash source checkout."""

UI_DIR_ENV = "QDASH_UI_DIR"
"""As in ``qdash.runtime.web``; repeated so option checks import no web code."""

UI_DEV_PORT = 5713
"""The default port of the Vite dev server (``bun run --cwd ui dev``), as in ``ui/vite.config.ts``.

``UI_DEV_PORT`` overrides it, there and here."""
CORS_ORIGINS_ENV = "API_CORS_ORIGINS"

ServerName = Literal["uvicorn", "gunicorn", "granian"]
GUNICORN_WORKER_CLASS = "uvicorn.workers.UvicornWorker"
API_WORKERS_ENV = "API_WORKERS"
DEFAULT_GUNICORN_WORKERS = 4
"""The worker processes of gunicorn and Granian without ``--workers`` and ``API_WORKERS``."""
API_LOG_LEVEL_ENV = "API_LOG_LEVEL"
"""The level of gunicorn's or Granian's own logs; ``LOG_LEVEL`` is the level of the QDash logs."""
FORWARDED_ALLOW_IPS_ENV = "FORWARDED_ALLOW_IPS"

GRANIAN_APP_FACTORY = "qdash.runtime.granian_app:create_granian_app"
GRANIAN_ENV_PREFIX = "GRANIAN_"
"""Granian reads every option of its command from a variable with this prefix."""
GRANIAN_WORKERS_KILL_TIMEOUT = 30
"""Seconds a stop waits for open responses, as gunicorn's graceful timeout does by default.

Granian itself sets no limit, so an SSE stream whose client stays would hold the stop forever."""
GRANIAN_LOG_LEVELS = ("critical", "error", "warning", "warn", "info", "debug", "notset")

logger = logging.getLogger(__name__)


class ServerOptionsError(ValueError):
    """Options that cannot be combined or are out of range; a usage error."""


@dataclass(frozen=True)
class ServerOptions:
    """How ``qdash server start`` runs the API."""

    host: str = DEFAULT_HOST
    port: int | None = None
    workers: int | None = None
    """None is 1 with uvicorn, and ``API_WORKERS`` (default 4) with gunicorn and Granian."""
    reload: bool = False
    skip_migrations: bool = False
    ui: bool | None = None
    """True requires a built UI, False serves the API alone, None serves a UI when found."""
    ui_dir: Path | None = None
    """A built UI directory, such as a checkout's ``ui/dist``, instead of the bundled one."""
    dev: bool = False
    """Development mode: auto-reload on QDash and editable plugin source changes."""
    server: ServerName = "uvicorn"
    forwarded_allow_ips: str | None = None
    """Peers whose X-Forwarded headers are trusted; None leaves ``FORWARDED_ALLOW_IPS``."""
    log_level: str | None = None
    """The ``--log-level`` of gunicorn or Granian; None is ``API_LOG_LEVEL``, else its default."""


def is_decimal(text: str) -> bool:
    """Whether ``text`` is only ASCII digits; ``int`` also takes ``1_0``, ``+1``, and ``\u0661``."""
    return text.isascii() and text.isdecimal()


def parse_port(name: str, value: str) -> int:
    """``value``, given as the option or variable ``name``, as a port.

    Raises:
        ServerOptionsError: It is not a port between 1 and 65535.
    """
    text = value.strip()
    if not is_decimal(text) or not 0 < int(text) < 65536:
        msg = f"{name} must be a port between 1 and 65535, not {text!r}"
        raise ServerOptionsError(msg)
    return int(text)


def parse_workers(name: str, value: str) -> int:
    """``value``, given as the option or variable ``name``, as a number of processes.

    Raises:
        ServerOptionsError: It is not an integer of at least 1.
    """
    text = value.strip()
    if not is_decimal(text) or int(text) < 1:
        msg = f"{name} must be an integer of at least 1, not {text!r}"
        raise ServerOptionsError(msg)
    return int(text)


def server_port(options: ServerOptions) -> int:
    """The port to bind: ``--port``, else ``API_PORT``, else the default of the settings.

    ``API_PORT`` is checked even when ``--port`` wins, because the settings of the API read it
    too and would stop it after the migrations.

    Raises:
        ServerOptionsError: ``API_PORT`` is not a port.
    """
    from qdash.config import Settings
    from qdash.runtime.local.env import api_port_from_env

    from_env = api_port_from_env()
    if options.port is not None:
        return options.port
    # model_construct gives the default without reading the environment.
    return Settings.model_construct().api_port if from_env is None else from_env


def run_migrations() -> dict[str, Any]:
    """Apply every pending database migration and return the runner's statistics."""
    from qdash.dbmodel.migration import run_pending_migrations_from_environment

    stats = run_pending_migrations_from_environment(dry_run=False)
    logger.info("Database migrations complete: %s", stats)
    return stats


def uvicorn_options(options: ServerOptions) -> dict[str, Any]:
    """The keyword arguments for ``uvicorn.run``."""
    kwargs: dict[str, Any] = {
        "host": options.host,
        "port": server_port(options),
    }
    if options.reload or options.dev:
        kwargs["reload"] = True
        watched = [_QDASH_PACKAGE_DIR, *(editable_plugin_dirs() if options.dev else [])]
        if options.dev:
            from qdash.runtime.dev_reload import YAML_PATTERNS, config_dirs

            watched.extend(path for path in config_dirs(os.environ) if path.is_dir())
            kwargs["reload_includes"] = list(YAML_PATTERNS)
        kwargs["reload_dirs"] = [str(path) for path in _outermost(watched)]
    else:
        kwargs["workers"] = worker_count(options)
    if options.forwarded_allow_ips is not None:
        kwargs["forwarded_allow_ips"] = options.forwarded_allow_ips
    return kwargs


def worker_count(options: ServerOptions, environ: Mapping[str, str] | None = None) -> int:
    """The number of server processes: ``--workers``, else the default of ``options.server``.

    Raises:
        ServerOptionsError: gunicorn or Granian takes the number from ``API_WORKERS``, which
            is not an integer of at least 1.
    """
    if options.workers is not None:
        return options.workers
    if options.server == "uvicorn":
        return 1
    env = os.environ if environ is None else environ
    value = env.get(API_WORKERS_ENV, "")
    return parse_workers(API_WORKERS_ENV, value) if value.strip() else DEFAULT_GUNICORN_WORKERS


def gunicorn_log_level(
    options: ServerOptions, environ: Mapping[str, str] | None = None
) -> str | None:
    """The log level of gunicorn: ``--log-level``, else ``API_LOG_LEVEL``, else None.

    None leaves gunicorn's own default (``info``).
    """
    if options.log_level is not None:
        return options.log_level
    env = os.environ if environ is None else environ
    return env.get(API_LOG_LEVEL_ENV, "").strip() or None


def server_log_level(
    options: ServerOptions, environ: Mapping[str, str] | None = None
) -> str | None:
    """The log level of the server itself: ``--log-level``, else ``API_LOG_LEVEL``, else None.

    None leaves the server's own default; uvicorn reads neither.

    Raises:
        ServerOptionsError: Granian has no such level.
    """
    if options.server == "uvicorn":
        return None
    level = gunicorn_log_level(options, environ)
    if options.server == "gunicorn" or level is None:
        return level
    normalized = level.strip().lower()
    if normalized not in GRANIAN_LOG_LEVELS:
        name = API_LOG_LEVEL_ENV if options.log_level is None else "--log-level"
        msg = (
            f"{name} must be one of {', '.join(GRANIAN_LOG_LEVELS)} with --server granian, "
            f"not {level!r}"
        )
        raise ServerOptionsError(msg)
    return normalized


def gunicorn_argv(options: ServerOptions) -> list[str]:
    """The gunicorn command line that serves the API with ``options``."""
    host = options.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    argv = [
        "gunicorn", APP_IMPORT_STRING, "--workers", str(worker_count(options)),
        "--worker-class", GUNICORN_WORKER_CLASS, "--bind", f"{host}:{server_port(options)}",
    ]  # fmt: skip
    if options.forwarded_allow_ips is not None:
        argv.append(f"--forwarded-allow-ips={options.forwarded_allow_ips}")
    log_level = gunicorn_log_level(options)
    if log_level is not None:
        argv += ["--log-level", log_level]
    return argv


def gunicorn_executable() -> str:
    """The gunicorn command next to the running interpreter, else the one on ``PATH``.

    Raises:
        ServerOptionsError: There is no executable gunicorn command.
    """
    script = Path(sys.executable).with_name("gunicorn")
    found = shutil.which(str(script)) or shutil.which("gunicorn")
    if found is None:
        msg = (
            "--server gunicorn needs the gunicorn command, but there is no executable one in "
            f"{script.parent} or on PATH; install the gunicorn package in this environment"
        )
        raise ServerOptionsError(msg)
    return found


def granian_host(host: str) -> str:
    """``host`` as Granian binds it: an IP address, without the brackets of an IPv6 literal.

    Granian resolves no names and knows no IPv6 scopes (``fe80::1%en0``), and would only fail
    after the migrations.

    Raises:
        ServerOptionsError: It is anything else.
    """
    bracketed = host.startswith("[") and host.endswith("]")
    address = host[1:-1] if bracketed else host
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        parsed = None
    if parsed is None or "%" in address or (bracketed and parsed.version != 6):
        msg = f"--host must be an IP address without a scope with --server granian, not {host!r}"
        raise ServerOptionsError(msg)
    return address


def granian_argv(options: ServerOptions) -> list[str]:
    """The Granian command line that serves the API with ``options``.

    The API sets its own ``root_path``, so no ``--url-path-prefix`` is passed: it would add the
    ``/api`` prefix twice.

    Raises:
        ServerOptionsError: The host is not an IP address, or a number or level is invalid.
    """
    argv = [
        "granian", GRANIAN_APP_FACTORY, "--factory", "--interface", "asgi",
        "--host", granian_host(options.host), "--port", str(server_port(options)),
        "--workers", str(worker_count(options)),
        "--workers-kill-timeout", str(GRANIAN_WORKERS_KILL_TIMEOUT),
    ]  # fmt: skip
    log_level = server_log_level(options)
    if log_level is not None:
        argv += ["--log-level", log_level]
    return argv


def granian_executable() -> str:
    """The granian command next to the running interpreter, else the one on ``PATH``.

    Raises:
        ServerOptionsError: There is no executable granian command.
    """
    script = Path(sys.executable).with_name("granian")
    found = shutil.which(str(script)) or shutil.which("granian")
    if found is None:
        msg = (
            "--server granian needs the granian command, but there is no executable one in "
            f"{script.parent} or on PATH; install the granian extra: qdash-app[granian], or "
            "`uv sync --extra granian` in a source checkout"
        )
        raise ServerOptionsError(msg)
    return found


def granian_env(options: ServerOptions, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of Granian: ``environ`` without the variables that would set its options.

    ``--forwarded-allow-ips`` becomes ``FORWARDED_ALLOW_IPS``, which the workers read in
    ``qdash.runtime.granian_app``.

    Raises:
        ServerOptionsError: The trusted peers, given either way, are not addresses or networks.
    """
    from qdash.runtime.granian_app import parse_forwarded_allow_ips

    source = os.environ if environ is None else environ
    env = {name: value for name, value in source.items() if not name.startswith(GRANIAN_ENV_PREFIX)}
    if options.forwarded_allow_ips is not None:
        env[FORWARDED_ALLOW_IPS_ENV] = options.forwarded_allow_ips
    parse_forwarded_allow_ips(env.get(FORWARDED_ALLOW_IPS_ENV))
    return env


def _exec(executable: str, argv: list[str], env: Mapping[str, str] | None = None) -> NoReturn:
    """Replace this process with ``executable``, in ``env`` or else this environment."""
    # exec discards what Python has buffered.
    sys.stdout.flush()
    sys.stderr.flush()
    if env is None:
        os.execv(executable, argv)  # noqa: S606 - no shell wanted
    os.execve(executable, argv, env)  # noqa: S606 - no shell wanted


def _outermost(paths: list[Path]) -> list[Path]:
    """``paths`` without duplicates or directories inside another one, in order."""
    kept: list[Path] = []
    for path in paths:
        if any(path == other or path.is_relative_to(other) for other in kept):
            continue
        kept = [other for other in kept if not other.is_relative_to(path)]
        kept.append(path)
    return kept


def _editable_source_dir(direct_url: str) -> Path | None:
    """The source directory of an editable install's ``direct_url.json``, or None."""
    try:
        record = json.loads(direct_url)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict) or not (record.get("dir_info") or {}).get("editable"):
        return None
    url = urlparse(str(record.get("url", "")))
    if url.scheme != "file":
        return None
    project = Path(unquote(url.path))
    source = project / "src"
    directory = source if source.is_dir() else project
    return directory.resolve() if directory.is_dir() else None


def editable_plugin_dirs() -> list[Path]:
    """The source directories of the editable-installed distributions with QDash plugins.

    A distribution counts when it publishes a ``qdash.plugins`` entry point and its
    ``direct_url.json`` marks an editable install; its ``src/`` directory is watched when
    it has one, else its project directory. Nothing is imported.
    """
    found: list[Path] = []
    for distribution in distributions():
        if not any(ep.group == PLUGIN_ENTRY_POINT_GROUP for ep in distribution.entry_points):
            continue
        direct_url = distribution.read_text("direct_url.json")
        directory = None if direct_url is None else _editable_source_dir(direct_url)
        if directory is not None and directory not in found:
            found.append(directory)
    return sorted(found)


def validate_options(options: ServerOptions) -> None:
    """Raise :class:`ServerOptionsError` for options the server would reject or ignore."""
    if options.workers is not None and options.workers < 1:
        msg = "--workers must be at least 1"
        raise ServerOptionsError(msg)
    if options.reload and options.workers not in {None, 1}:
        msg = "--reload runs a single process; it cannot be combined with --workers"
        raise ServerOptionsError(msg)
    if options.dev and options.workers not in {None, 1}:
        msg = "--dev runs a single auto-reloading process; it cannot be combined with --workers"
        raise ServerOptionsError(msg)
    if options.port is not None and not 0 < options.port < 65536:
        msg = "--port must be between 1 and 65535"
        raise ServerOptionsError(msg)
    if options.server != "uvicorn":
        given = [
            flag
            for flag, value in (
                ("--reload", options.reload),
                ("--dev", options.dev),
                ("--ui", options.ui is True),
                ("--ui-dir", options.ui_dir is not None),
            )
            if value
        ]
        if given:
            msg = f"{', '.join(given)} cannot be combined with --server {options.server}"
            raise ServerOptionsError(msg)
    elif options.log_level is not None:
        msg = (
            "--log-level needs --server gunicorn or --server granian; LOG_LEVEL sets the level "
            "of the QDash logs"
        )
        raise ServerOptionsError(msg)
    if options.server == "granian" and options.forwarded_allow_ips is not None:
        from qdash.runtime.granian_app import parse_forwarded_allow_ips

        parse_forwarded_allow_ips(options.forwarded_allow_ips)


def validate_managed_options(options: ServerOptions, *, proxy: bool = True) -> None:
    """Raise :class:`ServerOptionsError` for options a managed instance cannot honor.

    A managed instance runs uvicorn or Granian and trusts only its own Caddy, so the options
    only ``--external`` honors would be silently ignored. Granian serves the API alone, so it
    needs that Caddy (``proxy``) for the web UI. What would stop the Granian child is checked
    here too, before MongoDB, Prefect, and the migrations run.
    """
    given = [
        flag
        for flag, value in (
            ("--server gunicorn", options.server == "gunicorn"),
            ("--forwarded-allow-ips", options.forwarded_allow_ips is not None),
            ("--log-level", options.log_level is not None),
        )
        if value
    ]
    if given:
        msg = f"{', '.join(given)} can only be used with --external"
        raise ServerOptionsError(msg)
    if options.server == "granian":
        if not proxy:
            msg = (
                "--server granian serves no web UI, so it cannot be combined with --no-proxy; "
                "use the managed Caddy or --external"
            )
            raise ServerOptionsError(msg)
        validate_options(options)
        server_log_level(options)
        granian_executable()


def hmr_command(api_url: str) -> str:
    """The command that runs the Vite dev server with hot reload against the API at ``api_url``."""
    return f"API_URL={api_url}/api bun run --cwd ui dev"


def ui_dev_origins(port: int, hosts: Sequence[str] = ()) -> list[str]:
    """The browser origins of a Vite dev server on ``port``: localhost, 127.0.0.1, ``hosts``."""
    names = dict.fromkeys(("localhost", "127.0.0.1", *hosts))
    return [f"http://{host}:{port}" for host in names]


def _explicit_cors_origins(env: Mapping[str, str]) -> list[str] | None:
    """The origins ``API_CORS_ORIGINS`` (a JSON list) or ``CLIENT_URL`` choose, or None."""
    value = env.get(CORS_ORIGINS_ENV, "").strip()
    if value:
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            return list(parsed)
        return None
    client_url = env.get("CLIENT_URL", "").strip()
    return [client_url] if client_url else None


def dev_cors_environment(
    environ: Mapping[str, str] | None = None,
    *,
    ui_dev_port: int | None = None,
    ui_dev_hosts: Sequence[str] = (),
) -> dict[str, str]:
    """The variables ``--dev`` adds so the Vite dev server's origin may call the API.

    Without ``ui_dev_port``, the Vite port is ``UI_DEV_PORT`` (default 5713), and nothing is
    added when ``API_CORS_ORIGINS`` or ``CLIENT_URL`` already chooses the origins.
    ``ui_dev_port`` names a Vite dev server the local runtime manages: its origins are always
    added, after the origins ``API_CORS_ORIGINS`` or ``CLIENT_URL`` choose, so an ephemeral
    port that cannot be known in advance is still allowed. An ``API_CORS_ORIGINS`` that is not
    a JSON list of strings is left for the API to reject. The local defaults of
    ``qdash.config`` are kept next to the dev server's origins.
    """
    env = os.environ if environ is None else environ
    explicit = _explicit_cors_origins(env)
    if ui_dev_port is None:
        if env.get(CORS_ORIGINS_ENV, "").strip() or env.get("CLIENT_URL", "").strip():
            return {}
        port_value = env.get("UI_DEV_PORT", "").strip()
        port = int(port_value) if port_value.isdigit() else UI_DEV_PORT
    else:
        if env.get(CORS_ORIGINS_ENV, "").strip() and explicit is None:
            return {}
        port = ui_dev_port
    if explicit is None:
        ui_port = env.get("QDASH_PORT", "").strip() or env.get("UI_PORT", "").strip() or "5714"
        explicit = [f"http://{host}:{ui_port}" for host in ("localhost", "127.0.0.1")]
    origins = [*ui_dev_origins(port, ui_dev_hosts), *explicit]
    return {CORS_ORIGINS_ENV: json.dumps(list(dict.fromkeys(origins)))}


def checkout_root(package_dir: Path | None = None) -> Path | None:
    """The root of the QDash source checkout this ``qdash`` package runs from, or None.

    Only an editable install runs from a checkout: ``<root>/src/qdash`` next to the root
    ``pyproject.toml`` of the ``qdash-app`` project and the ``ui/package.json`` of its web UI.
    An installed wheel lives in ``site-packages``, so this is None and nothing outside the
    package is ever looked at.
    """
    package = (package_dir or _QDASH_PACKAGE_DIR).resolve()
    if package.name != "qdash" or package.parent.name != "src":
        return None
    root = package.parent.parent
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file() or not (root / "ui" / "package.json").is_file():
        return None
    import tomllib

    try:
        project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return root if project.get("name") == CHECKOUT_PROJECT_NAME else None


def checkout_ui_dir(root: Path | None = None) -> Path | None:
    """The checkout's built ``ui/dist``, or None when there is no checkout or no build.

    ``ui/`` must resolve inside the checkout and ``ui/dist`` inside the resolved ``ui/``, so
    a symbolic link at either level cannot point the server at another directory, and the
    directory must hold a built UI.
    """
    from qdash.runtime.web import has_built_ui

    root = checkout_root() if root is None else root
    if root is None:
        return None
    checkout = root.resolve()
    ui_root = (root / "ui").resolve()
    if ui_root == checkout or not ui_root.is_relative_to(checkout):
        return None
    candidate = (ui_root / "dist").resolve()
    if candidate == ui_root or not candidate.is_relative_to(ui_root):
        return None
    return candidate if candidate.is_dir() and has_built_ui(candidate) else None


def resolve_ui_dir(options: ServerOptions) -> Path | None:
    """The built UI directory to serve, or None to serve the API alone.

    ``--ui-dir`` wins, then the UI bundled in the installed wheel, then the built ``ui/dist``
    of the source checkout an editable install runs from. Raise :class:`ServerOptionsError`
    when ``--ui-dir`` holds no built UI, when ``--ui`` finds none, or when ``--ui-dir`` is
    combined with ``--no-ui``.
    """
    from qdash.runtime.web import WEB_DIR, has_built_ui

    if options.ui is False:
        if options.ui_dir is not None:
            msg = "--ui-dir cannot be combined with --no-ui"
            raise ServerOptionsError(msg)
        return None
    if options.ui_dir is not None:
        ui_dir = options.ui_dir.expanduser().resolve()
        if not has_built_ui(ui_dir):
            msg = f"--ui-dir {ui_dir} holds no built UI (index.html is missing)"
            raise ServerOptionsError(msg)
        return ui_dir
    if has_built_ui(WEB_DIR):
        return WEB_DIR
    checkout = checkout_ui_dir()
    if checkout is not None:
        return checkout
    if options.ui:
        msg = (
            "--ui needs a built UI, but this qdash installation bundles none; "
            "pass --ui-dir (for example ui/dist after `bun run --cwd ui build`)"
        )
        raise ServerOptionsError(msg)
    return None


def _migrate(options: ServerOptions) -> None:
    if options.skip_migrations:
        logger.info("Skipping database migrations")
    else:
        run_migrations()


def start_server(options: ServerOptions) -> None:
    """Run the migrations unless skipped, then serve the API until the server stops.

    uvicorn handles SIGINT and SIGTERM and shuts down gracefully; gunicorn and Granian replace
    this process, so this function does not return. A failed migration raises before the server
    starts, so the API never serves a database it has not migrated.
    """
    validate_options(options)
    # The API and its server processes inherit this, so their settings agree with the port.
    normalize_api_port(os.environ)
    if options.server == "gunicorn":
        argv, executable = gunicorn_argv(options), gunicorn_executable()
        _migrate(options)
        _exec(executable, argv)
    if options.server == "granian":
        argv, executable, env = granian_argv(options), granian_executable(), granian_env(options)
        _migrate(options)
        _exec(executable, argv, env)
    ui_dir = resolve_ui_dir(options)
    kwargs = uvicorn_options(options)
    _migrate(options)

    import uvicorn

    if options.dev:
        # The reloaded server process inherits these; set before uvicorn starts it.
        os.environ.update(dev_cors_environment())
    if ui_dir is None:
        uvicorn.run(APP_IMPORT_STRING, **kwargs)
        return
    # Server processes started by --workers or --reload read the directory from here.
    os.environ[UI_DIR_ENV] = str(ui_dir)
    logger.info("Serving the web UI from %s", ui_dir)
    uvicorn.run(WEB_APP_FACTORY, factory=True, **kwargs)
