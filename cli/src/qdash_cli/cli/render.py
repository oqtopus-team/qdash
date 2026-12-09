"""Rich output for every command: tables, messages, and ``--json`` documents.

Text is never parsed as Rich markup, so values such as ``[::]:5714`` print as they are.
"""

from collections.abc import Sequence

from pydantic import BaseModel, TypeAdapter
from rich.console import Console
from rich.table import Table
from rich.text import Text

from qdash_cli.domain.enums import CheckStatus
from qdash_cli.domain.models import (
    DEFAULT_UI_PORT,
    BackupResult,
    DoctorReport,
    InitResult,
    InstanceSummary,
    StartupFailure,
    UpgradePlan,
    UpgradeResult,
    UpResult,
)

_STATUS_STYLE = {
    CheckStatus.OK: "green",
    CheckStatus.WARN: "yellow",
    CheckStatus.FAIL: "bold red",
}
_INSTANCES = TypeAdapter(list[InstanceSummary])


def _console(*, stderr: bool) -> Console:
    return Console(stderr=stderr, markup=False, emoji=False, highlight=False)


class Renderer:
    """Writes results to standard output and problems to standard error."""

    def __init__(self, out: Console | None = None, err: Console | None = None) -> None:
        """Use the given consoles, or ones bound to this process's streams."""
        self.out = out or _console(stderr=False)
        self.err = err or _console(stderr=True)

    def line(self, message: str = "") -> None:
        """Write one line to standard output."""
        self.out.out(message)

    def info(self, message: str) -> None:
        """Write a progress message."""
        self.out.out(message)

    def warning(self, message: str) -> None:
        """Write ``warning: <message>`` to standard error."""
        self.err.out(f"warning: {message}", style="yellow")

    def error(self, message: str) -> None:
        """Write ``error: <message>`` to standard error."""
        self.err.out(f"error: {message}", style="bold red")

    def problem(self, message: str) -> None:
        """Write a line of failure detail to standard error."""
        self.err.out(message)

    def table(self, table: Table) -> None:
        """Print ``table`` without the trailing spaces Rich pads each row with."""
        with self.out.capture() as capture:
            self.out.print(table)
        for row in capture.get().splitlines():
            self.out.out(row.rstrip())

    def json(self, model: BaseModel) -> None:
        """Write ``model`` as indented JSON."""
        self.out.out(model.model_dump_json(indent=2, by_alias=True))

    def init(self, result: InitResult) -> None:
        """Summarize a new installation; this is the only place the password appears."""
        for warning in result.warnings:
            self.warning(warning)
        self.line(f"Created {result.compose_path}")
        self.line(f"Created {result.env_path} (mode 600)")
        self.line(f"Created data directories: {', '.join(result.data_dirs)}")
        self.line()
        self.line(f"Compose project (ENV): {result.env_name}")
        self.line(
            f"Backend: {result.backend}   UI port: {result.ui_port}   "
            f"Image tag: {result.qdash_version}"
        )
        if result.busy_default_port:
            self.line(f"Port {DEFAULT_UI_PORT} was busy, so UI_PORT is {result.ui_port}.")
        if result.profiles:
            self.line(f"Profiles: {', '.join(result.profiles)}")
        self.line()
        self.line("Administrator account (shown once; it is also stored in .env):")
        self.line(f"  username: {result.admin_username}")
        self.line(f"  password: {result.admin_password.get_secret_value()}")
        self.line()
        if result.backend == "qubex":
            self.line("Put your qubex configuration in qubex-config/ (or set CONFIG_PATH in .env).")
        if "tunnel" in result.profiles:
            self.line("Set TUNNEL_TOKEN in .env for the Cloudflare Tunnel.")
        if "agent" in result.profiles:
            self.line("Set an AI model key or endpoint in .env, such as ANTHROPIC_API_KEY.")
        self.line("Next steps:")
        self.line(f"  qdash doctor {result.directory}")
        self.line(f"  qdash up {result.directory}")

    def doctor(self, report: DoctorReport) -> None:
        """Show the checks as a table."""
        table = Table(box=None, pad_edge=False, header_style="bold")
        table.add_column("STATUS", no_wrap=True)
        table.add_column("CHECK", no_wrap=True)
        table.add_column("DETAIL", overflow="fold")
        for check in report.checks:
            status = Text(check.status.upper(), style=_STATUS_STYLE[check.status])
            table.add_row(status, Text(check.name), Text(check.detail))
        self.table(table)
        self.line()
        self.line("All checks passed." if report.ok else "Some checks need attention.")

    def instances(self, instances: Sequence[InstanceSummary], *, as_json: bool) -> None:
        """Show the installations as a table or JSON."""
        if as_json:
            self.out.out(_INSTANCES.dump_json(list(instances), indent=2).decode())
            return
        if not instances:
            self.line("No QDash installations found. Create one with `qdash init`.")
            return
        table = Table(box=None, pad_edge=False, header_style="bold")
        for header in ("NAME", "STATUS", "VERSION", "BACKEND", "PORT"):
            table.add_column(header, no_wrap=True)
        table.add_column("DIRECTORY", overflow="fold")
        for item in instances:
            table.add_row(
                *(
                    Text(value)
                    for value in (
                        item.name,
                        item.status,
                        item.version,
                        item.backend,
                        item.port,
                        item.directory,
                    )
                )
            )
        self.table(table)

    def startup_failure(self, failure: StartupFailure) -> None:
        """Show the API log and the hints that match it."""
        self.problem(f"{failure.reason} Last 50 lines of `docker compose logs api`:")
        self.problem(failure.logs or "(no output)")
        for hint in failure.hints:
            self.problem(f"hint: {hint}")
        self.problem(
            "hint: `qdash status` shows each service; `qdash logs api -f` follows the API log."
        )

    def up(self, result: UpResult) -> None:
        """Report the outcome of ``qdash up``."""
        if result.failure is not None:
            self.startup_failure(result.failure)
        elif result.healthy is True:
            self.line("QDash is up.")

    def backup(self, result: BackupResult) -> None:
        """List the steps of a ``--dry-run`` backup; a real one reports through events."""
        plan = result.plan
        if result.executed:
            return
        self.line(f"[dry-run] mkdir -m 700 {plan.target}")
        self.line(f"[dry-run] copy .env -> {plan.env_copy}")
        self.line(f"[dry-run] copy compose.yaml -> {plan.compose_copy}")
        if plan.stop_writers:
            self.line(f"[dry-run] stop those of {', '.join(plan.writer_services)} that run:")
            self.line(f"[dry-run]   {plan.stop_display}")
        self.line(f"[dry-run] {plan.dump_display}")
        if plan.stop_writers:
            self.line(f"[dry-run] start the stopped services again: {plan.start_display}")

    def upgrade_plan(self, plan: UpgradePlan) -> None:
        """Show the version change; ``MONGO_VERSION`` stays as it is."""
        self.line(f"QDASH_VERSION: {plan.previous_version} -> {plan.target_version}")
        self.line(f"MONGO_VERSION: {plan.mongo_version} (unchanged; upgrade MongoDB separately)")

    def upgrade(self, result: UpgradeResult, *, dry_run: bool) -> None:
        """Report an upgrade, or list its steps for ``--dry-run``."""
        plan = result.plan
        if dry_run:
            self.line("[dry-run] Planned steps:")
            if plan.backup is None:
                self.line("[dry-run] skip the backup (--skip-backup)")
            else:
                self.backup(BackupResult(plan=plan.backup, executed=False))
            self.line(
                f"[dry-run] .env: -QDASH_VERSION={plan.previous_version} "
                f"+QDASH_VERSION={plan.target_version}"
            )
            self.line(f"[dry-run] {plan.pull_display}")
            self.line(f"[dry-run] {plan.up_display}")
            if plan.wait:
                self.line("[dry-run] wait for the API health check")
            return
        if result.error is not None:
            self.problem(result.error)
        if result.failure is not None:
            self.startup_failure(result.failure)
        if result.rollback:
            self.problem("To roll back:")
            for number, step in enumerate(result.rollback, start=1):
                self.problem(f"  {number}. {step}")
        if result.exit_code == 0:
            self.line(f"Upgraded QDash from {plan.previous_version} to {plan.target_version}.")
