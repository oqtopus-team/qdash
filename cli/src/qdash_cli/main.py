"""Entry point of the ``qdash`` command."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from typing import TYPE_CHECKING

from qdash_cli import __version__
from qdash_cli.commands import backup, doctor, init, lifecycle, ls, upgrade
from qdash_cli.context import CliContext, CliError

if TYPE_CHECKING:
    from collections.abc import Sequence

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

Handler = Callable[[argparse.Namespace, CliContext], int]
HANDLERS: dict[str, Handler] = {
    "init": init.run,
    "doctor": doctor.run,
    "up": lifecycle.run_up,
    "down": lifecycle.run_down,
    "status": lifecycle.run_status,
    "logs": lifecycle.run_logs,
    "ls": ls.run,
    "backup": backup.run,
    "upgrade": upgrade.run,
}
# argparse reports the name the user typed, so an alias maps back to its command.
ALIASES: dict[str, str] = dict.fromkeys(ls.ALIASES, "ls")


def build_parser() -> argparse.ArgumentParser:
    """Return the parser of every subcommand."""
    parser = argparse.ArgumentParser(
        prog="qdash",
        description="Set up and operate a QDash installation from prebuilt images.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"qdash-cli {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    for module in (init, doctor, lifecycle, ls, backup, upgrade):
        module.register(subparsers)
    return parser


def run(argv: Sequence[str], ctx: CliContext) -> int:
    """Parse ``argv``, run the subcommand, and return the exit status."""
    parser = build_parser()
    with redirect_stdout(ctx.stdout), redirect_stderr(ctx.stderr):
        try:
            args = parser.parse_args(list(argv))
        except SystemExit as exit_:
            return exit_.code if isinstance(exit_.code, int) else EXIT_USAGE
        if args.command is None:
            parser.print_help()
            return EXIT_USAGE
    command = str(args.command)
    handler = HANDLERS[ALIASES.get(command, command)]
    try:
        return handler(args, ctx)
    except CliError as err:
        ctx.err(f"error: {err}")
        return EXIT_ERROR
    except KeyboardInterrupt:
        ctx.err("interrupted")
        return EXIT_INTERRUPTED


def entrypoint() -> None:
    """Console script entry point."""
    sys.exit(run(sys.argv[1:], CliContext.from_process()))


if __name__ == "__main__":
    entrypoint()
