"""``qdash up``, ``down``, ``status``, and ``logs``: thin ``docker compose`` wrappers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_cli.project import Project, health_url, report_startup_failure, wait_for_health

if TYPE_CHECKING:
    import argparse

    from qdash_cli.context import CliContext

DEFAULT_TIMEOUT = 600.0


def _add_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("dir", nargs="?", default=".", help="installation directory (default: .)")


def add_wait_options(parser: argparse.ArgumentParser) -> None:
    """Add ``--no-wait`` and ``--timeout``, shared by ``up`` and ``upgrade``."""
    parser.add_argument("--no-wait", action="store_true", help="return once the containers start")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"seconds to wait for the API, migrations included (default: {DEFAULT_TIMEOUT:.0f})",
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``up``, ``down``, ``status``, and ``logs`` subcommands."""
    up = subparsers.add_parser(
        "up",
        help="start QDash and wait until the API is healthy",
        description="Start QDash in DIR.",
    )
    _add_dir(up)
    add_wait_options(up)

    down = subparsers.add_parser("down", help="stop QDash", description="Stop QDash in DIR.")
    _add_dir(down)
    down.add_argument(
        "--volumes",
        action="store_true",
        help="also remove named volumes (not the data directories)",
    )

    status = subparsers.add_parser(
        "status", help="show the services", description="Run docker compose ps."
    )
    _add_dir(status)

    logs = subparsers.add_parser("logs", help="show service logs", description="Show service logs.")
    logs.add_argument("service", nargs="?", help="one service, such as api (default: all)")
    logs.add_argument("--dir", default=".", help="installation directory (default: .)")
    logs.add_argument("-f", "--follow", action="store_true", help="follow the log output")
    logs.add_argument("--tail", type=int, help="number of lines from the end of each log")


def start(ctx: CliContext, project: Project, *, wait: bool, timeout: float) -> int:
    """Run ``docker compose up -d`` and optionally wait for the API health check."""
    code = ctx.runner.run_interactive(project.compose("up", "-d"), cwd=project.root)
    if code != 0:
        ctx.err(f"docker compose up failed with exit status {code}")
        return code
    if not wait:
        return 0
    if wait_for_health(ctx, health_url(project.load_env()), timeout):
        ctx.out("QDash is up.")
        return 0
    report_startup_failure(ctx, project)
    return 1


def run_up(args: argparse.Namespace, ctx: CliContext) -> int:
    """Start the stack."""
    project = Project.at(args.dir)
    project.require_files()
    return start(ctx, project, wait=not args.no_wait, timeout=args.timeout)


def run_down(args: argparse.Namespace, ctx: CliContext) -> int:
    """Stop the stack."""
    project = Project.at(args.dir)
    project.require_files()
    argv = project.compose("down", *(["--volumes"] if args.volumes else []))
    return ctx.runner.run_interactive(argv, cwd=project.root)


def run_status(args: argparse.Namespace, ctx: CliContext) -> int:
    """Show the services."""
    project = Project.at(args.dir)
    project.require_files()
    return ctx.runner.run_interactive(project.compose("ps"), cwd=project.root)


def run_logs(args: argparse.Namespace, ctx: CliContext) -> int:
    """Show service logs."""
    project = Project.at(args.dir)
    project.require_files()
    options: list[str] = []
    if args.follow:
        options.append("--follow")
    if args.tail is not None:
        options.extend(["--tail", str(args.tail)])
    if args.service is not None:
        options.append(args.service)
    return ctx.runner.run_interactive(project.compose("logs", *options), cwd=project.root)
