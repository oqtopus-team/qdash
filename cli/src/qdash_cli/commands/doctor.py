"""``qdash doctor``: check the host and the installation before ``qdash up``."""

from __future__ import annotations

import json
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from qdash_cli.compose_ls import ComposeProject, list_compose_projects, name_conflict
from qdash_cli.env import compose_profiles, expand, parse_env, parse_port, placeholder_keys
from qdash_cli.project import DEFAULT_ENV_NAME, Project, validate_env_name

if TYPE_CHECKING:
    import argparse

    from qdash_cli.context import CliContext

Status = Literal["ok", "warn", "fail"]
AI_SETTINGS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_COMPATIBLE_BASE_URL_CHAT",
)


@dataclass(frozen=True)
class Check:
    """The outcome of one check; ``detail`` never contains a secret value."""

    name: str
    status: Status
    detail: str


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``doctor`` subcommand."""
    parser = subparsers.add_parser(
        "doctor",
        help="check Docker and the installation settings",
        description="Check Docker, compose.yaml, and .env in DIR. Exits 1 on a failed check.",
    )
    parser.add_argument("dir", nargs="?", default=".", help="installation directory (default: .)")
    parser.add_argument("--json", action="store_true", help="print the results as JSON")
    parser.add_argument("--strict", action="store_true", help="exit 1 on warnings too")


def _docker_checks(ctx: CliContext) -> list[Check]:
    docker = ctx.runner.which("docker")
    if docker is None:
        return [Check("docker", "fail", "docker not found on PATH; install Docker Engine")]
    checks = [Check("docker", "ok", docker)]
    info = ctx.runner.run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if info.ok:
        checks.append(Check("docker daemon", "ok", f"server {info.stdout.strip()}"))
    else:
        checks.append(
            Check("docker daemon", "fail", "cannot reach the Docker daemon; is it running?")
        )
    compose = ctx.runner.run(["docker", "compose", "version", "--short"])
    if compose.ok:
        checks.append(Check("docker compose", "ok", compose.stdout.strip()))
    else:
        checks.append(Check("docker compose", "fail", "the Docker Compose v2 plugin is missing"))
    return checks


def _name_check(
    project: Project, env: dict[str, str], projects: list[ComposeProject] | None
) -> Check:
    # compose.yaml sets `name: ${ENV:-qdash}`.
    name = expand(env.get("ENV", ""), env) or DEFAULT_ENV_NAME
    if not validate_env_name(name):
        return Check(
            "ENV",
            "fail",
            f"{name!r} is not a valid Compose project name; use lowercase letters, digits, "
            "'-' and '_', starting with a letter or digit",
        )
    other = None if projects is None else name_conflict(projects, name, project)
    if other is not None and other.directory is None:
        return Check(
            "ENV",
            "warn",
            f"Compose project {name!r} is registered without a Compose file path; "
            "cannot tell whether it is this installation",
        )
    if other is not None:
        where = other.directory
        return Check(
            "ENV",
            "fail",
            f"Compose project {name!r} is already registered at {where}; set a unique ENV in .env",
        )
    return Check("ENV", "ok", f"Compose project {name!r}")


def _port_check(
    ctx: CliContext, project: Project, env: dict[str, str], projects: list[ComposeProject] | None
) -> Check:
    port = parse_port(expand(env.get("UI_PORT", "5714"), env))
    if port is None:
        return Check("UI_PORT", "fail", f"invalid value {env.get('UI_PORT', '')!r}")
    if not ctx.port_in_use(port):
        return Check("UI_PORT", "ok", f"port {port} is free")
    if projects is None:
        return Check(
            "UI_PORT",
            "warn",
            f"port {port} is in use; Docker is unreachable, so its owner is unknown",
        )
    if any(p.running and p.belongs_to(project) for p in projects):
        return _published_port_check(ctx, project, port)
    return Check(
        "UI_PORT",
        "fail",
        f"port {port} is in use by another process or installation; "
        "set a different UI_PORT in .env",
    )


def published_port(output: str) -> int | None:
    """Return the host port in ``docker compose port`` output such as ``[::]:5714``."""
    for line in output.splitlines():
        _, sep, port = line.strip().rpartition(":")
        if sep:
            return parse_port(port)
    return None


def _published_port_check(ctx: CliContext, project: Project, port: int) -> Check:
    # The stack is running, but its caddy may publish another port than UI_PORT says
    # (.env edited since `up`), leaving UI_PORT to some other process.
    result = ctx.runner.run(project.compose("port", "caddy", "80"), cwd=project.root)
    if not result.ok:
        return Check(
            "UI_PORT",
            "warn",
            f"port {port} is in use; Docker could not confirm that this installation holds it",
        )
    if published_port(result.stdout) == port:
        return Check("UI_PORT", "ok", f"port {port} is in use by this installation")
    return Check(
        "UI_PORT",
        "fail",
        f"port {port} is in use by another process or installation; "
        "set a different UI_PORT in .env",
    )


def _env_checks(
    ctx: CliContext,
    project: Project,
    env: dict[str, str],
    projects: list[ComposeProject] | None,
) -> list[Check]:
    checks: list[Check] = [_name_check(project, env, projects)]
    mode = stat.S_IMODE(project.env_path.stat().st_mode)
    if mode & 0o077:
        checks.append(Check(".env permissions", "warn", f"mode {mode:o}; run chmod 600 .env"))
    else:
        checks.append(Check(".env permissions", "ok", f"mode {mode:o}"))

    placeholders = placeholder_keys(env)
    if placeholders:
        checks.append(Check("secrets", "fail", f"still 'change-me': {', '.join(placeholders)}"))
    else:
        checks.append(Check("secrets", "ok", "no change-me placeholders"))

    mongo_version = env.get("MONGO_VERSION", "")
    if mongo_version:
        checks.append(Check("MONGO_VERSION", "ok", mongo_version))
    else:
        checks.append(
            Check("MONGO_VERSION", "fail", "required; set the release your data was written by")
        )

    checks.append(_port_check(ctx, project, env, projects))

    profiles = compose_profiles(env)
    if "tunnel" in profiles:
        if env.get("TUNNEL_TOKEN", ""):
            checks.append(Check("tunnel profile", "ok", "TUNNEL_TOKEN is set"))
        else:
            checks.append(Check("tunnel profile", "fail", "TUNNEL_TOKEN is empty"))
    if "agent" in profiles:
        if any(env.get(key, "") for key in AI_SETTINGS):
            checks.append(Check("agent profile", "ok", "an AI key or endpoint is set"))
        else:
            checks.append(Check("agent profile", "fail", f"set one of {', '.join(AI_SETTINGS)}"))

    if env.get("DEFAULT_BACKEND", "qubex") == "qubex":
        checks.append(_config_check(project, env))
    return checks


def _config_check(project: Project, env: dict[str, str]) -> Check:
    configured = expand(env.get("CONFIG_PATH", "") or "./qubex-config", env)
    path = Path(configured).expanduser()
    if not path.is_absolute():
        path = project.root / path
    if not path.is_dir():
        return Check(
            "CONFIG_PATH", "fail", f"{path} does not exist (required by the qubex backend)"
        )
    if not any(path.iterdir()):
        return Check("CONFIG_PATH", "warn", f"{path} is empty; add your qubex configuration")
    return Check("CONFIG_PATH", "ok", str(path))


def run_checks(ctx: CliContext, project: Project) -> list[Check]:
    """Run every check for ``project``."""
    checks = _docker_checks(ctx)
    daemon_ok = any(c.name == "docker daemon" and c.status == "ok" for c in checks)
    projects = list_compose_projects(ctx) if daemon_ok else None
    for path in (project.compose_path, project.env_path):
        exists = path.is_file()
        checks.append(
            Check(
                path.name, "ok" if exists else "fail", str(path) if exists else f"{path} not found"
            )
        )
    if not project.env_path.is_file():
        return checks
    env = parse_env(project.env_path.read_text(encoding="utf-8"))
    checks.extend(_env_checks(ctx, project, env, projects))
    if checks[0].status == "ok" and project.compose_path.is_file():
        checks.append(_compose_config_check(ctx, project))
    return checks


def _compose_config_check(ctx: CliContext, project: Project) -> Check:
    result = ctx.runner.run(project.compose("config", "--quiet"), cwd=project.root)
    if result.ok:
        return Check("compose config", "ok", "compose.yaml and .env resolve")
    lines = (result.stderr or result.stdout).strip().splitlines()
    return Check(
        "compose config", "fail", lines[-1] if lines else f"exit status {result.returncode}"
    )


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    """Print the check results and return 1 when a check failed."""
    project = Project.at(args.dir)
    checks = run_checks(ctx, project)
    failed = any(check.status == "fail" for check in checks)
    warned = any(check.status == "warn" for check in checks)
    passed = not failed and not (args.strict and warned)
    if args.json:
        payload = {"dir": str(project.root), "ok": passed, "checks": [asdict(c) for c in checks]}
        ctx.out(json.dumps(payload, indent=2))
    else:
        width = max(len(check.name) for check in checks)
        for check in checks:
            ctx.out(f"{check.status.upper():<4}  {check.name:<{width}}  {check.detail}")
        ctx.out()
        ctx.out("All checks passed." if passed else "Some checks need attention.")
    return 0 if passed else 1
