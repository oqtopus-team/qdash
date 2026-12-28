"""The ``qdash`` command: run the QDash server and worker from an installed package.

- ``qdash server ...`` runs, sets up, inspects, and stops a QDash server (``qdash.cli.server``).
- ``qdash worker start`` sets up and starts the Prefect worker.
- ``qdash plugin`` inspects and manages plugins in this Python environment.
- ``qdash version`` prints the QDash and Python versions and the installed plugins.
- ``qdash config ...`` is the qdash-sdk command (``qdash config init``), run unchanged.

``qdash server start`` and ``qdash worker start`` read no ``.env`` file unless ``--env-file``
names one (``qdash.runtime.env_file``), whose variables rank below the environment's own. Only a
managed persistent instance also reads ``<home>/.env`` (``qdash.cli.server``).

``python -m qdash.cli`` runs the same command. Each command imports the server, the
worker, or the SDK only when it runs, so ``qdash --help`` and ``qdash version`` start fast and
never touch the database, the API, or the workflow engine.
"""

from __future__ import annotations

import argparse
import platform
import sys
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, cast

from qdash.runtime.version import DISTRIBUTION, qdash_version

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

__all__ = ["DISTRIBUTION", "entrypoint", "main", "qdash_version"]

PROG = "qdash"
PLUGIN_ENTRY_POINT_GROUP = "qdash.plugins"
"""The entry point group of QDash plugins, as in ``qdash.common.plugins.registry``."""

WORKER_ROLES = ("default", "backend")
"""The roles of ``qdash.workflow.start_worker``, repeated so ``--help`` imports no workflow code."""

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


def _warn_sdk_config_conflicts(home: Path | None) -> None:
    from qdash.runtime.paths import sdk_config_conflicts

    for message in sdk_config_conflicts(home):
        _warn(message)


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


def _parser() -> argparse.ArgumentParser:
    # Imported here because qdash.cli.server uses the helpers of this module.
    from qdash.cli.server import add_server_parser

    parser = argparse.ArgumentParser(prog=PROG, description="Run and manage a QDash installation.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    add_server_parser(commands)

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
        from qdash.cli.plugin import main as plugin_main

        return plugin_main(arguments[1:])
    if arguments[:1] == ["config"]:
        return _sdk_main(arguments)
    exec_command: list[str] = []
    if arguments[:2] == ["server", "exec"] and "--" in arguments:
        # Split here: argparse would take the command's own options, or drop a later "--".
        split = arguments.index("--")
        arguments, exec_command = arguments[:split], arguments[split + 1 :]
    args = _parser().parse_args(arguments)
    args.argv = arguments
    args.exec_command = exec_command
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
