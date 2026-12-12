"""``qdash self-update``: replace the installed qdash-cli with a newer release via uv."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import SelfUpdatePlan, SelfUpdateResult
from qdash_cli.domain.versions import is_newer, parse_version
from qdash_cli.usecases.update_check import check_for_update, remember_installed

if TYPE_CHECKING:
    from qdash_cli.domain.models import SelfUpdateOptions
    from qdash_cli.infra.runtime import RuntimeContext

PACKAGE = "qdash-cli"
MANUAL_STEPS = (
    "install uv (https://docs.astral.sh/uv/) and run `uv tool install --upgrade qdash-cli`, "
    "or upgrade the environment qdash-cli was installed into with "
    "`pip install --upgrade qdash-cli`"
)


def _target(options: SelfUpdateOptions, runtime: RuntimeContext, current: str) -> str | None:
    if options.version is not None:
        if parse_version(options.version) is None:
            raise CliError(f"invalid version {options.version!r}; use a PEP 440 version")
        return options.version
    # A fresh lookup: someone asking to update wants today's answer, not yesterday's.
    check = check_for_update(runtime, current, use_cache=False)
    if check.source == "unavailable":
        raise CliError(
            "cannot reach PyPI to find the latest qdash-cli; check the network or pass "
            "--version <VERSION>"
        )
    return check.latest_version


def plan_self_update(current: str, target: str, *, pinned: bool) -> SelfUpdatePlan:
    """Return the uv command that installs ``target``."""
    command = (
        ("uv", "tool", "install", "--upgrade", f"{PACKAGE}=={target}")
        if pinned
        else ("uv", "tool", "upgrade", PACKAGE)
    )
    return SelfUpdatePlan(
        current_version=current,
        target_version=target,
        command=command,
        command_display=shlex.join(command),
    )


def run_self_update(
    options: SelfUpdateOptions, runtime: RuntimeContext, current: str
) -> SelfUpdateResult:
    """Check for, plan, or install a qdash-cli release; ``current`` is the running version."""
    target = _target(options, runtime, current)
    available = target is not None and is_newer(target, current)
    base = SelfUpdateResult(
        current_version=current,
        latest_version=target,
        update_available=available,
        dry_run=options.dry_run,
    )
    # --version installs that release even when it is not newer, such as a rollback.
    if options.check or target is None or (options.version is None and not available):
        return base
    if runtime.runner.which("uv") is None:
        raise CliError(f"uv is not on PATH, so qdash-cli cannot update itself; {MANUAL_STEPS}")
    plan = plan_self_update(current, target, pinned=options.version is not None)
    if options.dry_run:
        return base.model_copy(update={"plan": plan})
    code = runtime.runner.run_interactive(list(plan.command))
    if code != 0:
        raise CliError(
            f"`{plan.command_display}` failed with exit status {code}; if qdash-cli was not "
            f"installed with uv, {MANUAL_STEPS}"
        )
    remember_installed(runtime, target)
    return base.model_copy(update={"plan": plan, "updated": True})
