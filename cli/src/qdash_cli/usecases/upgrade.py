"""``qdash upgrade``: back up, move ``QDASH_VERSION`` to a new tag, pull, and restart.

``compose.yaml`` is replaced by the target release's ``deploy/compose.yaml`` from GitHub
when it differs, so the stack gets the services and mounts the new images expect; this
qdash-cli's bundled template stands in when GitHub is unreachable. Local changes belong in
``compose.override.yaml``, which Docker Compose reads next to it.

A downgrade between two concrete releases is refused unless asked for, since database
migrations cannot be reversed automatically; an upgrade to the running release with an
unchanged ``compose.yaml`` (or one that cannot be fetched) does nothing unless forced.
Moving to another version without the target's ``compose.yaml`` is refused unless the
bundled template is asked for. A QDash source checkout is never upgraded here.

``MONGO_VERSION`` is never changed here: a MongoDB upgrade must step through feature
compatibility versions and is a separate, deliberate procedure.
"""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING, Literal

from qdash_cli.domain.enums import EnvKey
from qdash_cli.domain.env import update_env_text
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import BackupOptions, UpgradeOptions, UpgradePlan, UpgradeResult
from qdash_cli.domain.versions import compare_versions, normalize_release_tag
from qdash_cli.infra.github import LATEST_RELEASE_URL, fetch_release_compose, latest_release_tag
from qdash_cli.infra.project import Project
from qdash_cli.infra.templates import compose_template
from qdash_cli.usecases.backup import ARCHIVE, WRITER_SERVICES, execute_backup, plan_backup
from qdash_cli.usecases.lifecycle import start

if TYPE_CHECKING:
    from pathlib import Path

    from qdash_cli.domain.events import Events
    from qdash_cli.infra.runtime import RuntimeContext

# Docker's image tag grammar.
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def is_source_checkout(project: Project) -> bool:
    """Return whether ``project`` is a QDash repository checkout rather than an installation."""
    root = project.root
    return (root / "src" / "qdash").is_dir() and (root / "deploy" / "compose.yaml").is_file()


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
    target = normalize_release_tag(options.to) if options.to is not None else None
    target = target if target is not None else latest_release(runtime)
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
    if is_source_checkout(project):
        raise CliError(
            f"{project.root} is a QDash source checkout, which qdash upgrade does not manage; "
            "update it with `git pull` and `task deploy` (or `task deploy-local`), or move it "
            "to a CLI-managed installation with `qdash init --from "
            f"{shlex.quote(str(project.root))} <NEW_DIR>`"
        )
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
    previous = config.qdash_version or "latest"
    order = compare_versions(target, previous)
    if order is not None and order < 0 and not options.allow_downgrade:
        raise CliError(
            f"downgrading QDash from {previous} to {target} is blocked: database migrations "
            "cannot be reversed automatically, so the older release may not read the data. "
            "Restore a backup taken before the upgrade, or pass --allow-downgrade to override"
        )
    try:
        current_compose = project.compose_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise CliError(f"cannot read {project.compose_path}: {err}") from err
    warnings: list[str] = []
    compose_source: Literal["release", "bundled", "installed"] = "release"
    fetched = fetch_release_compose(runtime, target)
    if fetched is not None:
        compose_text = fetched
    elif order == 0:
        compose_source = "installed"
        # The bundled template is no better a match for the running release than the
        # installed compose.yaml, so a same-version upgrade keeps that file.
        compose_text = current_compose
        warnings.append(
            f"cannot fetch compose.yaml for QDash {target} from GitHub; keeping the installed "
            "compose.yaml"
        )
    elif options.use_bundled_compose:
        compose_source = "bundled"
        compose_text = compose_template()
        warnings.append(
            f"cannot fetch compose.yaml for QDash {target} from GitHub; using this "
            "qdash-cli's bundled template (--use-bundled-compose), which may not match that "
            "release"
        )
    else:
        raise CliError(
            f"cannot fetch compose.yaml for QDash {target} from GitHub, so the upgrade stopped "
            "rather than run the new images with a compose.yaml that may not match them. "
            "Check the network and the version, or pass --use-bundled-compose to continue "
            "with this qdash-cli's bundled template"
        )
    compose_updated = current_compose != compose_text
    already_up_to_date = order == 0 and not compose_updated and not options.force
    backup = (
        None
        if options.skip_backup or already_up_to_date
        else plan_backup(BackupOptions(directory=options.directory), runtime)
    )
    # Unlike QDASH_VERSION, upgrade never writes this setting, so an export is simply the
    # directory Compose mounts, and that is the one to check and create.
    override_dir = project.host_path(config.effective_config_override_path(runtime.environ))
    if override_dir.exists() and not override_dir.is_dir():
        raise CliError(
            f"{override_dir} is not a directory; the services mount it as the configuration "
            "override directory. Move it away, or set QDASH_CONFIG_OVERRIDE_PATH in .env"
        )
    return UpgradePlan(
        directory=project.root,
        previous_version=previous,
        target_version=target,
        mongo_version=config.mongo_version,
        backup=backup,
        pull_display=project.describe(project.compose("pull")),
        up_display=project.describe(project.compose("up", "-d")),
        wait=options.wait,
        target_discovered=options.to is None,
        compose_updated=compose_updated,
        compose_source=compose_source,
        compose_text=compose_text,
        already_up_to_date=already_up_to_date,
        warnings=tuple(warnings),
        config_override_dir=override_dir,
    )


def rollback_steps(
    project: Project,
    previous: str,
    backup_dir: Path | None,
    *,
    compose_updated: bool = False,
) -> tuple[str, ...]:
    """Return the steps back to ``previous``, with every path shell-quoted."""
    root = shlex.quote(str(project.root))
    steps = [f"Set QDASH_VERSION={previous} in {project.env_path}"]
    if compose_updated and backup_dir is not None:
        steps.append(f"Restore compose.yaml from {backup_dir / 'compose.yaml'}")
    elif compose_updated:
        steps.append("compose.yaml was replaced by the upgrade; restore your own copy")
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
    if plan.already_up_to_date:
        return UpgradeResult(plan=plan, exit_code=0, already_up_to_date=True)
    if options.dry_run:
        return UpgradeResult(plan=plan, exit_code=0)
    project = Project.at(options.directory)
    previous = plan.previous_version

    if plan.config_override_dir is not None:
        # First, so a failure here leaves .env and compose.yaml as they were and stops no
        # service for a backup. Docker would create a missing bind-mount source owned by root.
        try:
            plan.config_override_dir.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise CliError(
                f"cannot create the configuration override directory "
                f"{plan.config_override_dir}: {err.strerror or err}"
            ) from err
    backup = None if plan.backup is None else execute_backup(plan.backup, project, runtime, events)
    original = project.read_env_text()
    original_compose = project.compose_path.read_text(encoding="utf-8")

    def restore() -> str:
        """Put both files back; never raises, so the caller's own error is what surfaces."""
        files = [("QDASH_VERSION", project.env_path, original)]
        if plan.compose_updated:
            files.append(("compose.yaml", project.compose_path, original_compose))
        restored: list[str] = []
        failed: list[str] = []
        # Each file separately: a failure on .env must not leave compose.yaml replaced.
        for label, path, text in files:
            try:
                path.write_text(text, encoding="utf-8")
            except OSError as err:
                failed.append(f"cannot restore {path}: {err.strerror or err}")
            else:
                restored.append(label)
        message = f"{' and '.join(restored)} restored to {previous}" if restored else ""
        if failed:
            where = "" if backup is None else f" (a copy is in {backup.plan.target})"
            failure = f"{'; '.join(failed)}; restore it by hand{where}"
            return f"{message}; {failure}" if message else failure
        return message

    try:
        updated = update_env_text(original, {EnvKey.QDASH_VERSION: plan.target_version})
        project.env_path.write_text(updated, encoding="utf-8")
        events.info(f"Set QDASH_VERSION={plan.target_version} in {project.env_path}")
        if plan.compose_updated:
            project.compose_path.write_text(plan.compose_text, encoding="utf-8")
            origin = (
                f"QDash {plan.target_version}'s compose.yaml"
                if plan.compose_source == "release"
                else "this qdash-cli's bundled template"
            )
            events.info(
                f"Replaced {project.compose_path} with {origin}; keep local changes in "
                "compose.override.yaml"
            )
    except BaseException:
        # A write failed or was interrupted half-way: put both files back before reporting.
        events.warning(f"the upgrade did not finish updating the files; {restore()}")
        raise

    try:
        pulled = runtime.runner.run_interactive(project.compose("pull"), cwd=project.root)
    except BaseException:
        # Ctrl-C during a long pull: nothing restarted, so put the old files back.
        events.warning(f"interrupted; {restore()}")
        raise
    if pulled != 0:
        # Nothing restarted yet, so the old release keeps running with its old files.
        return UpgradeResult(
            plan=plan,
            exit_code=1,
            compose_updated=False,
            backup=backup,
            error=f"docker compose pull failed; {restore()}",
        )

    started = start(runtime, project, events, wait=options.wait, timeout=options.timeout)
    if started.exit_code != 0:
        backup_dir = None if backup is None else backup.plan.target
        return UpgradeResult(
            plan=plan,
            exit_code=started.exit_code,
            compose_updated=plan.compose_updated,
            backup=backup,
            failure=started.failure,
            rollback=rollback_steps(
                project, previous, backup_dir, compose_updated=plan.compose_updated
            ),
        )
    return UpgradeResult(
        plan=plan, exit_code=0, compose_updated=plan.compose_updated, backup=backup
    )
