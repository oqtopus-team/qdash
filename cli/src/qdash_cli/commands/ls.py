"""``qdash ls``: list the QDash installations on this Docker host."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from qdash_cli.compose_ls import list_compose_projects
from qdash_cli.context import CliError
from qdash_cli.env import expand, parse_env
from qdash_cli.project import ENV_FILE

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from qdash_cli.compose_ls import ComposeProject
    from qdash_cli.context import CliContext

ALIASES = ("list",)
# Image names that only a QDash compose.yaml references.
_MARKERS = ("qdash-api", "qdash-ui")
_COLUMNS = (
    ("NAME", "name"),
    ("STATUS", "status"),
    ("VERSION", "version"),
    ("BACKEND", "backend"),
    ("PORT", "port"),
    ("DIRECTORY", "directory"),
)


@dataclass(frozen=True)
class Installation:
    """One QDash installation as ``qdash ls`` reports it; ``-`` marks an unknown value."""

    name: str
    status: str
    version: str
    backend: str
    port: str
    directory: str


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``ls`` subcommand."""
    parser = subparsers.add_parser(
        "ls",
        aliases=list(ALIASES),
        help="list the QDash installations on this host",
        description="List the QDash installations Docker Compose knows on this host.",
    )
    parser.add_argument("--json", action="store_true", help="print the list as JSON")


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _is_qdash(project: ComposeProject) -> bool:
    for path in project.config_files:
        text = _read(path)
        if text is not None and any(marker in text for marker in _MARKERS):
            return True
    return False


def _installation(project: ComposeProject) -> Installation:
    directory = project.directory
    text = None if directory is None else _read(directory / ENV_FILE)
    env = parse_env(text) if text is not None else {}

    def value(key: str) -> str:
        return expand(env.get(key, ""), env) or "-"

    return Installation(
        name=project.name,
        status=project.status or "-",
        version=value("QDASH_VERSION"),
        backend=value("DEFAULT_BACKEND"),
        port=value("UI_PORT"),
        directory=str(directory) if directory is not None else "-",
    )


def find_installations(ctx: CliContext) -> list[Installation]:
    """Return the QDash installations among the host's Compose projects."""
    projects = list_compose_projects(ctx)
    if projects is None:
        raise CliError("cannot query Docker Compose; is Docker installed and running?")
    return [_installation(p) for p in sorted(projects, key=lambda p: p.name) if _is_qdash(p)]


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    """Print the installations as a table or JSON."""
    installations = find_installations(ctx)
    if args.json:
        ctx.out(json.dumps([asdict(item) for item in installations], indent=2))
        return 0
    if not installations:
        ctx.out("No QDash installations found. Create one with `qdash init`.")
        return 0
    rows = [[header for header, _ in _COLUMNS]]
    rows.extend([str(asdict(item)[key]) for _, key in _COLUMNS] for item in installations)
    widths = [max(len(row[i]) for row in rows) for i in range(len(_COLUMNS))]
    for row in rows:
        ctx.out(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        )
    return 0
