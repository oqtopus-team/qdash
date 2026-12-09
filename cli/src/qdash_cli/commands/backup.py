"""``qdash backup``: copy the settings and dump MongoDB into a timestamped directory."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from qdash_cli.context import CliError
from qdash_cli.project import Project

if TYPE_CHECKING:
    import argparse

    from qdash_cli.context import CliContext

ARCHIVE = "mongo.archive.gz"
# The credentials come from the mongo container's environment, so no password appears on
# the host's command line or in --dry-run output.
_MONGODUMP = (
    'exec mongodump --username "$MONGO_INITDB_ROOT_USERNAME" '
    '--password "$MONGO_INITDB_ROOT_PASSWORD" '
    "--authenticationDatabase admin --archive --gzip"
)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``backup`` subcommand."""
    parser = subparsers.add_parser(
        "backup",
        help="back up .env, compose.yaml, and MongoDB",
        description=(
            "Copy .env and compose.yaml and dump MongoDB into BACKUPS/<YYYYMMDD-HHMMSS>/. "
            "The mongo service must be running."
        ),
    )
    parser.add_argument("dir", nargs="?", default=".", help="installation directory (default: .)")
    parser.add_argument("--out", help="parent directory of the backup (default: DIR/backups)")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the steps without running them"
    )


def mongodump_argv(project: Project) -> list[str]:
    """Return the command that writes a gzip archive of every database to standard output."""
    return project.compose("exec", "-T", "mongo", "sh", "-c", _MONGODUMP)


def create_backup(ctx: CliContext, project: Project, out: str | None, *, dry_run: bool) -> Path:
    """Write a backup and return its directory; with ``dry_run`` only describe it."""
    parent = Path(out).expanduser().resolve() if out is not None else project.root / "backups"
    target = parent / ctx.now().strftime("%Y%m%d-%H%M%S")
    dump = mongodump_argv(project)
    if dry_run:
        ctx.out(f"[dry-run] mkdir -m 700 {target}")
        ctx.out(f"[dry-run] copy {project.env_path} -> {target / project.env_path.name}")
        ctx.out(f"[dry-run] copy {project.compose_path} -> {target / project.compose_path.name}")
        ctx.out(f"[dry-run] {project.describe(dump)} > {target / ARCHIVE}")
        return target
    if target.exists():
        raise CliError(f"{target} already exists; wait a second and retry")
    target.mkdir(mode=0o700, parents=True)
    env_copy = target / project.env_path.name
    shutil.copy2(project.env_path, env_copy)
    env_copy.chmod(0o600)
    shutil.copy2(project.compose_path, target / project.compose_path.name)
    archive = target / ARCHIVE
    ctx.out(f"Dumping MongoDB to {archive}")
    result = ctx.runner.run_to_file(dump, archive, cwd=project.root)
    if not result.ok:
        archive.unlink(missing_ok=True)
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise CliError(
            f"mongodump failed: {detail}\nIs the mongo service running? Try `qdash status`."
        )
    archive.chmod(0o600)
    ctx.out(f"Backup written to {target}")
    return target


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    """Create a backup."""
    project = Project.at(args.dir)
    project.require_files()
    create_backup(ctx, project, args.out, dry_run=args.dry_run)
    return 0
