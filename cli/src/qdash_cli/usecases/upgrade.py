"""``qdash upgrade``: back up, move ``QDASH_VERSION`` to a new tag, pull, and restart.

``MONGO_VERSION`` is never changed here: a MongoDB upgrade must step through feature
compatibility versions and is a separate, deliberate procedure.
"""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING

from qdash_cli.domain.enums import EnvKey
from qdash_cli.domain.env import update_env_text
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import BackupOptions, UpgradeOptions, UpgradePlan, UpgradeResult
from qdash_cli.infra.github import LATEST_RELEASE_URL, latest_release_tag
from qdash_cli.infra.project import Project
from qdash_cli.usecases.backup import ARCHIVE, WRITER_SERVICES, execute_backup, plan_backup
from qdash_cli.usecases.lifecycle import start

if TYPE_CHECKING:
    from pathlib import Path

    from qdash_cli.domain.events import Events
    from qdash_cli.infra.runtime import RuntimeContext

# Docker's image tag grammar.
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def latest_release(runtime: RuntimeContext) -> str:
    """Return the image tag of the latest QDash release on GitHub."""
    tag = latest_release_tag(runtime)
    if tag is None:
        raise CliError(
            f"cannot find the latest QDash release ({LATEST_RELEASE_URL} is unreachable or "
            "has no tag); pass the version explicitly with --to <VERSION>"
        )
    if _TAG.fullmatch(tag) is None:
        raise CliError(
            f"the latest QDash release tag {tag!r} is not an image tag; "
            "pass the version explicitly with --to <VERSION>"
        )
    return tag


def plan_upgrade(options: UpgradeOptions, runtime: RuntimeContext) -> UpgradePlan:
    """Validate the upgrade and return its steps, without changing anything.

    Without ``options.to`` the target is the latest QDash release on GitHub.
    """
    target = options.to if options.to is not None else latest_release(runtime)
    if _TAG.fullmatch(target) is None:
        raise CliError(f"invalid image tag {target!r}")
    # Compose prefers the shell's QDASH_VERSION over .env, which would pull the wrong tag.
    exported = runtime.environ.get(EnvKey.QDASH_VERSION)
    if exported is not None and exported != target:
        raise CliError(
            f"QDASH_VERSION={exported} is exported in this shell and overrides .env for "
            f"Docker Compose; run `unset QDASH_VERSION` and retry the upgrade to {target}"
        )
    project = Project.at(options.directory)
    project.require_files()
    config = project.load_env_config()
    if not config.mongo_version:
        raise CliError(
            "MONGO_VERSION is not set in .env; set it to the running MongoDB release first"
        )
    # An exported MONGO_VERSION would likewise start another MongoDB release than .env names.
    mongo = runtime.environ.get(EnvKey.MONGO_VERSION, "")
    if mongo and mongo != config.mongo_version:
        raise CliError(
            f"MONGO_VERSION={mongo} is exported in this shell and overrides .env "
            f"(MONGO_VERSION={config.mongo_version}) for Docker Compose; run "
            "`unset MONGO_VERSION` and retry the upgrade"
        )
    backup = (
        None
        if options.skip_backup
        else plan_backup(BackupOptions(directory=options.directory), runtime)
    )
    return UpgradePlan(
        directory=project.root,
        previous_version=config.qdash_version or "latest",
        target_version=target,
        mongo_version=config.mongo_version,
        backup=backup,
        pull_display=project.describe(project.compose("pull")),
        up_display=project.describe(project.compose("up", "-d")),
        wait=options.wait,
        target_discovered=options.to is None,
    )


def rollback_steps(project: Project, previous: str, backup_dir: Path | None) -> tuple[str, ...]:
    """Return the steps back to ``previous``, with every path shell-quoted."""
    root = shlex.quote(str(project.root))
    steps = [f"Set QDASH_VERSION={previous} in {project.env_path}"]
    if backup_dir is not None:
        archive = shlex.quote(str(backup_dir / ARCHIVE))
        # The API restarts on its own (restart: always) and would migrate again mid-restore.
        stop = project.describe(project.compose("stop", *WRITER_SERVICES))
        steps.append(f"Stop the services that write to MongoDB: {stop}")
        restore = project.compose(
            "exec",
            "-T",
            "mongo",
            "sh",
            "-c",
            'exec mongorestore --username "$MONGO_INITDB_ROOT_USERNAME" '
            '--password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin '
            "--archive --gzip --drop",
        )
        steps.append(
            "If migrations ran, restore the database from the backup: "
            f"{project.describe(restore)} < {archive}"
        )
    else:
        steps.append("No backup was taken (--skip-backup); restore your own if migrations ran.")
    # An exported QDASH_VERSION would override the restored .env and start the new tag again.
    steps.append(f"unset QDASH_VERSION && qdash up {root}")
    return tuple(steps)


def run_upgrade(
    options: UpgradeOptions,
    runtime: RuntimeContext,
    events: Events,
    plan: UpgradePlan | None = None,
) -> UpgradeResult:
    """Upgrade the installation; with ``dry_run`` only plan it.

    Pass the ``plan`` already shown to the user, so the target cannot change in between.
    """
    if plan is None:
        plan = plan_upgrade(options, runtime)
    if options.dry_run:
        return UpgradeResult(plan=plan, exit_code=0)
    project = Project.at(options.directory)
    previous = plan.previous_version

    backup = None if plan.backup is None else execute_backup(plan.backup, project, runtime, events)
    original = project.read_env_text()
    updated = update_env_text(original, {EnvKey.QDASH_VERSION: plan.target_version})
    project.env_path.write_text(updated, encoding="utf-8")
    events.info(f"Set QDASH_VERSION={plan.target_version} in {project.env_path}")

    try:
        pulled = runtime.runner.run_interactive(project.compose("pull"), cwd=project.root)
    except BaseException:
        # Ctrl-C during a long pull: nothing restarted, so put the old tag back.
        project.env_path.write_text(original, encoding="utf-8")
        events.warning(f"interrupted; QDASH_VERSION restored to {previous}")
        raise
    if pulled != 0:
        # Nothing restarted yet, so the old release keeps running with its old .env.
        project.env_path.write_text(original, encoding="utf-8")
        return UpgradeResult(
            plan=plan,
            exit_code=1,
            backup=backup,
            error=f"docker compose pull failed; QDASH_VERSION restored to {previous}",
        )

    started = start(runtime, project, events, wait=options.wait, timeout=options.timeout)
    if started.exit_code != 0:
        backup_dir = None if backup is None else backup.plan.target
        return UpgradeResult(
            plan=plan,
            exit_code=started.exit_code,
            backup=backup,
            failure=started.failure,
            rollback=rollback_steps(project, previous, backup_dir),
        )
    return UpgradeResult(plan=plan, exit_code=0, backup=backup)
