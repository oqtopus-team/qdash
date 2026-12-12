"""The ``qdash`` Typer application: parse options, call a use case, render its result.

Every command serves a person and an agent. A person at a terminal gets tables, progress,
prompts (from :mod:`qdash_cli.cli.prompts`), and an update notice. ``--json`` prints one
JSON document on standard output and nothing else, and ``--json``, ``--non-interactive``,
``--yes``, or a pipe never wait on standard input.
"""

import dataclasses
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

import typer

from qdash_cli import __version__
from qdash_cli.cli.prompts import ask_init, confirm_upgrade
from qdash_cli.cli.render import Renderer
from qdash_cli.domain.enums import Backend, ExitCode, Profile
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import (
    DEFAULT_CLIENT_URL,
    DEFAULT_QDASH_VERSION,
    DEFAULT_TIMEOUT,
    DEFAULT_UI_PORT,
    BackupOptions,
    DoctorOptions,
    DownOptions,
    InitOptions,
    LogsOptions,
    LsOptions,
    SelfUpdateOptions,
    StatusOptions,
    UpgradeOptions,
    UpOptions,
)
from qdash_cli.infra.runner import SubprocessRunner
from qdash_cli.infra.runtime import RuntimeContext
from qdash_cli.usecases.backup import run_backup
from qdash_cli.usecases.doctor import run_doctor
from qdash_cli.usecases.init import ensure_writable, plan_init, run_init
from qdash_cli.usecases.lifecycle import run_down, run_logs, run_status, run_up, service_status
from qdash_cli.usecases.ls import run_ls
from qdash_cli.usecases.self_update import run_self_update
from qdash_cli.usecases.update_check import (
    UNKNOWN_VERSION,
    check_for_update,
    update_check_disabled,
)
from qdash_cli.usecases.upgrade import plan_upgrade, run_upgrade

SELF_UPDATE = "self-update"


def _stdio_is_tty() -> bool:
    # typeshed types sys.stdin as possibly None (MaybeNone), hence bool().
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


@dataclass
class AppState:
    """Dependencies of one invocation; tests pass their own as ``obj``."""

    runtime: RuntimeContext = field(default_factory=RuntimeContext)
    is_tty: bool = field(default_factory=_stdio_is_tty)
    version: str = __version__

    def interactive(self, *opt_outs: bool) -> bool:
        """Whether to ask questions: a terminal and none of the opt-out flags."""
        return self.is_tty and not any(opt_outs)


def _state(ctx: typer.Context) -> AppState:
    obj: object = ctx.obj
    if isinstance(obj, AppState):
        return obj
    state = AppState()
    ctx.obj = state
    return state


def _keep_stdout_for_json(runtime: RuntimeContext) -> RuntimeContext:
    # docker compose and uv would otherwise print into the JSON document.
    if isinstance(runtime.runner, SubprocessRunner):
        return dataclasses.replace(runtime, runner=SubprocessRunner(stdout_to_stderr=True))
    return runtime


def _notify_update(ctx: typer.Context, state: AppState, render: Renderer) -> None:
    """Print the cached update notice for a person at a terminal, at most once a day online."""
    if (
        render.json_mode
        or ctx.info_name == SELF_UPDATE
        or not state.is_tty
        or state.version == UNKNOWN_VERSION
        or update_check_disabled(state.runtime.environ)
    ):
        return
    check = check_for_update(state.runtime, state.version)
    if check.update_available:
        render.update_notice(check)


def _execute(
    ctx: typer.Context,
    action: Callable[[AppState, Renderer], int],
    *,
    json_output: bool = False,
) -> None:
    """Run ``action`` and turn its status, CliError, or Ctrl-C into the exit status."""
    state = _state(ctx)
    render = Renderer(json_mode=json_output)
    if json_output:
        state.runtime = _keep_stdout_for_json(state.runtime)
    try:
        code = action(state, render)
    except CliError as err:
        render.error(str(err), ExitCode.ERROR)
        raise typer.Exit(ExitCode.ERROR) from err
    except KeyboardInterrupt as err:
        render.error("interrupted", ExitCode.INTERRUPTED)
        raise typer.Exit(ExitCode.INTERRUPTED) from err
    render.flush_warnings()
    _notify_update(ctx, state, render)
    if code != ExitCode.OK:
        raise typer.Exit(code)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"qdash-cli {__version__}")
        raise typer.Exit


app = typer.Typer(
    name="qdash",
    help="Set up and operate a QDash installation from prebuilt images.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

DirArgument = Annotated[
    Path, typer.Argument(metavar="DIR", help="Installation directory.", show_default=".")
]
WaitOption = Annotated[
    bool, typer.Option("--wait/--no-wait", help="Wait until the API answers its health check.")
]
TimeoutOption = Annotated[
    float, typer.Option(help="Seconds to wait for the API, migrations included.")
]
JsonOption = Annotated[
    bool,
    typer.Option("--json", help="Print one JSON document on standard output and nothing else."),
]
NonInteractiveOption = Annotated[
    bool,
    typer.Option("--non-interactive", help="Never ask a question; use the defaults and the flags."),
]
YesOption = Annotated[bool, typer.Option("--yes", "-y", help="Accept the defaults without asking.")]
DryRunOption = Annotated[bool, typer.Option(help="Show the plan without changing anything.")]


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", "-V", callback=_show_version, is_eager=True, help="Show the version."
        ),
    ] = False,
) -> None:
    """Set up and operate a QDash installation from prebuilt images."""


@app.command()
def init(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "--env",
            help="Compose project name (ENV); unique per host. Default: DIR's name.",
        ),
    ] = None,
    local: Annotated[
        bool,
        typer.Option(help="Non-interactive quickstart: qubex_emulator backend, generated secrets."),
    ] = False,
    yes: YesOption = False,
    non_interactive: NonInteractiveOption = False,
    backend: Annotated[
        Backend | None,
        typer.Option(help="qubex for hardware, qubex_emulator for the virtual device."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(
            help=f"Published UI port. Default: the first free one from {DEFAULT_UI_PORT}."
        ),
    ] = None,
    client_url: Annotated[
        str | None, typer.Option(help=f"Browser-facing URL. Default: {DEFAULT_CLIENT_URL}.")
    ] = None,
    qdash_version: Annotated[
        str | None,
        typer.Option(
            help="Image tag of the qdash-* images. Default: the latest QDash release, "
            f"or {DEFAULT_QDASH_VERSION} when GitHub is unreachable."
        ),
    ] = None,
    profile: Annotated[
        list[Profile] | None,
        typer.Option(help="Enable an optional Compose profile; repeatable."),
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite compose.yaml and .env.")] = False,
    source: Annotated[
        Path | None,
        typer.Option(
            "--from",
            metavar="REPO_DIR",
            help="Take over a repository checkout run with its compose.yaml: keep its .env "
            "settings, use its data in place, and copy its changed config/ files.",
        ),
    ] = None,
    dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> None:
    """Create compose.yaml and .env with generated passwords in DIR."""

    def action(state: AppState, render: Renderer) -> int:
        options = InitOptions(
            directory=directory,
            source=source,
            name=name,
            local=local,
            backend=backend,
            port=port,
            client_url=client_url,
            qdash_version=qdash_version,
            profiles=tuple(profile or ()),
            force=force,
        )
        # --from takes every answer from the checkout's .env.
        if state.interactive(local, yes, non_interactive, json_output, dry_run, source is not None):
            ensure_writable(directory, force=force)
            options = ask_init(options, state.runtime, render.err)
        if dry_run:
            plan = plan_init(options, state.runtime)
            render.json(plan) if json_output else render.init_plan(plan)
            return ExitCode.OK
        result = run_init(options, state.runtime)
        # The JSON names the .env holding the password instead of the password itself.
        render.json(result) if json_output else render.init(result)
        return ExitCode.OK

    _execute(ctx, action, json_output=json_output)


@app.command()
def doctor(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    json_output: JsonOption = False,
    strict: Annotated[bool, typer.Option(help="Exit 1 on warnings too.")] = False,
) -> None:
    """Check Docker, compose.yaml, and .env in DIR. Exits 1 on a failed check."""

    def action(state: AppState, render: Renderer) -> int:
        report = run_doctor(DoctorOptions(directory=directory, strict=strict), state.runtime)
        render.json(report) if json_output else render.doctor(report)
        return ExitCode.OK if report.ok else ExitCode.ERROR

    _execute(ctx, action, json_output=json_output)


@app.command()
def up(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    wait: WaitOption = True,
    timeout: TimeoutOption = DEFAULT_TIMEOUT,
    json_output: JsonOption = False,
) -> None:
    """Start QDash in DIR and wait until the API is healthy."""

    def action(state: AppState, render: Renderer) -> int:
        options = UpOptions(directory=directory, wait=wait, timeout=timeout)
        result = run_up(options, state.runtime, render)
        render.json(result) if json_output else render.up(result)
        return result.exit_code

    _execute(ctx, action, json_output=json_output)


@app.command()
def down(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    volumes: Annotated[
        bool, typer.Option(help="Also remove named volumes (not the data directories).")
    ] = False,
    json_output: JsonOption = False,
) -> None:
    """Stop QDash in DIR."""

    def action(state: AppState, render: Renderer) -> int:
        result = run_down(DownOptions(directory=directory, volumes=volumes), state.runtime)
        if json_output:
            render.json(result)
        return result.exit_code

    _execute(ctx, action, json_output=json_output)


@app.command()
def status(
    ctx: typer.Context, directory: DirArgument = Path(), json_output: JsonOption = False
) -> None:
    """Show the services of DIR (docker compose ps)."""

    def action(state: AppState, render: Renderer) -> int:
        options = StatusOptions(directory=directory)
        if json_output:
            render.json(service_status(options, state.runtime))
            return ExitCode.OK
        return run_status(options, state.runtime).exit_code

    _execute(ctx, action, json_output=json_output)


@app.command()
def logs(
    ctx: typer.Context,
    service: Annotated[
        str | None, typer.Argument(help="One service, such as api. Default: all.")
    ] = None,
    directory: Annotated[
        Path, typer.Option("--dir", help="Installation directory.", show_default=".")
    ] = Path(),
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Follow the log output.")] = False,
    tail: Annotated[
        int | None, typer.Option(help="Number of lines from the end of each log.")
    ] = None,
) -> None:
    """Show service logs (a stream for people; it has no --json)."""
    options = LogsOptions(directory=directory, service=service, follow=follow, tail=tail)
    _execute(ctx, lambda state, _render: run_logs(options, state.runtime).exit_code)


def ls(ctx: typer.Context, json_output: JsonOption = False) -> None:
    """List the QDash installations on this host (alias: list)."""

    def action(state: AppState, render: Renderer) -> int:
        render.instances(run_ls(LsOptions(), state.runtime), as_json=json_output)
        return ExitCode.OK

    _execute(ctx, action, json_output=json_output)


app.command("ls")(ls)
app.command("list", hidden=True)(ls)


@app.command()
def backup(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    out: Annotated[
        Path | None,
        typer.Option(help="Parent directory of the backup. Default: DIR/backups."),
    ] = None,
    dry_run: DryRunOption = False,
    stop_writers: Annotated[
        bool,
        typer.Option(
            help="Stop the running API and worker during the dump and start them again after."
        ),
    ] = True,
    json_output: JsonOption = False,
) -> None:
    """Back up .env, compose.yaml, and MongoDB into BACKUPS/<YYYYMMDD-HHMMSS>/.

    The mongo service must be running.
    """

    def action(state: AppState, render: Renderer) -> int:
        options = BackupOptions(
            directory=directory, out=out, dry_run=dry_run, stop_writers=stop_writers
        )
        result = run_backup(options, state.runtime, render)
        render.json(result) if json_output else render.backup(result)
        return ExitCode.OK

    _execute(ctx, action, json_output=json_output)


@app.command()
def upgrade(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    to: Annotated[
        str | None,
        typer.Option(
            metavar="VERSION",
            help="Target image tag, such as 1.2.3. Default: the latest QDash release.",
        ),
    ] = None,
    skip_backup: Annotated[bool, typer.Option(help="Do not back up first.")] = False,
    allow_downgrade: Annotated[
        bool,
        typer.Option(help="Allow a target older than QDASH_VERSION; migrations are not reversed."),
    ] = False,
    use_bundled_compose: Annotated[
        bool,
        typer.Option(
            help="When the target release's compose.yaml cannot be fetched from GitHub, "
            "use this qdash-cli's bundled template instead of stopping."
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(help="Pull and restart even when QDASH_VERSION already is the target."),
    ] = False,
    dry_run: DryRunOption = False,
    wait: WaitOption = True,
    timeout: TimeoutOption = DEFAULT_TIMEOUT,
    yes: YesOption = False,
    non_interactive: NonInteractiveOption = False,
    json_output: JsonOption = False,
) -> None:
    """Back up, set QDASH_VERSION to a new tag, pull, and restart. MONGO_VERSION stays.

    Without --to, a terminal session asks before upgrading to the latest release.
    """

    def action(state: AppState, render: Renderer) -> int:
        options = UpgradeOptions(
            directory=directory,
            to=to,
            skip_backup=skip_backup,
            dry_run=dry_run,
            wait=wait,
            timeout=timeout,
            allow_downgrade=allow_downgrade,
            use_bundled_compose=use_bundled_compose,
            force=force,
        )
        plan = plan_upgrade(options, state.runtime)
        if not json_output:
            render.upgrade_plan(plan)
        asks = state.interactive(yes, non_interactive, json_output, dry_run)
        confirm = plan.target_discovered and not plan.already_up_to_date and asks
        if confirm and not confirm_upgrade(plan, render.err):
            render.line("Upgrade cancelled; nothing changed.")
            return ExitCode.OK
        result = run_upgrade(options, state.runtime, render, plan=plan)
        if json_output:
            render.json(result)
        else:
            render.upgrade(result, dry_run=dry_run)
        return result.exit_code

    _execute(ctx, action, json_output=json_output)


@app.command(SELF_UPDATE)
def self_update(
    ctx: typer.Context,
    version: Annotated[
        str | None,
        typer.Option(
            "--version", metavar="VERSION", help="Install this release. Default: the latest."
        ),
    ] = None,
    check: Annotated[
        bool, typer.Option("--check", help="Only report whether an update is available.")
    ] = False,
    dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> None:
    """Update qdash-cli itself with uv tool."""

    def action(state: AppState, render: Renderer) -> int:
        options = SelfUpdateOptions(version=version, check=check, dry_run=dry_run)
        result = run_self_update(options, state.runtime, state.version)
        render.json(result) if json_output else render.self_update(result, check=check)
        return ExitCode.OK

    _execute(ctx, action, json_output=json_output)
