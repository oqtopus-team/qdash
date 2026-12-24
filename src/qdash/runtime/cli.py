"""The ``qdash`` command: run the QDash server and worker from an installed package.

- ``qdash server start`` applies pending database migrations and serves the API, and the
  built web UI from the same origin when one is available.
- ``qdash worker start`` sets up and starts the Prefect worker.
- ``qdash version`` prints the QDash and Python versions and the installed plugins.
- ``qdash config ...`` is the qdash-sdk command (``qdash config init``), run unchanged.

``python -m qdash.runtime`` runs the same command. Each command imports the server, the
worker, or the SDK only when it runs, so ``qdash --help`` and ``qdash version`` start fast and
never touch the database, the API, or the workflow engine.
"""

from __future__ import annotations

import argparse
import logging
import os
import platform
import sys
from importlib.metadata import PackageNotFoundError, entry_points, version
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

PROG = "qdash"
DISTRIBUTION = "qdash"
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


def qdash_version() -> str:
    """The installed version of the ``qdash`` distribution, or ``unknown``."""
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
        )
    )


def _server_start(args: argparse.Namespace) -> int:
    from qdash.runtime.server import ServerOptions, ServerOptionsError, start_server

    options = ServerOptions(
        host=args.host,
        port=args.port,
        workers=args.workers,
        reload=args.reload,
        skip_migrations=args.skip_migrations,
        ui=args.ui,
        ui_dir=Path(args.ui_dir) if args.ui_dir else None,
    )
    _path_overrides(args)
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


def _worker_start(args: argparse.Namespace) -> int:
    from qdash.runtime.worker import WorkerOptions, start_worker

    _path_overrides(args)
    start_worker(WorkerOptions(pool=args.pool, role=args.role, backend_only=args.backend_only))
    return EXIT_OK


def _add_path_options(parser: argparse.ArgumentParser) -> None:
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="Run and manage a QDash installation.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    server = commands.add_parser("server", help="run the QDash API server")
    server_actions = server.add_subparsers(dest="action", required=True, metavar="<action>")
    server_start = server_actions.add_parser(
        "start",
        help="apply pending database migrations, then serve the API",
        description=(
            "Apply pending database migrations, then serve the QDash API with uvicorn. "
            "Relative directories are resolved against the current directory."
        ),
    )
    server_start.add_argument(
        "--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)"
    )
    server_start.add_argument(
        "--port", type=int, help="port to listen on (default: $API_PORT or 5715)"
    )
    server_start.add_argument(
        "--workers", type=int, default=1, help="number of server processes (default: 1)"
    )
    server_start.add_argument(
        "--reload",
        action="store_true",
        help="restart when the QDash sources change (development only)",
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
            "serve the built web UI at / and the API at /api (default: when a built UI is "
            "bundled or --ui-dir is given); --no-ui serves the API alone"
        ),
    )
    server_start.add_argument(
        "--ui-dir",
        metavar="DIR",
        help="built web UI directory to serve, such as ui/dist, instead of the bundled one",
    )
    _add_path_options(server_start)
    server_start.set_defaults(handler=_server_start)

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
    if arguments[:1] == ["config"]:
        return _sdk_main(arguments)
    args = _parser().parse_args(arguments)
    handler = cast("Callable[[argparse.Namespace], int]", args.handler)
    return handler(args)


def entrypoint() -> None:
    """The console script: exit with :func:`main`'s status."""
    try:
        status = main()
    except KeyboardInterrupt:
        status = EXIT_INTERRUPTED
    sys.exit(status)
