"""The ``qdash`` Typer application: parse options, call a use case, render its result.

Interactive prompts live here, before ``InitOptions`` is built; use cases never prompt.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

import typer

from qdash_cli import __version__
from qdash_cli.cli.render import Renderer
from qdash_cli.domain.enums import Backend, ExitCode, Profile
from qdash_cli.domain.env import parse_port
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import (
    DEFAULT_TIMEOUT,
    DEFAULT_UI_PORT,
    BackupOptions,
    DoctorOptions,
    DownOptions,
    InitOptions,
    LogsOptions,
    LsOptions,
    StatusOptions,
    UpgradeOptions,
    UpOptions,
    validate_env_name,
)
from qdash_cli.infra.runtime import RuntimeContext
from qdash_cli.usecases.backup import run_backup
from qdash_cli.usecases.doctor import run_doctor
from qdash_cli.usecases.init import (
    NAME_RULE,
    default_env_name,
    ensure_writable,
    first_free_port,
    run_init,
)
from qdash_cli.usecases.lifecycle import run_down, run_logs, run_status, run_up
from qdash_cli.usecases.ls import run_ls
from qdash_cli.usecases.upgrade import plan_upgrade, run_upgrade

DEFAULT_CLIENT_URL = "http://localhost:${UI_PORT}"


def _stdio_is_tty() -> bool:
    # typeshed types sys.stdin as possibly None (MaybeNone), hence bool().
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


@dataclass
class AppState:
    """Dependencies of one invocation; tests pass their own as ``obj``."""

    runtime: RuntimeContext = field(default_factory=RuntimeContext)
    is_tty: bool = field(default_factory=_stdio_is_tty)


def _state(ctx: typer.Context) -> AppState:
    obj: object = ctx.obj
    if isinstance(obj, AppState):
        return obj
    state = AppState()
    ctx.obj = state
    return state


def _execute(ctx: typer.Context, action: Callable[[AppState, Renderer], int]) -> None:
    """Run ``action`` and turn its status, CliError, or Ctrl-C into the exit status."""
    state = _state(ctx)
    render = Renderer()
    try:
        code = action(state, render)
    except CliError as err:
        render.error(str(err))
        raise typer.Exit(ExitCode.ERROR) from err
    except KeyboardInterrupt as err:
        render.error("interrupted")
        raise typer.Exit(ExitCode.INTERRUPTED) from err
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


def _ask_choice(question: str, default: str, choices: tuple[str, ...], render: Renderer) -> str:
    while True:
        # A plain str default: an enum default makes Typer validate choices itself.
        answer = str(typer.prompt(f"{question} ({'/'.join(choices)})", default=str(default)))
        if answer in choices:
            return answer
        render.problem(f"choose one of: {', '.join(choices)}")


def _ask(options: InitOptions, state: AppState, render: Renderer) -> InitOptions:
    """Prompt for each setting, starting from the defaults ``init`` would choose."""
    while True:
        name = str(
            typer.prompt(
                "Compose project name (ENV, unique per host)",
                default=options.name or default_env_name(options.directory, local=options.local),
            )
        )
        if validate_env_name(name):
            break
        render.problem(NAME_RULE)
    backend = _ask_choice("Backend", options.backend or Backend.QUBEX, tuple(Backend), render)
    suggested_port = options.port or first_free_port(state.runtime) or DEFAULT_UI_PORT
    while True:
        port = parse_port(str(typer.prompt("UI port", default=str(suggested_port))))
        if port is not None:
            break
        render.problem("enter a port between 1 and 65535")
    client_url = str(
        typer.prompt("Browser-facing URL", default=options.client_url or DEFAULT_CLIENT_URL)
    )
    version = str(typer.prompt("QDash image tag", default=options.qdash_version))
    username = str(typer.prompt("Administrator username", default=options.admin_username))
    while True:
        answer = str(
            typer.prompt(
                f"Optional profiles, comma-separated ({'/'.join(Profile)})",
                default=",".join(options.profiles),
                show_default=bool(options.profiles),
            )
        )
        chosen = sorted({item.strip() for item in answer.split(",") if item.strip()})
        unknown = [item for item in chosen if item not in tuple(Profile)]
        if not unknown:
            break
        render.problem(f"unknown profile: {', '.join(unknown)}")
    return options.model_copy(
        update={
            "name": name,
            "backend": Backend(backend),
            # Keep the automatic choice, so init still reports a busy default port.
            "port": None if options.port is None and port == suggested_port else port,
            "client_url": None if client_url == DEFAULT_CLIENT_URL else client_url,
            "qdash_version": version,
            "admin_username": username,
            "profiles": tuple(Profile(item) for item in chosen),
        }
    )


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
        bool, typer.Option(help="Non-interactive quickstart: fake backend, generated secrets.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Accept defaults without asking.")
    ] = False,
    backend: Annotated[
        Backend | None, typer.Option(help="qubex for hardware, fake for the virtual device.")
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
    qdash_version: Annotated[str, typer.Option(help="Image tag of the qdash-* images.")] = "latest",
    profile: Annotated[
        list[Profile] | None,
        typer.Option(help="Enable an optional Compose profile; repeatable."),
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite compose.yaml and .env.")] = False,
) -> None:
    """Create compose.yaml and .env with generated passwords in DIR."""

    def action(state: AppState, render: Renderer) -> int:
        options = InitOptions(
            directory=directory,
            name=name,
            local=local,
            backend=backend,
            port=port,
            client_url=client_url,
            qdash_version=qdash_version,
            profiles=tuple(profile or ()),
            force=force,
        )
        if state.is_tty and not local and not yes:
            ensure_writable(directory, force=force)
            options = _ask(options, state, render)
        render.init(run_init(options, state.runtime))
        return ExitCode.OK

    _execute(ctx, action)


@app.command()
def doctor(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    json_output: Annotated[bool, typer.Option("--json", help="Print the results as JSON.")] = False,
    strict: Annotated[bool, typer.Option(help="Exit 1 on warnings too.")] = False,
) -> None:
    """Check Docker, compose.yaml, and .env in DIR. Exits 1 on a failed check."""

    def action(state: AppState, render: Renderer) -> int:
        report = run_doctor(DoctorOptions(directory=directory, strict=strict), state.runtime)
        if json_output:
            render.json(report)
        else:
            render.doctor(report)
        return ExitCode.OK if report.ok else ExitCode.ERROR

    _execute(ctx, action)


@app.command()
def up(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    wait: WaitOption = True,
    timeout: TimeoutOption = DEFAULT_TIMEOUT,
) -> None:
    """Start QDash in DIR and wait until the API is healthy."""

    def action(state: AppState, render: Renderer) -> int:
        options = UpOptions(directory=directory, wait=wait, timeout=timeout)
        result = run_up(options, state.runtime, render)
        render.up(result)
        return result.exit_code

    _execute(ctx, action)


@app.command()
def down(
    ctx: typer.Context,
    directory: DirArgument = Path(),
    volumes: Annotated[
        bool, typer.Option(help="Also remove named volumes (not the data directories).")
    ] = False,
) -> None:
    """Stop QDash in DIR."""
    _execute(
        ctx,
        lambda state, _render: (
            run_down(DownOptions(directory=directory, volumes=volumes), state.runtime).exit_code
        ),
    )


@app.command()
def status(ctx: typer.Context, directory: DirArgument = Path()) -> None:
    """Show the services of DIR (docker compose ps)."""
    _execute(
        ctx,
        lambda state, _render: (
            run_status(StatusOptions(directory=directory), state.runtime).exit_code
        ),
    )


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
    """Show service logs."""
    options = LogsOptions(directory=directory, service=service, follow=follow, tail=tail)
    _execute(ctx, lambda state, _render: run_logs(options, state.runtime).exit_code)


def ls(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json", help="Print the list as JSON.")] = False,
) -> None:
    """List the QDash installations on this host (alias: list)."""

    def action(state: AppState, render: Renderer) -> int:
        render.instances(run_ls(LsOptions(), state.runtime), as_json=json_output)
        return ExitCode.OK

    _execute(ctx, action)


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
    dry_run: Annotated[bool, typer.Option(help="Print the steps without running them.")] = False,
    stop_writers: Annotated[
        bool,
        typer.Option(
            help="Stop the running API and worker during the dump and start them again after."
        ),
    ] = True,
) -> None:
    """Back up .env, compose.yaml, and MongoDB into BACKUPS/<YYYYMMDD-HHMMSS>/.

    The mongo service must be running.
    """

    def action(state: AppState, render: Renderer) -> int:
        options = BackupOptions(
            directory=directory, out=out, dry_run=dry_run, stop_writers=stop_writers
        )
        render.backup(run_backup(options, state.runtime, render))
        return ExitCode.OK

    _execute(ctx, action)


@app.command()
def upgrade(
    ctx: typer.Context,
    to: Annotated[str, typer.Option(metavar="VERSION", help="Target image tag, such as 1.2.3.")],
    directory: DirArgument = Path(),
    skip_backup: Annotated[bool, typer.Option(help="Do not back up first.")] = False,
    dry_run: Annotated[
        bool, typer.Option(help="Print the plan without changing anything.")
    ] = False,
    wait: WaitOption = True,
    timeout: TimeoutOption = DEFAULT_TIMEOUT,
) -> None:
    """Back up, set QDASH_VERSION to a new tag, pull, and restart. MONGO_VERSION stays."""

    def action(state: AppState, render: Renderer) -> int:
        options = UpgradeOptions(
            directory=directory,
            to=to,
            skip_backup=skip_backup,
            dry_run=dry_run,
            wait=wait,
            timeout=timeout,
        )
        render.upgrade_plan(plan_upgrade(options, state.runtime))
        result = run_upgrade(options, state.runtime, render)
        render.upgrade(result, dry_run=dry_run)
        return result.exit_code

    _execute(ctx, action)
