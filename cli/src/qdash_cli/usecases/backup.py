"""``qdash backup``: copy the settings and dump MongoDB into a timestamped directory."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import BackupOptions, BackupPlan, BackupResult
from qdash_cli.infra.project import Project

if TYPE_CHECKING:
    from qdash_cli.domain.events import Events
    from qdash_cli.infra.runtime import RuntimeContext

ARCHIVE = "mongo.archive.gz"
# The credentials come from the mongo container's environment, so no password appears on
# the host's command line or in --dry-run output.
_MONGODUMP = (
    'exec mongodump --username "$MONGO_INITDB_ROOT_USERNAME" '
    '--password "$MONGO_INITDB_ROOT_PASSWORD" '
    "--authenticationDatabase admin --archive --gzip"
)


# Services that write to MongoDB; restore and dump with them stopped.
WRITER_SERVICES = ("api", "user-flow-worker")


def plan_backup(options: BackupOptions, runtime: RuntimeContext) -> BackupPlan:
    """Return where the backup goes and its commands, without touching anything."""
    project = Project.at(options.directory)
    parent = (
        options.out.expanduser().resolve() if options.out is not None else project.root / "backups"
    )
    target = parent / runtime.now().strftime("%Y%m%d-%H%M%S")
    dump = project.compose("exec", "-T", "mongo", "sh", "-c", _MONGODUMP)
    archive = target / ARCHIVE
    return BackupPlan(
        target=target,
        env_copy=target / project.env_path.name,
        compose_copy=target / project.compose_path.name,
        archive=archive,
        dump_command=tuple(dump),
        dump_display=f"{project.describe(dump)} > {archive}",
        stop_writers=options.stop_writers,
        writer_services=WRITER_SERVICES,
        stop_display=project.describe(project.compose("stop", *WRITER_SERVICES)),
        start_display=project.describe(project.compose("start", *WRITER_SERVICES)),
    )


def _running_writers(
    plan: BackupPlan, project: Project, runtime: RuntimeContext
) -> tuple[str, ...]:
    """Return the writer services that are running now; only those are stopped."""
    if not plan.stop_writers:
        return ()
    result = runtime.runner.run(
        project.compose("ps", "--status", "running", "--services"), cwd=project.root
    )
    if not result.ok:
        # Guessing "none running" would dump while the API may be writing.
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise CliError(
            f"cannot list the running services to stop the writers ({detail}); check that "
            "Docker is running (`qdash status`), or back up without stopping them with "
            "`qdash backup --no-stop-writers`"
        )
    running = set(result.stdout.split())
    return tuple(service for service in plan.writer_services if service in running)


def _dump(plan: BackupPlan, project: Project, runtime: RuntimeContext, events: Events) -> None:
    events.info(f"Dumping MongoDB to {plan.archive}")
    try:
        result = runtime.runner.run_to_file(plan.dump_command, plan.archive, cwd=project.root)
    except BaseException:
        # Ctrl-C or a write error leaves a truncated archive that looks like a backup.
        plan.archive.unlink(missing_ok=True)
        raise
    if not result.ok:
        plan.archive.unlink(missing_ok=True)
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise CliError(
            f"mongodump failed: {detail}\nIs the mongo service running? Try `qdash status`."
        )
    plan.archive.chmod(0o600)


def _restart(
    writers: tuple[str, ...],
    plan: BackupPlan,
    project: Project,
    runtime: RuntimeContext,
    events: Events,
    *,
    dumped: bool,
) -> None:
    """Start ``writers`` again; a failure after a good dump fails the backup command."""
    argv = project.compose("start", *writers)
    started = runtime.runner.run(argv, cwd=project.root)
    if started.ok:
        events.info(f"Started {', '.join(writers)} again")
        return
    detail = started.stderr.strip() or f"exit status {started.returncode}"
    message = (
        f"{', '.join(writers)} did not start again ({detail}); start them with: "
        f"{project.describe(argv)}"
    )
    if not dumped:
        # The dump's own error is already on its way up; do not replace it.
        events.warning(message)
        return
    raise CliError(f"the backup was saved in {plan.target}, but {message}")


def execute_backup(
    plan: BackupPlan, project: Project, runtime: RuntimeContext, events: Events
) -> BackupResult:
    """Write the backup ``plan`` describes."""
    if plan.target.exists():
        raise CliError(f"{plan.target} already exists; wait a second and retry")
    writers = _running_writers(plan, project, runtime)
    plan.target.mkdir(mode=0o700, parents=True)
    shutil.copy2(project.env_path, plan.env_copy)
    plan.env_copy.chmod(0o600)
    shutil.copy2(project.compose_path, plan.compose_copy)

    dumped = False
    try:
        if writers:
            events.info(f"Stopping {', '.join(writers)} for a consistent dump")
            stopped = runtime.runner.run(project.compose("stop", *writers), cwd=project.root)
            if not stopped.ok:
                raise CliError(f"could not stop {', '.join(writers)}: {stopped.stderr.strip()}")
        _dump(plan, project, runtime, events)
        dumped = True
    finally:
        # Restart what was running, also after a failed dump or Ctrl-C.
        if writers:
            _restart(writers, plan, project, runtime, events, dumped=dumped)
    events.info(f"Backup written to {plan.target}")
    return BackupResult(plan=plan, executed=True, stopped_services=writers)


def run_backup(options: BackupOptions, runtime: RuntimeContext, events: Events) -> BackupResult:
    """Create a backup, or with ``dry_run`` only plan it."""
    project = Project.at(options.directory)
    project.require_files()
    plan = plan_backup(options, runtime)
    if options.dry_run:
        return BackupResult(plan=plan, executed=False)
    return execute_backup(plan, project, runtime, events)
