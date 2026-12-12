"""``qdash up``, ``down``, ``status``, and ``logs``: thin ``docker compose`` wrappers.

The wrapped commands stream to the terminal; each returns its exit status.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import LifecycleResult, StatusResult, UpResult
from qdash_cli.infra.docker import (
    parse_compose_ps,
    report_startup_failure,
    running_health_url,
    wait_for_health,
)
from qdash_cli.infra.project import Project

if TYPE_CHECKING:
    from qdash_cli.domain.events import Events
    from qdash_cli.domain.models import DownOptions, LogsOptions, StatusOptions, UpOptions
    from qdash_cli.infra.runtime import RuntimeContext


def start(
    runtime: RuntimeContext, project: Project, events: Events, *, wait: bool, timeout: float
) -> UpResult:
    """Run ``docker compose up -d --remove-orphans`` and optionally wait for the API health check."""
    code = runtime.runner.run_interactive(
        project.compose("up", "-d", "--remove-orphans"), cwd=project.root
    )
    if code != 0:
        # user-flow-worker waits for a healthy API, so a failed migration fails `up -d`
        # itself before any polling; the API log explains it.
        reason = f"docker compose up failed with exit status {code}."
        return UpResult(exit_code=code, failure=report_startup_failure(runtime, project, reason))
    if not wait:
        return UpResult(exit_code=0)
    url = running_health_url(runtime, project)
    if wait_for_health(runtime, url, timeout, events):
        return UpResult(exit_code=0, health_url=url, healthy=True)
    failure = report_startup_failure(runtime, project, "The API did not become healthy.")
    return UpResult(exit_code=1, health_url=url, healthy=False, failure=failure)


def run_up(options: UpOptions, runtime: RuntimeContext, events: Events) -> UpResult:
    """Start the stack."""
    project = Project.at(options.directory)
    project.require_files()
    return start(runtime, project, events, wait=options.wait, timeout=options.timeout)


def run_down(options: DownOptions, runtime: RuntimeContext) -> LifecycleResult:
    """Stop the stack."""
    project = Project.at(options.directory)
    project.require_files()
    argv = project.compose("down", *(["--volumes"] if options.volumes else []))
    return LifecycleResult(exit_code=runtime.runner.run_interactive(argv, cwd=project.root))


def run_status(options: StatusOptions, runtime: RuntimeContext) -> LifecycleResult:
    """Show the services."""
    project = Project.at(options.directory)
    project.require_files()
    code = runtime.runner.run_interactive(project.compose("ps"), cwd=project.root)
    return LifecycleResult(exit_code=code)


def service_status(options: StatusOptions, runtime: RuntimeContext) -> StatusResult:
    """Return the containers of the stack, for ``status --json``."""
    project = Project.at(options.directory)
    project.require_files()
    name = project.project_name()
    result = runtime.runner.run(
        project.compose("ps", "--all", "--format", "json", project_name=name), cwd=project.root
    )
    if not result.ok:
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise CliError(f"docker compose ps failed: {detail}")
    services = parse_compose_ps(result.stdout)
    if services is None:
        raise CliError("docker compose ps printed output that is not JSON")
    return StatusResult(directory=project.root, project=name, services=tuple(services))


def run_logs(options: LogsOptions, runtime: RuntimeContext) -> LifecycleResult:
    """Show service logs."""
    project = Project.at(options.directory)
    project.require_files()
    args: list[str] = []
    if options.follow:
        args.append("--follow")
    if options.tail is not None:
        args.extend(["--tail", str(options.tail)])
    if options.service is not None:
        args.append(options.service)
    code = runtime.runner.run_interactive(project.compose("logs", *args), cwd=project.root)
    return LifecycleResult(exit_code=code)
