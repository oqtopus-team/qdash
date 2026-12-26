"""The ``qdash`` command: run the QDash server and worker from an installed package.

- ``qdash server start`` runs a managed local instance: the official ``mongod``, a Prefect
  server on SQLite, the database migrations, the API, the Agent Runtime for the AI features
  once a model credential is set (``--no-agent`` leaves it out), the remote MCP server
  (``--no-mcp`` leaves it out), Caddy in front of the web UI, the API, Prefect, and ``/mcp`` (``--no-proxy``
  leaves it out), and the worker, stopped in reverse order on
  Ctrl-C (``qdash.runtime.local``). ``--ephemeral`` runs it in a temporary home deleted on
  exit; ``--external`` serves only the API and UI against the MongoDB and Prefect the
  environment names, and starts or stops neither; the API image runs it with
  ``--server gunicorn``. A managed instance creates a local admin on its first start
  (``qdash.runtime.bootstrap``); ``--demo`` adds a chip on the ``qubex_emulator`` simulator, and
  ``--dev`` reloads on source changes and, in a source checkout, runs the Vite dev server of
  the web UI.
- ``qdash server init`` scaffolds the home and settings file of a managed instance, without
  starting anything (``qdash.runtime.init_cli``).
- ``qdash server status`` and ``qdash server stop`` show and stop the managed instance.
- ``qdash server config view`` and ``qdash server config validate`` show and check the
  configuration a server would run with, without starting anything
  (``qdash.runtime.config_cli``).
- ``qdash worker start`` sets up and starts the Prefect worker.
- ``qdash plugin`` inspects and manages plugins in this Python environment.
- ``qdash version`` prints the QDash and Python versions and the installed plugins.
- ``qdash config ...`` is the qdash-sdk command (``qdash config init``), run unchanged.

``qdash server start`` and ``qdash worker start`` read no ``.env`` file unless ``--env-file``
names one (``qdash.runtime.env_file``), whose variables rank below the environment's own. Without
``--env-file``, ``qdash server start`` of a managed persistent instance and
``qdash server config view`` and ``validate`` read ``<home>/.env`` when it exists, unless
``--no-env-file``; the ``.env`` of the current directory is never read unless that directory is
the home.

``qdash server start`` of a managed persistent instance runs in ``<home>/venv`` when that
environment exists, whichever Python started the command.

``python -m qdash.runtime`` runs the same command. Each command imports the server, the
worker, or the SDK only when it runs, so ``qdash --help`` and ``qdash version`` start fast and
never touch the database, the API, or the workflow engine.
"""

from __future__ import annotations

import argparse
import logging
import os
import platform
import shlex
import sys
from importlib.metadata import PackageNotFoundError, entry_points, version
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from qdash.runtime.config_view import ConfigOptions
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.server import ServerOptions

PROG = "qdash"
DISTRIBUTION = "qdash-app"
PLUGIN_ENTRY_POINT_GROUP = "qdash.plugins"
"""The entry point group of QDash plugins, as in ``qdash.common.plugins.registry``."""

WORKER_ROLES = ("default", "backend")
"""The roles of ``qdash.workflow.start_worker``, repeated so ``--help`` imports no workflow code."""

SERVERS = ("uvicorn", "gunicorn")
"""The ``ServerName`` values of ``qdash.runtime.server``, repeated so ``--help`` does not import it."""

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130


def _write(text: str) -> None:
    sys.stdout.write(text + "\n")


def _error(message: str) -> None:
    sys.stderr.write(f"{PROG}: error: {message}\n")


def _warn(message: str) -> None:
    sys.stderr.write(f"{PROG}: warning: {message}\n")


def qdash_version() -> str:
    """The installed version of the ``qdash-app`` distribution, or ``unknown``."""
    try:
        return version(DISTRIBUTION)
    except PackageNotFoundError:
        return "unknown"


def plugin_names() -> list[str]:
    """The ids of the installed ``qdash.plugins`` entry points; no plugin is imported."""
    return sorted(
        {entry_point.name for entry_point in entry_points(group=PLUGIN_ENTRY_POINT_GROUP)}
    )


def _version(_args: argparse.Namespace) -> int:
    plugins = plugin_names()
    rows = (
        ("QDash version", qdash_version()),
        ("Python version", platform.python_version()),
        ("Plugins", ", ".join(plugins) if plugins else "none"),
    )
    width = max(len(label) for label, _ in rows) + 2
    for label, value in rows:
        _write(f"{label + ':':<{width}}{value}")
    return EXIT_OK


def _path_overrides(args: argparse.Namespace) -> None:
    from qdash.runtime.paths import PathOverrides, apply_path_overrides

    apply_path_overrides(
        PathOverrides(
            config_dir=args.config_dir,
            log_dir=args.log_dir,
            calib_data_dir=args.calib_data_dir,
            config_override_dir=args.config_override_dir,
        )
    )


def _load_env_file(args: argparse.Namespace) -> bool:
    """Load ``--env-file`` when given; False, with the error reported, when it cannot."""
    if not args.env_file:
        return True
    from qdash.runtime.env_file import EnvFileError, load_env_file

    try:
        load_env_file(args.env_file)
    except EnvFileError as exc:
        _error(str(exc))
        return False
    return True


def _load_instance_env_file(args: argparse.Namespace) -> bool:
    """Load ``<home>/.env`` of a managed persistent instance; False when it cannot be.

    The home is resolved from ``--home``, the shell's ``QDASH_HOME``, or the default before the
    file is read, and is then kept in ``args.home``, so a ``QDASH_HOME`` in the file never
    moves the instance to another home than the one whose file was read.
    """
    from qdash.runtime.env_file import EnvFileError, load_instance_env_file

    if args.env_file or args.no_env_file or args.external or args.ephemeral or args.demo:
        return True
    home = _resolved_home(args)
    if home is None:
        return False
    try:
        loaded = load_instance_env_file(home)
    except EnvFileError as exc:
        _error(str(exc))
        return False
    if loaded is not None:
        args.home = str(home)
    return True


def _blank_option(args: argparse.Namespace) -> bool:
    """Report an empty ``--env-file`` or ``--home``, which would otherwise mean the default."""
    for flag, value in (("--env-file", args.env_file), ("--home", args.home)):
        if value is not None and not value.strip():
            _error(f"{flag} must not be empty")
            return True
    return False


def _resolved_home(args: argparse.Namespace) -> Path | None:
    """The instance home; None, with the error reported, when it cannot be expanded."""
    try:
        return _home(args)
    except RuntimeError as exc:  # an unknown ~user, or no home directory to expand ~ against
        source = "--home" if args.home else "QDASH_HOME or XDG_DATA_HOME"
        _error(f"the instance home cannot be resolved: {source} {exc}")
        return None


def _warn_sdk_config_conflicts(home: Path | None) -> None:
    from qdash.runtime.paths import sdk_config_conflicts

    for message in sdk_config_conflicts(home):
        _warn(message)


_LOCAL_ONLY_OPTIONS = (
    ("show_login", "--show-login"),
    ("ephemeral", "--ephemeral"),
    ("no_worker", "--no-worker"),
    ("home", "--home"),
    ("mongod_path", "--mongod-path"),
    ("caddy_path", "--caddy-path"),
    ("no_proxy", "--no-proxy"),
    ("no_mcp", "--no-mcp"),
    ("mcp_path", "--mcp-path"),
    ("mcp_port", "--mcp-port"),
    ("no_agent", "--no-agent"),
    ("agent_path", "--agent-path"),
    ("agent_port", "--agent-port"),
    ("mongo_port", "--mongo-port"),
    ("prefect_port", "--prefect-port"),
    ("ui_dev_port", "--ui-dev-port"),
    ("demo", "--demo"),
)


def _home(args: argparse.Namespace) -> Path:
    from qdash.runtime.paths import qdash_home

    return Path(args.home).expanduser().resolve() if args.home else qdash_home()


_REEXECED_VENV_ENV = "_QDASH_REEXECED_VENV"
"""The environment this command already moved to, so it never replaces itself twice."""


def _enter_instance_venv(args: argparse.Namespace, environ: dict[str, str]) -> None:
    """Replace this process with ``<home>/venv``'s Python, unless it already runs there.

    ``environ`` is the environment the command was given, before it read a settings file, so
    the new process resolves the same home and settings from the same arguments.

    The environment is checked and entered under the instance lock, so no installation can start
    in between. The operating system releases the lock when it replaces the process.

    Raises ``SupervisorError`` when the instance is locked, or when the environment is one that
    ``mise run lab`` did not finish installing. An environment without its record is the user's
    own and is run as it is.
    """
    from qdash.runtime.instance import InstanceLayout, InstanceLockedError, instance_lock

    reexeced = os.environ.pop(_REEXECED_VENV_ENV, None)
    layout = InstanceLayout(_home(args))
    if not (layout.venv_metadata_file.exists() or layout.venv_python.is_file()):
        return
    venv = layout.venv_dir.resolve()
    # sys.prefix, not sys.executable: every environment's python links to the same base Python.
    inside = Path(sys.prefix).resolve() == venv or reexeced == str(venv)
    try:
        with instance_lock(layout):
            _check_instance_venv(args, layout)
            if inside:
                return
            python = str(layout.venv_python)
            env = {**environ, "VIRTUAL_ENV": str(layout.venv_dir), _REEXECED_VENV_ENV: str(venv)}
            os.execve(python, [python, "-m", "qdash.runtime", *args.argv], env)  # noqa: S606 - the instance's own interpreter
    except InstanceLockedError as exc:
        msg = (
            f"the instance in {layout.home} is already running, or its Python environment is "
            "being updated; see `qdash server status`"
        )
        raise InstanceLockedError(msg) from exc


def _check_instance_venv(args: argparse.Namespace, layout: InstanceLayout) -> None:
    """Raise ``SupervisorError`` for a lab environment whose installation is incomplete."""
    from qdash.runtime.env_file import instance_env_file
    from qdash.runtime.instance import VENV_READY, SupervisorError, read_venv_metadata

    if not layout.venv_metadata_file.exists():
        return
    metadata = read_venv_metadata(layout)
    if layout.venv_python.is_file() and metadata.get("state") == VENV_READY:
        return
    selector = ["--name", args.name] if args.name else ["--home", str(layout.home)]
    if "backend" in metadata and not instance_env_file(layout.home).exists():
        # No settings file names the backend, so the command does.
        selector += ["--backend", metadata["backend"]]
    msg = (
        f"the Python environment {layout.venv_dir} is incomplete; repair it from a QDash "
        f"checkout with `mise run lab -- {shlex.join(selector)}`"
    )
    raise SupervisorError(msg)


def _server_options(args: argparse.Namespace) -> ServerOptions:
    """The options of ``qdash server start``; raise ``ServerOptionsError`` for a bad number."""
    from qdash.runtime.server import ServerOptions, parse_port, parse_workers

    return ServerOptions(
        host=args.host,
        port=None if args.port is None else parse_port("--port", args.port),
        workers=None if args.workers is None else parse_workers("--workers", args.workers),
        reload=args.reload,
        skip_migrations=args.skip_migrations,
        ui=args.ui,
        ui_dir=Path(args.ui_dir) if args.ui_dir else None,
        dev=args.dev,
        server=args.server,
        forwarded_allow_ips=args.forwarded_allow_ips,
        log_level=args.log_level,
    )


def _server_start(args: argparse.Namespace) -> int:
    from qdash.runtime.instance import SupervisorError
    from qdash.runtime.server import ServerOptionsError, start_server

    if _blank_option(args):
        return EXIT_USAGE
    if args.external:
        given = [flag for name, flag in _LOCAL_ONLY_OPTIONS if getattr(args, name)]
        if given:
            _error(f"{', '.join(given)} cannot be combined with --external")
            return EXIT_USAGE
    elif args.ephemeral and args.home:
        _error("--ephemeral uses a temporary home; it cannot be combined with --home")
        return EXIT_USAGE
    elif args.show_login and not (args.dev and args.ephemeral):
        _error("--show-login requires --dev --ephemeral")
        return EXIT_USAGE
    elif args.no_proxy and args.caddy_path:
        _error("--no-proxy starts no Caddy; it cannot be combined with --caddy-path")
        return EXIT_USAGE
    elif (args.no_mcp or args.no_proxy) and (
        args.mcp_path is not None or args.mcp_port is not None
    ):
        flag = "--no-mcp" if args.no_mcp else "--no-proxy"
        _error(f"{flag} starts no qdash-mcp; it cannot be combined with --mcp-path or --mcp-port")
        return EXIT_USAGE
    elif args.no_agent and (args.agent_path is not None or args.agent_port is not None):
        _error(
            "--no-agent starts no qdash-agent-runtime; it cannot be combined with --agent-path or "
            "--agent-port"
        )
        return EXIT_USAGE
    for flag, port in (
        ("--mongo-port", args.mongo_port),
        ("--prefect-port", args.prefect_port),
        ("--ui-dev-port", args.ui_dev_port),
        ("--mcp-port", args.mcp_port),
        ("--agent-port", args.agent_port),
    ):
        if port is not None and not 0 < port < 65536:
            _error(f"{flag} must be between 1 and 65535")
            return EXIT_USAGE

    environ = dict(os.environ)
    if not (_load_env_file(args) and _load_instance_env_file(args)):
        return EXIT_USAGE
    # Checked after --env-file, which may set QDASH_HOME, and before anything starts.
    if not (args.external or args.ephemeral):
        if _resolved_home(args) is None:
            return EXIT_USAGE
        try:
            _enter_instance_venv(args, environ)
        except SupervisorError as exc:
            _error(str(exc))
            return EXIT_FAILURE
        except OSError as exc:
            _error(f"cannot run the Python environment of the instance: {exc}")
            return EXIT_FAILURE
    try:
        options = _server_options(args)
    except ServerOptionsError as exc:
        _error(str(exc))
        return EXIT_USAGE
    _path_overrides(args)
    if not args.external:
        # An ephemeral demo uses a temporary home and drops QDASH_CONFIG_OVERRIDE_DIR.
        if not (args.ephemeral and args.demo):
            _warn_sdk_config_conflicts(None if args.ephemeral else _home(args))
        return _server_start_local(args, options)
    _warn_sdk_config_conflicts(None)
    if not args.no_banner:
        _print_external_banner(options)
    # Shows the migration progress; the API replaces this configuration when it starts.
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(levelname)s: %(message)s",
    )
    try:
        start_server(options)
    except ServerOptionsError as exc:
        _error(str(exc))
        return EXIT_USAGE
    return EXIT_OK


def _server_start_local(args: argparse.Namespace, options: ServerOptions) -> int:
    from qdash.runtime.console import make_console
    from qdash.runtime.local import LocalOptions, run_local_server
    from qdash.runtime.server import ServerOptionsError

    if args.demo:
        # Checked before anything starts, so a missing emulator leaves no MongoDB or Prefect.
        from qdash.runtime.bootstrap import demo_backend_problem

        problem = demo_backend_problem()
        if problem is not None:
            _error(problem)
            return EXIT_FAILURE
    local = LocalOptions(
        home=Path(args.home) if args.home else None,
        ephemeral=args.ephemeral,
        show_login=args.show_login,
        worker=not args.no_worker,
        mongod_path=args.mongod_path,
        mongo_port=args.mongo_port,
        prefect_port=args.prefect_port,
        demo=args.demo,
        ui_dev_port=args.ui_dev_port,
        proxy=not args.no_proxy,
        caddy_path=args.caddy_path,
        mcp=not args.no_mcp,
        mcp_path=args.mcp_path,
        mcp_port=args.mcp_port,
        agent=not args.no_agent,
        agent_path=args.agent_path,
        agent_port=args.agent_port,
    )
    try:
        return run_local_server(options, local, make_console(), version=qdash_version())
    except ServerOptionsError as exc:
        _error(str(exc))
        return EXIT_USAGE


def _print_external_banner(options: ServerOptions) -> None:
    from qdash.runtime.console import (
        MODE_EXTERNAL,
        Endpoint,
        InstanceSummary,
        make_console,
        print_banner,
        print_summary,
        redact,
    )
    from qdash.runtime.local import url_host
    from qdash.runtime.local_env import api_port_from_env
    from qdash.runtime.server import ServerOptionsError

    try:
        port = options.port or api_port_from_env() or 5715
    except ServerOptionsError:
        port = 5715  # the server itself reports the invalid API_PORT
    url = f"http://{url_host(options.host)}:{port}"
    mongo = f"{os.environ.get('MONGO_HOST', 'mongo')}:{os.environ.get('MONGO_PORT', '27017')}"
    # print_summary redacts every address too; these come from the environment and may embed
    # credentials, so they are redacted here as well.
    mongo = redact(mongo)
    prefect = redact(os.environ.get("PREFECT_API_URL", "")) or "(Prefect default)"
    console = make_console()
    print_banner(console, qdash_version(), MODE_EXTERNAL, dev=options.dev)
    endpoints = (
        Endpoint("API", f"{url}/api"),
        Endpoint("Web UI", f"{url} (when a built UI is available)"),
        Endpoint("Prefect (external)", prefect),
        Endpoint("MongoDB (external)", mongo),
    )
    print_summary(console, InstanceSummary(mode=MODE_EXTERNAL, endpoints=endpoints))


def _server_status(args: argparse.Namespace) -> int:
    from qdash.runtime.console import make_console
    from qdash.runtime.local import server_status

    return server_status(_home(args), make_console())


def _server_stop(args: argparse.Namespace) -> int:
    from qdash.runtime.console import make_console
    from qdash.runtime.local import server_stop

    return server_stop(_home(args), make_console(), timeout=args.timeout)


def _config_options(args: argparse.Namespace) -> ConfigOptions:
    from qdash.runtime.config_view import ConfigOptions

    return ConfigOptions(
        home=args.home,
        env_file=args.env_file,
        no_env_file=args.no_env_file,
        config_dir=args.config_dir,
        config_override_dir=args.config_override_dir,
        log_dir=args.log_dir,
        calib_data_dir=args.calib_data_dir,
        external=args.external,
        proxy=not args.no_proxy,
        mcp=not args.no_mcp,
        agent=not args.no_agent,
        ui=args.ui,
        ui_dir=args.ui_dir,
    )


def _config_usage_error(args: argparse.Namespace) -> bool:
    if _blank_option(args):
        return True
    if args.external and args.no_proxy:
        _error("--no-proxy cannot be combined with --external")
        return True
    if args.external and args.no_mcp:
        _error("--no-mcp cannot be combined with --external")
        return True
    if args.external and args.no_agent:
        _error("--no-agent cannot be combined with --external")
        return True
    if not args.external and (args.ui is not None or args.ui_dir is not None):
        _error("--ui, --no-ui, and --ui-dir need --external")
        return True
    return False


def _server_config_view(args: argparse.Namespace) -> int:
    from qdash.runtime.config_cli import run_view

    if _config_usage_error(args):
        return EXIT_USAGE
    return run_view(_config_options(args), show_sources=args.show_sources, as_json=args.json)


def _server_config_validate(args: argparse.Namespace) -> int:
    from qdash.runtime.config_cli import run_validate

    if _config_usage_error(args):
        return EXIT_USAGE
    return run_validate(_config_options(args), as_json=args.json)


def _server_init(args: argparse.Namespace) -> int:
    from qdash.runtime.init_cli import InitOptions, run_init

    interactive = not args.non_interactive and sys.stdin.isatty()
    return run_init(
        InitOptions(
            home=args.home,
            env_file=args.env_file,
            port=args.port,
            backend=args.backend,
            env=args.env,
            client_url=args.client_url,
            force=args.force,
            interactive=interactive,
            instance_name=args.name,
        )
    )


def _add_home(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--home", metavar="DIR", help="instance home (default: $QDASH_HOME or $XDG_DATA_HOME/qdash)"
    )
    group.add_argument("--name", help="select a persistent instance by name")


def _server_list(args: argparse.Namespace) -> int:
    from qdash.runtime.named_instances import list_instances

    return list_instances(include_all=args.all)


def _add_init_parser(server_actions: argparse._SubParsersAction[Any]) -> None:
    summary = "create the home and settings file of a local instance, without starting it"
    init = server_actions.add_parser(
        "init",
        help=summary,
        description=(
            f"{summary[0].upper()}{summary[1:]}: <home>/config.d/, <home>/config.d/plugins/, "
            "and a <home>/.env, which `qdash server start` reads. Existing files are kept "
            "unless --force. On a terminal it asks for the values not given as options."
        ),
    )
    _add_home(init)
    init.add_argument(
        "--env-file", metavar="PATH", help="settings file to write (default: <home>/.env)"
    )
    init.add_argument("--port", help="port browsers open; sets QDASH_PORT (default: 5714)")
    init.add_argument(
        "--backend",
        help=(
            "default backend; sets DEFAULT_BACKEND (default: qubex_emulator). qubex also "
            "writes a commented config.d/plugins/qubex.yaml"
        ),
    )
    init.add_argument("--env", help="environment badge; sets ENV (default: local)")
    init.add_argument(
        "--client-url",
        metavar="URL",
        help="browser-facing URL behind a proxy or tunnel; sets CLIENT_URL (default: unset)",
    )
    init.add_argument("--force", action="store_true", help="replace files that already exist")
    init.add_argument(
        "--non-interactive",
        "-y",
        action="store_true",
        help="never ask; use the defaults for values not given (always so without a terminal)",
    )
    init.set_defaults(handler=_server_init)


def _worker_start(args: argparse.Namespace) -> int:
    from qdash.runtime.worker import WorkerOptions, start_worker

    if not _load_env_file(args):
        return EXIT_USAGE
    _path_overrides(args)
    _warn_sdk_config_conflicts(None)
    start_worker(WorkerOptions(pool=args.pool, role=args.role, backend_only=args.backend_only))
    return EXIT_OK


def _add_path_options(parser: argparse.ArgumentParser, *, instance_env_file: bool = False) -> None:
    """The directory options and ``--env-file``; ``instance_env_file`` adds ``--no-env-file``."""
    parser.add_argument(
        "--config-dir",
        metavar="DIR",
        help="QDash configuration directory; sets QDASH_CONFIG_DIR",
    )
    parser.add_argument(
        "--log-dir", metavar="DIR", help="directory for log files; sets QDASH_LOG_DIR"
    )
    parser.add_argument(
        "--calib-data-dir",
        metavar="DIR",
        help="calibration data directory; sets CALIB_DATA_PATH",
    )
    parser.add_argument(
        "--config-override-dir",
        metavar="DIR",
        help=(
            "site configuration overrides merged over the configuration directory; sets "
            "QDASH_CONFIG_OVERRIDE_DIR (default for a local instance: <home>/config.d)"
        ),
    )
    env_files = parser.add_mutually_exclusive_group() if instance_env_file else parser
    if instance_env_file:
        env_file_help = (
            "read environment variables from this dotenv file instead of <home>/.env; "
            "variables already set win, and the .env of the current directory is never read "
            "unless it is the home"
        )
    else:
        env_file_help = (
            "read environment variables from this dotenv file; variables already set win, "
            "and no .env file is ever read without this option"
        )
    env_files.add_argument("--env-file", metavar="PATH", help=env_file_help)
    if instance_env_file:
        env_files.add_argument(
            "--no-env-file",
            action="store_true",
            help=(
                "read no settings file; without --env-file, a managed persistent instance "
                "reads <home>/.env when it exists (never with --external, --ephemeral, "
                "or --demo)"
            ),
        )


def _add_config_parser(server_actions: argparse._SubParsersAction[Any]) -> None:
    summary = "show or check the configuration a QDash server would run with"
    config = server_actions.add_parser(
        "config",
        help=summary,
        description=(
            f"{summary[0].upper()}{summary[1:]}. Nothing is started, contacted, or written, "
            "and secrets are shown as ***. `qdash config` is the SDK's client configuration."
        ),
    )
    config_actions = config.add_subparsers(dest="config_action", required=True, metavar="<action>")
    for action, handler, help_text in (
        (
            "view",
            _server_config_view,
            "show the effective paths, URLs, services, ports, and worker defaults",
        ),
        (
            "validate",
            _server_config_validate,
            "check the configuration; exit 1 on an error, 0 with warnings only",
        ),
    ):
        parser_ = config_actions.add_parser(action, help=help_text, description=help_text)
        _add_home(parser_)
        parser_.add_argument(
            "--external",
            action="store_true",
            help=(
                "evaluate as `qdash server start --external` or a container: the environment "
                "as it is, without a managed instance's MongoDB, Prefect, and directories"
            ),
        )
        parser_.add_argument(
            "--no-proxy",
            action="store_true",
            help="evaluate as `qdash server start --no-proxy`: no Caddy, so no /prefect or /mcp",
        )
        parser_.add_argument(
            "--no-mcp",
            action="store_true",
            help="evaluate as `qdash server start --no-mcp`: no managed remote MCP server",
        )
        parser_.add_argument(
            "--no-agent",
            action="store_true",
            help="evaluate as `qdash server start --no-agent`: no managed Agent Runtime",
        )
        parser_.add_argument(
            "--ui",
            action=argparse.BooleanOptionalAction,
            default=None,
            help=(
                "with --external, evaluate as `qdash server start` with the same option; use "
                "--no-ui for an API that another proxy serves, such as a container"
            ),
        )
        parser_.add_argument(
            "--ui-dir",
            metavar="DIR",
            help="with --external, evaluate as `qdash server start` with the same option",
        )
        _add_path_options(parser_, instance_env_file=True)
        if action == "view":
            parser_.add_argument(
                "--show-sources",
                action="store_true",
                help="show where each value comes from: cli, env, env-file, instance-default, "
                "or default",
            )
        parser_.add_argument("--json", action="store_true", help="print machine-readable JSON")
        parser_.set_defaults(handler=handler)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="Run and manage a QDash installation.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    server = commands.add_parser("server", help="run the QDash API server")
    server_actions = server.add_subparsers(dest="action", required=True, metavar="<action>")
    server_start = server_actions.add_parser(
        "start",
        help="run QDash locally: MongoDB, Prefect, migrations, API/UI, Caddy, and the worker",
        description=(
            "Run a managed local QDash instance: the official mongod, a Prefect server on "
            "SQLite, the database migrations, the API, the Agent Runtime for the AI features "
            "once a model credential such as OPENAI_API_KEY is set, the remote MCP server, the "
            "worker, and Caddy, which serves the web UI at /, the API at /api, Prefect at /prefect, and the "
            "remote MCP endpoint at /mcp on one port. Ctrl-C "
            "stops them in reverse order. --external instead serves only the API and UI "
            "against an existing MongoDB and Prefect. Relative directories are resolved "
            "against the current directory."
        ),
    )
    server_start.add_argument(
        "--show-login",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "show the generated admin login on a terminal for a loopback --dev --ephemeral server; "
            "by default a terminal shows it once, on the start that creates it, and "
            "--no-show-login hides it"
        ),
    )
    mode = server_start.add_mutually_exclusive_group()
    mode.add_argument(
        "--ephemeral",
        action="store_true",
        help="run in a temporary home that is deleted on exit, on free ports by default",
    )
    mode.add_argument(
        "--external",
        action="store_true",
        help=(
            "serve only the API and UI against the MongoDB and Prefect set in the "
            "environment; start or stop neither"
        ),
    )
    server_start.add_argument(
        "--no-worker", action="store_true", help="do not start the QDash worker"
    )
    server_start.add_argument(
        "--demo",
        action="store_true",
        help=(
            "set up the demo-16q chip on the qubex_emulator simulator (never hardware; needs "
            "qdash-app[emulator]) and make it the default backend; existing chips and "
            "results are kept"
        ),
    )
    _add_home(server_start)
    server_start.add_argument(
        "--mongod-path",
        metavar="PATH",
        help="mongod to run instead of the pinned download (default: $QDASH_MONGOD_PATH)",
    )
    server_start.add_argument(
        "--caddy-path",
        metavar="PATH",
        help="caddy to run instead of the pinned download (default: $QDASH_CADDY_PATH)",
    )
    server_start.add_argument(
        "--no-proxy",
        action="store_true",
        help=(
            "start no Caddy: the API serves the web UI itself, Prefect is reachable only on "
            "its own loopback port, without a sign-in, and /mcp is not served"
        ),
    )
    server_start.add_argument(
        "--mcp-path",
        metavar="PATH",
        help=(
            "qdash-mcp to run for /mcp instead of the binary of this QDash release (default: "
            "$QDASH_MCP_PATH)"
        ),
    )
    server_start.add_argument(
        "--no-mcp",
        action="store_true",
        help=(
            "start no qdash-mcp, and do not serve /mcp with the managed Agent Runtime; only the "
            "server $QDASH_MCP_URL or $PI_AGENT_RUNTIME_URL names then serves it"
        ),
    )
    server_start.add_argument(
        "--mcp-port", type=int, help="loopback port of qdash-mcp (default: a free port)"
    )
    server_start.add_argument(
        "--agent-path",
        metavar="PATH",
        help=(
            "qdash-agent-runtime to run for the AI features instead of the binary of this QDash "
            "release, also without a model credential (default: $QDASH_AGENT_RUNTIME_PATH)"
        ),
    )
    server_start.add_argument(
        "--no-agent",
        action="store_true",
        help=(
            "start no qdash-agent-runtime, even when a model credential is set; an Agent Runtime "
            "that $PI_AGENT_RUNTIME_URL names is still used"
        ),
    )
    server_start.add_argument(
        "--agent-port",
        type=int,
        help="loopback port of qdash-agent-runtime (default: a free port)",
    )
    server_start.add_argument(
        "--mongo-port", type=int, help="local MongoDB port (default: 27018; free with --ephemeral)"
    )
    server_start.add_argument(
        "--prefect-port",
        type=int,
        help="local Prefect server port (default: 4200; free with --ephemeral)",
    )
    server_start.add_argument(
        "--ui-dev-port",
        type=int,
        help=(
            "port of the Vite dev server --dev runs in a source checkout (default: "
            "$UI_DEV_PORT or 5713; free with --ephemeral)"
        ),
    )
    server_start.add_argument("--no-banner", action="store_true", help=argparse.SUPPRESS)
    server_start.add_argument(
        "--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)"
    )
    server_start.add_argument(
        "--port",
        help=(
            "port browsers open: the web UI, /api, /prefect, and /mcp (default: $QDASH_PORT, else "
            "the legacy $API_PORT, else 5714; free with --ephemeral; with --external, the "
            "port the API binds, $API_PORT or 5715)"
        ),
    )
    server_start.add_argument(
        "--workers",
        help="number of server processes (default: 1; with --server gunicorn, $API_WORKERS or 4)",
    )
    server_start.add_argument(
        "--server",
        choices=SERVERS,
        default="uvicorn",
        help=(
            "server that runs the API (default: uvicorn); gunicorn, which the API image uses, "
            "needs --external and serves no web UI"
        ),
    )
    server_start.add_argument(
        "--forwarded-allow-ips",
        metavar="IPS",
        help=(
            "comma-separated proxies whose X-Forwarded headers the API trusts, or * for all; "
            "needs --external (default: $FORWARDED_ALLOW_IPS or loopback)"
        ),
    )
    server_start.add_argument(
        "--log-level",
        metavar="LEVEL",
        help="log level of gunicorn itself; needs --server gunicorn (default: info)",
    )
    server_start.add_argument(
        "--reload",
        action="store_true",
        help="restart when the QDash sources change (development only)",
    )
    server_start.add_argument(
        "--dev",
        action="store_true",
        help=(
            "development mode: reload the API on source and YAML edits, restart the local worker "
            "when idle after worker changes, and run the checkout's Vite dev server with hot "
            "reload (needs Bun; --no-ui skips it)"
        ),
    )
    server_start.add_argument(
        "--skip-migrations",
        action="store_true",
        help="start without applying pending database migrations",
    )
    server_start.add_argument(
        "--ui",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "serve the built web UI at / and the API at /api (default: when --ui-dir is given, "
            "a built UI is bundled, or a source checkout has ui/dist); --no-ui serves the API "
            "alone"
        ),
    )
    server_start.add_argument(
        "--ui-dir",
        metavar="DIR",
        help="built web UI directory to serve, such as ui/dist, instead of the bundled one",
    )
    _add_path_options(server_start, instance_env_file=True)
    server_start.set_defaults(handler=_server_start)

    _add_init_parser(server_actions)
    server_list = server_actions.add_parser(
        "list", help="list named server instances and their saved ports"
    )
    server_list.add_argument(
        "--all", action="store_true", help="include Lab instances created by mise run lab"
    )
    server_list.set_defaults(handler=_server_list)

    for action, handler, summary in (
        ("status", _server_status, "show the services, ports, and paths of the local instance"),
        ("stop", _server_stop, "stop the local instance in reverse order"),
    ):
        parser_ = server_actions.add_parser(action, help=summary, description=summary)
        _add_home(parser_)
        if action == "stop":
            parser_.add_argument(
                "--timeout",
                type=float,
                default=60.0,
                help="seconds to wait for a graceful stop (default: 60)",
            )
        parser_.set_defaults(handler=handler)

    _add_config_parser(server_actions)

    worker = commands.add_parser("worker", help="run the QDash Prefect worker")
    worker_actions = worker.add_subparsers(dest="action", required=True, metavar="<action>")
    worker_start = worker_actions.add_parser(
        "start",
        help="set up the work pool and system flows, then start the worker",
        description=(
            "Create the work pool, register the system flows, then start the Prefect worker. "
            "Relative directories are resolved against the current directory."
        ),
    )
    worker_start.add_argument(
        "--pool", help="work pool to serve (default: $QDASH_WORK_POOL or user-flows-pool)"
    )
    worker_start.add_argument(
        "--role",
        choices=WORKER_ROLES,
        help="worker role (default: $QDASH_WORKER_ROLE or default)",
    )
    worker_start.add_argument(
        "--backend-only",
        action="store_true",
        help="same as --role backend: serve one backend's work pool",
    )
    _add_path_options(worker_start)
    worker_start.set_defaults(handler=_worker_start)

    commands.add_parser("plugin", help="inspect and manage QDash plugins", add_help=False)
    version_parser = commands.add_parser(
        "version", help="show the QDash and Python versions and the installed plugins"
    )
    version_parser.set_defaults(handler=_version)

    # Listed for --help only: main() hands every "config" command line to qdash-sdk.
    commands.add_parser(
        "config", help="manage the QDash SDK config file (qdash config init)", add_help=False
    )
    return parser


def _sdk_main(argv: list[str]) -> int:
    from qdash.sdk._cli import main as sdk_main

    return sdk_main(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``qdash``; return the exit status (0 success, 1 failure, 2 usage error)."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["plugin"]:
        from qdash.runtime.plugin_cli import main as plugin_main

        return plugin_main(arguments[1:])
    if arguments[:1] == ["config"]:
        return _sdk_main(arguments)
    args = _parser().parse_args(arguments)
    args.argv = arguments
    if "name" in args and args.name is not None:
        from qdash.runtime.named_instances import named_home, suggest_port

        try:
            home = named_home(args.name)
            args.home = str(home)
            if args.action == "init" and args.port is None and not (home / ".env").exists():
                args.port = str(suggest_port())
        except (OSError, ValueError, RuntimeError) as exc:
            _error(str(exc))
            return EXIT_USAGE
    handler = cast("Callable[[argparse.Namespace], int]", args.handler)
    return handler(args)


def entrypoint() -> None:
    """The console script: exit with :func:`main`'s status."""
    try:
        status = main()
    except KeyboardInterrupt:
        status = EXIT_INTERRUPTED
    sys.exit(status)
