"""``qdash upgrade``: back up, move ``QDASH_VERSION`` to a new tag, pull, and restart.

``MONGO_VERSION`` is never changed here: a MongoDB upgrade must step through feature
compatibility versions and is a separate, deliberate procedure.
"""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING

from qdash_cli.commands.backup import ARCHIVE, create_backup
from qdash_cli.commands.lifecycle import add_wait_options, start
from qdash_cli.context import CliError
from qdash_cli.env import update_env_text
from qdash_cli.project import Project

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from qdash_cli.context import CliContext

# Docker's image tag grammar.
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``upgrade`` subcommand."""
    parser = subparsers.add_parser(
        "upgrade",
        help="upgrade QDash to another image tag",
        description=(
            "Back up, set QDASH_VERSION to the new tag, pull the images, and restart. "
            "MONGO_VERSION is left unchanged."
        ),
    )
    parser.add_argument("dir", nargs="?", default=".", help="installation directory (default: .)")
    parser.add_argument(
        "--to", required=True, metavar="VERSION", help="target image tag, such as 1.2.3"
    )
    parser.add_argument("--skip-backup", action="store_true", help="do not back up first")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the plan without changing anything"
    )
    add_wait_options(parser)


def _rollback_help(ctx: CliContext, project: Project, previous: str, backup: Path | None) -> None:
    root = shlex.quote(str(project.root))
    ctx.err("To roll back:")
    ctx.err(f"  1. Set QDASH_VERSION={previous} in {project.env_path}")
    if backup is not None:
        ctx.err("  2. If migrations ran, restore the database from the backup:")
        ctx.err(
            f"     (cd {root} && docker compose exec -T mongo sh -c "
            '\'mongorestore --username "$MONGO_INITDB_ROOT_USERNAME" '
            '--password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin '
            f"--archive --gzip --drop' < {shlex.quote(str(backup / ARCHIVE))})"
        )
    else:
        ctx.err("  2. No backup was taken (--skip-backup); restore your own if migrations ran.")
    ctx.err(f"  3. qdash up {root}")


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    """Upgrade the installation."""
    target = str(args.to)
    if _TAG.match(target) is None:
        raise CliError(f"invalid image tag {target!r}")
    project = Project.at(args.dir)
    project.require_files()
    env = project.load_env()
    previous = env.get("QDASH_VERSION", "latest")
    mongo_version = env.get("MONGO_VERSION", "")
    if not mongo_version:
        raise CliError(
            "MONGO_VERSION is not set in .env; set it to the running MongoDB release first"
        )

    ctx.out(f"QDASH_VERSION: {previous} -> {target}")
    ctx.out(f"MONGO_VERSION: {mongo_version} (unchanged; upgrade MongoDB separately)")
    if args.dry_run:
        ctx.out("[dry-run] Planned steps:")
        if args.skip_backup:
            ctx.out("[dry-run] skip the backup (--skip-backup)")
        else:
            create_backup(ctx, project, None, dry_run=True)
        ctx.out(f"[dry-run] .env: -QDASH_VERSION={previous} +QDASH_VERSION={target}")
        ctx.out(f"[dry-run] {project.describe(project.compose('pull'))}")
        ctx.out(f"[dry-run] {project.describe(project.compose('up', '-d'))}")
        if not args.no_wait:
            ctx.out("[dry-run] wait for the API health check")
        return 0

    backup = None if args.skip_backup else create_backup(ctx, project, None, dry_run=False)
    original = project.env_path.read_text(encoding="utf-8")
    project.env_path.write_text(
        update_env_text(original, {"QDASH_VERSION": target}), encoding="utf-8"
    )
    ctx.out(f"Set QDASH_VERSION={target} in {project.env_path}")

    try:
        pulled = ctx.runner.run_interactive(project.compose("pull"), cwd=project.root)
    except BaseException:
        # Ctrl-C during a long pull: nothing restarted, so put the old tag back.
        project.env_path.write_text(original, encoding="utf-8")
        ctx.err(f"interrupted; QDASH_VERSION restored to {previous}")
        raise
    if pulled != 0:
        # Nothing restarted yet, so the old release keeps running with its old .env.
        project.env_path.write_text(original, encoding="utf-8")
        ctx.err(f"docker compose pull failed; QDASH_VERSION restored to {previous}")
        return 1

    code = start(ctx, project, wait=not args.no_wait, timeout=args.timeout)
    if code != 0:
        _rollback_help(ctx, project, previous, backup)
        return code
    ctx.out(f"Upgraded QDash from {previous} to {target}.")
    return 0
