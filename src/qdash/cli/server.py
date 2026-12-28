"""``qdash server``: run, set up, inspect, and stop a QDash server.

- ``qdash server start`` runs a managed local instance: the official ``mongod``, a Prefect
  server on SQLite, the database migrations, the API, the Agent Runtime for the AI features
  once a model credential is set (``--no-agent`` leaves it out), the remote MCP server
  (``--no-mcp`` leaves it out), Caddy in front of the web UI, the API, Prefect, and ``/mcp`` (``--no-proxy``
  leaves it out), and the worker, stopped in reverse order on
  Ctrl-C (``qdash.runtime.local.runner``). ``--ephemeral`` runs it in a temporary home deleted on
  exit; ``--external`` serves only the API and UI against the MongoDB and Prefect the
  environment names, and starts or stops neither; the API image runs it with
  ``--server gunicorn``. A managed instance creates a local admin on its first start
  (``qdash.runtime.bootstrap``); ``--demo`` adds a chip on the ``qubex_emulator`` simulator, and
  ``--dev`` reloads on source changes and, in a source checkout, runs the Vite dev server of
  the web UI.
- ``qdash server init`` scaffolds the home and settings file of a managed instance, without
  starting anything (``qdash.cli.init``).
- ``qdash server status`` and ``qdash server stop`` show and stop the managed instance.
- ``qdash server exec``, ``logs``, and ``dev-token``, and ``start --detach``, serve scripts and
  agents (``qdash.cli.server_tools``).
- ``qdash server config view`` and ``qdash server config validate`` show and check the
  configuration a server would run with, without starting anything
  (``qdash.cli.config``).

``qdash server start`` of a managed persistent instance and ``qdash server config view`` and
``validate`` read ``<home>/.env`` when it exists, unless ``--env-file`` names another file or
``--no-env-file`` is given; the ``.env`` of the current directory is never read unless that
directory is the home.

``qdash server start`` of a managed persistent instance runs in ``<home>/venv`` when that
environment exists, whichever Python started the command.

Each handler imports the runtime only when it runs, so building the parser stays fast.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.cli.main import (
    EXIT_FAILURE,
    EXIT_OK,
    EXIT_USAGE,
    _add_path_options,
    _error,
    _load_env_file,
    _path_overrides,
    _warn_sdk_config_conflicts,
    _write,
)
from qdash.runtime.version import qdash_version

if TYPE_CHECKING:
    from qdash.runtime.config_view import ConfigOptions
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.server import ServerOptions

SERVERS = ("uvicorn", "gunicorn")
"""The ``ServerName`` values of ``qdash.runtime.server``, repeated so ``--help`` does not import it."""

START_TIMEOUT = 900.0
"""Long enough for the first start, which downloads MongoDB and Caddy."""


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
    ("demo_seeded", "--demo-seeded"),
    ("detach", "--detach"),
    ("json", "--json"),
    ("ready_file", "--ready-file"),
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
            os.execve(python, [python, "-m", "qdash.cli", *args.argv], env)  # noqa: S606 - the instance's own interpreter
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


def _start_usage_error(args: argparse.Namespace) -> bool:
    """Report options of ``server start`` that contradict each other or are out of range."""
    if _blank_option(args):
        return True
    if args.external:
        given = [flag for name, flag in _LOCAL_ONLY_OPTIONS if getattr(args, name)]
        if given:
            _error(f"{', '.join(given)} cannot be combined with --external")
            return True
    elif args.ephemeral and args.home:
        _error("--ephemeral uses a temporary home; it cannot be combined with --home")
        return True
    elif args.show_login and not (args.dev and args.ephemeral):
        _error("--show-login requires --dev --ephemeral")
        return True
    elif args.no_proxy and args.caddy_path:
        _error("--no-proxy starts no Caddy; it cannot be combined with --caddy-path")
        return True
    elif (args.no_mcp or args.no_proxy) and (
        args.mcp_path is not None or args.mcp_port is not None
    ):
        flag = "--no-mcp" if args.no_mcp else "--no-proxy"
        _error(f"{flag} starts no qdash-mcp; it cannot be combined with --mcp-path or --mcp-port")
        return True
    elif args.no_agent and (args.agent_path is not None or args.agent_port is not None):
        _error(
            "--no-agent starts no qdash-agent-runtime; it cannot be combined with --agent-path or "
            "--agent-port"
        )
        return True
    for flag, port in (
        ("--mongo-port", args.mongo_port),
        ("--prefect-port", args.prefect_port),
        ("--ui-dev-port", args.ui_dev_port),
        ("--mcp-port", args.mcp_port),
        ("--agent-port", args.agent_port),
    ):
        if port is not None and not 0 < port < 65536:
            _error(f"{flag} must be between 1 and 65535")
            return True
    if not args.start_timeout > 0:
        _error("--start-timeout must be greater than 0")
        return True
    return False


def _server_start(args: argparse.Namespace) -> int:
    from qdash.runtime.instance import HANDOFF_ENV, SupervisorError
    from qdash.runtime.server import ServerOptionsError, start_server

    if _start_usage_error(args):
        return EXIT_USAGE
    args.demo = args.demo or args.demo_seeded
    # Set only in the background process of --detach and `server exec`.
    args.handoff = os.environ.pop(HANDOFF_ENV, None)
    if args.detach and args.handoff is None:
        from qdash.cli.server_tools import start_detached

        return start_detached(args)

    environ = dict(os.environ)
    if args.handoff is not None:
        environ[HANDOFF_ENV] = args.handoff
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
    from qdash.runtime.local.runner import LocalOptions, run_local_server
    from qdash.runtime.server import ServerOptionsError

    if args.demo:
        # Checked before anything starts, so a missing emulator leaves no MongoDB or Prefect.
        from qdash.runtime.bootstrap import demo_backend_problem

        problem = demo_backend_problem()
        if problem is not None:
            _error(problem)
            return EXIT_FAILURE
    ready_file = Path(args.ready_file).absolute() if args.ready_file else None
    if ready_file is not None and (ready_file.is_dir() or not ready_file.parent.is_dir()):
        _error(f"--ready-file must name a file in an existing directory, not {ready_file}")
        return EXIT_USAGE
    # The process that waits on the handoff prints the JSON of a detached start.
    ready_json = args.json and args.handoff is None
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
        demo_seeded=args.demo_seeded,
        ready_file=ready_file,
        ready_json=ready_json,
        handoff=Path(args.handoff) if args.handoff else None,
    )
    console = make_console(sys.stderr) if ready_json else make_console()
    try:
        return run_local_server(options, local, console, version=qdash_version())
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
    from qdash.runtime.local.env import api_port_from_env
    from qdash.runtime.local.ports import url_host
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
    if args.json:
        from qdash.runtime.local.report import status_report

        report, status = status_report(_home(args))
        _write(json.dumps(report, indent=2))
        return status
    from qdash.runtime.console import make_console
    from qdash.runtime.local.runner import server_status

    return server_status(_home(args), make_console())


def _server_stop(args: argparse.Namespace) -> int:
    from qdash.runtime.console import make_console
    from qdash.runtime.local.runner import server_stop

    return server_stop(_home(args), make_console(), timeout=args.timeout)


def _server_exec(args: argparse.Namespace) -> int:
    from qdash.cli.server_tools import exec_with_server

    if not args.exec_command:
        _error("give the command after --, such as `qdash server exec --dev -- pytest`")
        return EXIT_USAGE
    if _start_usage_error(args):
        return EXIT_USAGE
    args.start_options = args.argv[2:]
    return exec_with_server(args)


def _server_logs(args: argparse.Namespace) -> int:
    from qdash.cli.server_tools import show_logs

    if args.tail < 0:
        _error("--tail must be 0 or more")
        return EXIT_USAGE
    home = _resolved_home(args)
    return EXIT_USAGE if home is None else show_logs(home, args)


def _server_dev_token(args: argparse.Namespace) -> int:
    from qdash.cli.server_tools import show_dev_token

    home = _resolved_home(args)
    return EXIT_USAGE if home is None else show_dev_token(home, args)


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
    from qdash.cli.config import run_view

    if _config_usage_error(args):
        return EXIT_USAGE
    return run_view(_config_options(args), show_sources=args.show_sources, as_json=args.json)


def _server_config_validate(args: argparse.Namespace) -> int:
    from qdash.cli.config import run_validate

    if _config_usage_error(args):
        return EXIT_USAGE
    return run_validate(_config_options(args), as_json=args.json)


def _server_init(args: argparse.Namespace) -> int:
    from qdash.cli.init import InitOptions, run_init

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


def _add_exec_parser(server_actions: argparse._SubParsersAction[Any]) -> None:
    exec_ = server_actions.add_parser(
        "exec",
        help="run a command against a local instance that is stopped afterwards",
        usage="qdash server exec [options of server start] -- <command> [argument ...]",
        description=(
            "Start a local instance, run the command once every service is ready, then stop the "
            "instance and exit with the status of the command. The instance is --ephemeral "
            "unless --home or --name is given. The command gets QDASH_URL, QDASH_API_URL, "
            "QDASH_HOME, QDASH_LOGS_DIR, and QDASH_CREDENTIALS_FILE."
        ),
        # The options are passed on to `server start`, which may read an abbreviation differently.
        allow_abbrev=False,
    )
    _add_local_start_options(exec_, exec_.add_mutually_exclusive_group())
    exec_.set_defaults(handler=_server_exec, external=False, show_login=None)


def _add_logs_parser(server_actions: argparse._SubParsersAction[Any]) -> None:
    summary = "show the end of the service logs of a local instance"
    logs = server_actions.add_parser("logs", help=summary, description=summary)
    _add_home(logs)
    logs.add_argument(
        "--service",
        action="append",
        metavar="NAME",
        help="only this log, by a name --list shows; repeat it for more (default: every log)",
    )
    logs.add_argument(
        "--tail", type=int, default=100, metavar="N", help="lines per log (default: 100)"
    )
    logs.add_argument("--list", action="store_true", help="list the logs instead of printing them")
    logs.add_argument("--json", action="store_true", help="print machine-readable JSON")
    logs.set_defaults(handler=_server_logs)


def _add_dev_token_parser(server_actions: argparse._SubParsersAction[Any]) -> None:
    summary = "print the API token of the generated admin of a disposable development instance"
    token = server_actions.add_parser(
        "dev-token",
        help=summary,
        description=(
            f"{summary[0].upper()}{summary[1:]}. Only a running `--dev --ephemeral` instance "
            "bound to loopback is accepted."
        ),
    )
    token.add_argument(
        "--home", metavar="DIR", help="instance home (default: $QDASH_HOME, as `exec` sets it)"
    )
    token.add_argument(
        "--json",
        action="store_true",
        help="print the token with the username, the default project, and the URLs as JSON",
    )
    token.set_defaults(handler=_server_dev_token)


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


def _add_local_start_options(
    parser: argparse.ArgumentParser, mode: argparse._MutuallyExclusiveGroup
) -> None:
    """The options ``server start`` and ``server exec`` share; ``mode`` gets ``--ephemeral``."""
    mode.add_argument(
        "--ephemeral",
        action="store_true",
        help="run in a temporary home that is deleted on exit, on free ports by default",
    )
    parser.add_argument("--no-worker", action="store_true", help="do not start the QDash worker")
    parser.add_argument(
        "--demo",
        action="store_true",
        help=(
            "set up the demo-16q chip on the qubex_emulator simulator (never hardware; needs "
            "qdash-app[emulator]) and make it the default backend; existing chips and "
            "results are kept"
        ),
    )
    parser.add_argument(
        "--demo-seeded",
        action="store_true",
        help=(
            "--demo with made-up metrics, executions, and task results on the demo chip, for "
            "working on the pages that show them; nothing is added to a chip with executions"
        ),
    )
    _add_home(parser)
    parser.add_argument(
        "--mongod-path",
        metavar="PATH",
        help="mongod to run instead of the pinned download (default: $QDASH_MONGOD_PATH)",
    )
    parser.add_argument(
        "--caddy-path",
        metavar="PATH",
        help="caddy to run instead of the pinned download (default: $QDASH_CADDY_PATH)",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help=(
            "start no Caddy: the API serves the web UI itself, Prefect is reachable only on "
            "its own loopback port, without a sign-in, and /mcp is not served"
        ),
    )
    parser.add_argument(
        "--mcp-path",
        metavar="PATH",
        help=(
            "qdash-mcp to run for /mcp instead of the binary of this QDash release (default: "
            "$QDASH_MCP_PATH)"
        ),
    )
    parser.add_argument(
        "--no-mcp",
        action="store_true",
        help=(
            "start no qdash-mcp, and do not serve /mcp with the managed Agent Runtime; only the "
            "server $QDASH_MCP_URL or $PI_AGENT_RUNTIME_URL names then serves it"
        ),
    )
    parser.add_argument(
        "--mcp-port", type=int, help="loopback port of qdash-mcp (default: a free port)"
    )
    parser.add_argument(
        "--agent-path",
        metavar="PATH",
        help=(
            "qdash-agent-runtime to run for the AI features instead of the binary of this QDash "
            "release, also without a model credential (default: $QDASH_AGENT_RUNTIME_PATH)"
        ),
    )
    parser.add_argument(
        "--no-agent",
        action="store_true",
        help=(
            "start no qdash-agent-runtime, even when a model credential is set; an Agent Runtime "
            "that $PI_AGENT_RUNTIME_URL names is still used"
        ),
    )
    parser.add_argument(
        "--agent-port",
        type=int,
        help="loopback port of qdash-agent-runtime (default: a free port)",
    )
    parser.add_argument(
        "--mongo-port", type=int, help="local MongoDB port (default: 27018; free with --ephemeral)"
    )
    parser.add_argument(
        "--prefect-port",
        type=int,
        help="local Prefect server port (default: 4200; free with --ephemeral)",
    )
    parser.add_argument(
        "--ui-dev-port",
        type=int,
        help=(
            "port of the Vite dev server --dev runs in a source checkout (default: "
            "$UI_DEV_PORT or 5713; free with --ephemeral)"
        ),
    )
    parser.add_argument("--no-banner", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)"
    )
    parser.add_argument(
        "--port",
        help=(
            "port browsers open: the web UI, /api, /prefect, and /mcp (default: $QDASH_PORT, else "
            "the legacy $API_PORT, else 5714; free with --ephemeral; with --external, the "
            "port the API binds, $API_PORT or 5715)"
        ),
    )
    parser.add_argument(
        "--workers",
        help="number of server processes (default: 1; with --server gunicorn, $API_WORKERS or 4)",
    )
    parser.add_argument(
        "--server",
        choices=SERVERS,
        default="uvicorn",
        help=(
            "server that runs the API (default: uvicorn); gunicorn, which the API image uses, "
            "needs --external and serves no web UI"
        ),
    )
    parser.add_argument(
        "--forwarded-allow-ips",
        metavar="IPS",
        help=(
            "comma-separated proxies whose X-Forwarded headers the API trusts, or * for all; "
            "needs --external (default: $FORWARDED_ALLOW_IPS or loopback)"
        ),
    )
    parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        help=(
            "log level of gunicorn itself; needs --server gunicorn "
            "(default: $API_LOG_LEVEL or info)"
        ),
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="restart when the QDash sources change (development only)",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help=(
            "development mode: reload the API on source and YAML edits, restart the local worker "
            "when idle after worker changes, and run the checkout's Vite dev server with hot "
            "reload (needs Bun; --no-ui skips it)"
        ),
    )
    parser.add_argument(
        "--skip-migrations",
        action="store_true",
        help="start without applying pending database migrations",
    )
    parser.add_argument(
        "--ui",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "serve the built web UI at / and the API at /api (default: when --ui-dir is given, "
            "a built UI is bundled, or a source checkout has ui/dist); --no-ui serves the API "
            "alone"
        ),
    )
    parser.add_argument(
        "--ui-dir",
        metavar="DIR",
        help="built web UI directory to serve, such as ui/dist, instead of the bundled one",
    )
    parser.add_argument(
        "--start-timeout",
        type=float,
        metavar="SECONDS",
        default=START_TIMEOUT,
        help=(
            "how long --detach and `qdash server exec` wait until every service is ready "
            f"(default: {START_TIMEOUT:g})"
        ),
    )
    _add_path_options(parser, instance_env_file=True)


def add_server_parser(commands: argparse._SubParsersAction[Any]) -> None:
    """Add ``qdash server`` and its actions to the root parser."""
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
        "--external",
        action="store_true",
        help=(
            "serve only the API and UI against the MongoDB and Prefect set in the "
            "environment; start or stop neither"
        ),
    )
    server_start.add_argument(
        "--detach",
        action="store_true",
        help=(
            "run in the background: return once every service is ready, or exit 1 when the "
            "start fails; stop it with `qdash server stop`"
        ),
    )
    server_start.add_argument(
        "--json",
        action="store_true",
        help=(
            "once ready, print one JSON object with the URLs, ports, and paths on stdout, and "
            "everything else on stderr; it never holds a credential"
        ),
    )
    server_start.add_argument(
        "--ready-file",
        metavar="PATH",
        help="once ready, write the object of --json to this file, in one step",
    )
    _add_local_start_options(server_start, mode)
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
        else:
            parser_.add_argument("--json", action="store_true", help="print machine-readable JSON")
        parser_.set_defaults(handler=handler)

    _add_exec_parser(server_actions)
    _add_logs_parser(server_actions)
    _add_dev_token_parser(server_actions)
    _add_config_parser(server_actions)
