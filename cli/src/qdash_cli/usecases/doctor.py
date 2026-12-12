"""``qdash doctor``: check the host and the installation before ``qdash up``."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from qdash_cli.domain.enums import Backend, CheckStatus, EnvKey, Profile
from qdash_cli.domain.models import (
    AI_SETTINGS,
    DoctorCheck,
    DoctorOptions,
    DoctorReport,
    EnvConfig,
    validate_env_name,
)
from qdash_cli.infra.docker import (
    ComposeProject,
    list_compose_projects,
    name_conflict,
    published_caddy_ports,
)
from qdash_cli.infra.project import Project

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash_cli.infra.runtime import RuntimeContext

OK, WARN, FAIL = CheckStatus.OK, CheckStatus.WARN, CheckStatus.FAIL

# Override files QDash reads as a mapping of settings; another root breaks the service.
MAPPING_CONFIGS = (
    "app/plugins.yaml",
    "app/settings.yaml",
    "app/workflow.yaml",
    "domain/metrics.yaml",
    "agent/config.yaml",
    "agent/chat.yaml",
    "agent/evaluation.yaml",
    "agent/classifier.yaml",
)
OVERRIDE_CHECK = "config overrides"
YAML_SUFFIXES = frozenset({".yaml", ".yml"})


def _docker_checks(runtime: RuntimeContext) -> list[DoctorCheck]:
    docker = runtime.runner.which("docker")
    if docker is None:
        return [
            DoctorCheck(
                name="docker", status=FAIL, detail="docker not found on PATH; install Docker Engine"
            )
        ]
    checks = [DoctorCheck(name="docker", status=OK, detail=docker)]
    info = runtime.runner.run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if info.ok:
        checks.append(
            DoctorCheck(name="docker daemon", status=OK, detail=f"server {info.stdout.strip()}")
        )
    else:
        checks.append(
            DoctorCheck(
                name="docker daemon",
                status=FAIL,
                detail="cannot reach the Docker daemon; is it running?",
            )
        )
    compose = runtime.runner.run(["docker", "compose", "version", "--short"])
    if compose.ok:
        checks.append(DoctorCheck(name="docker compose", status=OK, detail=compose.stdout.strip()))
    else:
        checks.append(
            DoctorCheck(
                name="docker compose", status=FAIL, detail="the Docker Compose v2 plugin is missing"
            )
        )
    return checks


def _name_check(
    project: Project, config: EnvConfig, projects: list[ComposeProject] | None
) -> DoctorCheck:
    # compose.yaml sets `name: ${ENV:-qdash}`.
    name = config.env_name
    if not validate_env_name(name):
        return DoctorCheck(
            name="ENV",
            status=FAIL,
            detail=f"{name!r} is not a valid Compose project name; use lowercase letters, "
            "digits, '-' and '_', starting with a letter or digit",
        )
    other = None if projects is None else name_conflict(projects, name, project)
    if other is not None and other.directory is None:
        return DoctorCheck(
            name="ENV",
            status=WARN,
            detail=f"Compose project {name!r} is registered without a Compose file path; "
            "cannot tell whether it is this installation",
        )
    if other is not None:
        return DoctorCheck(
            name="ENV",
            status=FAIL,
            detail=f"Compose project {name!r} is already registered at {other.directory}; "
            "set a unique ENV in .env",
        )
    return DoctorCheck(name="ENV", status=OK, detail=f"Compose project {name!r}")


def _busy_port(port: int) -> DoctorCheck:
    return DoctorCheck(
        name="UI_PORT",
        status=FAIL,
        detail=f"port {port} is in use by another process or installation; "
        "set a different UI_PORT in .env",
    )


def _port_check(
    runtime: RuntimeContext,
    project: Project,
    config: EnvConfig,
    projects: list[ComposeProject] | None,
) -> DoctorCheck:
    port = config.ui_port
    if port is None:
        return DoctorCheck(
            name="UI_PORT", status=FAIL, detail=f"invalid value {config.raw_ui_port!r}"
        )
    if not runtime.port_in_use(port):
        return DoctorCheck(name="UI_PORT", status=OK, detail=f"port {port} is free")
    if projects is None:
        return DoctorCheck(
            name="UI_PORT",
            status=WARN,
            detail=f"port {port} is in use; Docker is unreachable, so its owner is unknown",
        )
    if not any(p.running and p.belongs_to(project) for p in projects):
        return _busy_port(port)
    # The stack is running, but its caddy may publish another port than UI_PORT says
    # (.env edited since `up`), leaving UI_PORT to some other process.
    published = published_caddy_ports(runtime, project)
    if published is None:
        return DoctorCheck(
            name="UI_PORT",
            status=WARN,
            detail=f"port {port} is in use; Docker could not confirm that this installation holds it",
        )
    if port in published:
        return DoctorCheck(
            name="UI_PORT", status=OK, detail=f"port {port} is in use by this installation"
        )
    return _busy_port(port)


def _config_check(project: Project, config: EnvConfig) -> DoctorCheck:
    path = Path(config.config_path).expanduser()
    if not path.is_absolute():
        path = project.root / path
    try:
        exists = path.is_dir()
        empty = exists and not any(path.iterdir())
    except OSError as err:
        return DoctorCheck(
            name="CONFIG_PATH", status=FAIL, detail=f"cannot read {path}: {err.strerror or err}"
        )
    if not exists:
        return DoctorCheck(
            name="CONFIG_PATH",
            status=FAIL,
            detail=f"{path} does not exist (required by the qubex backend)",
        )
    if empty:
        return DoctorCheck(
            name="CONFIG_PATH", status=WARN, detail=f"{path} is empty; add your qubex configuration"
        )
    return DoctorCheck(name="CONFIG_PATH", status=OK, detail=str(path))


def _yaml_problem(path: Path, relative: str) -> str | None:
    """Why an override file cannot be used, or None; never quotes the file's text."""
    try:
        data: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as err:
        return f"{relative}: cannot read: {err.__class__.__name__}"
    except yaml.YAMLError as err:
        if isinstance(err, yaml.MarkedYAMLError) and err.problem_mark is not None:
            return f"{relative}: invalid YAML at line {err.problem_mark.line + 1}"
        return f"{relative}: invalid YAML"
    except ValueError:
        # PyYAML builds values such as dates itself; `date: 2026-99-99` fails there.
        return f"{relative}: invalid YAML value"
    if relative in MAPPING_CONFIGS and data is not None and not isinstance(data, dict):
        return f"{relative}: must hold a mapping of settings, not a {type(data).__name__}"
    return None


def _yaml_files(directory: Path) -> list[Path]:
    """Every YAML file under ``directory``; raises the first directory that cannot be read."""
    errors: list[OSError] = []
    files: list[Path] = []
    # Unlike Path.rglob, os.walk reports a directory it cannot list instead of skipping it.
    for root, _dirs, names in os.walk(directory, onerror=errors.append):
        files.extend(
            path
            for name in names
            if (path := Path(root) / name).suffix in YAML_SUFFIXES and path.is_file()
        )
    if errors:
        raise errors[0]
    return sorted(files)


def _override_check(project: Project, config: EnvConfig, environ: Mapping[str, str]) -> DoctorCheck:
    """Check the configuration override directory the services mount at /app/config.d."""
    directory = project.host_path(config.effective_config_override_path(environ))
    if not directory.exists():
        return DoctorCheck(
            name=OVERRIDE_CHECK,
            status=WARN,
            detail=f"{directory} does not exist; create it before `qdash up`, or Docker creates "
            "it owned by root (`qdash init` and `qdash upgrade` create it)",
        )
    if not directory.is_dir():
        return DoctorCheck(
            name=OVERRIDE_CHECK, status=FAIL, detail=f"{directory} is not a directory"
        )
    try:
        files = _yaml_files(directory)
    except OSError as err:
        return DoctorCheck(
            name=OVERRIDE_CHECK,
            status=FAIL,
            detail=f"cannot read {err.filename or directory}: {err.strerror or err}",
        )
    problems = [
        problem
        for path in files
        if (problem := _yaml_problem(path, path.relative_to(directory).as_posix())) is not None
    ]
    if (directory / "app/backend.yaml").exists() and not (directory / "app/plugins.yaml").exists():
        problems.append("app/backend.yaml is the legacy name; rename it to app/plugins.yaml")
    if problems:
        return DoctorCheck(name=OVERRIDE_CHECK, status=FAIL, detail="; ".join(problems))
    return DoctorCheck(
        name=OVERRIDE_CHECK, status=OK, detail=f"{directory} ({len(files)} YAML file(s))"
    )


def _env_checks(
    runtime: RuntimeContext,
    project: Project,
    config: EnvConfig,
    projects: list[ComposeProject] | None,
) -> list[DoctorCheck]:
    checks = [_name_check(project, config, projects)]
    mode = stat.S_IMODE(project.env_path.stat().st_mode)
    if mode & 0o077:
        checks.append(
            DoctorCheck(
                name=".env permissions", status=WARN, detail=f"mode {mode:o}; run chmod 600 .env"
            )
        )
    else:
        checks.append(DoctorCheck(name=".env permissions", status=OK, detail=f"mode {mode:o}"))

    if config.placeholder_keys:
        keys = ", ".join(config.placeholder_keys)
        checks.append(DoctorCheck(name="secrets", status=FAIL, detail=f"still 'change-me': {keys}"))
    else:
        checks.append(DoctorCheck(name="secrets", status=OK, detail="no change-me placeholders"))

    if config.mongo_version:
        checks.append(DoctorCheck(name="MONGO_VERSION", status=OK, detail=config.mongo_version))
    else:
        checks.append(
            DoctorCheck(
                name="MONGO_VERSION",
                status=FAIL,
                detail="required; set the release your data was written by",
            )
        )

    checks.append(_port_check(runtime, project, config, projects))

    if Profile.TUNNEL in config.profiles:
        if config.tunnel_token_set:
            checks.append(
                DoctorCheck(name="tunnel profile", status=OK, detail="TUNNEL_TOKEN is set")
            )
        else:
            checks.append(
                DoctorCheck(name="tunnel profile", status=FAIL, detail="TUNNEL_TOKEN is empty")
            )
    if Profile.AGENT in config.profiles:
        if config.ai_configured:
            checks.append(
                DoctorCheck(name="agent profile", status=OK, detail="an AI key or endpoint is set")
            )
        else:
            keys = ", ".join(AI_SETTINGS)
            checks.append(
                DoctorCheck(name="agent profile", status=FAIL, detail=f"set one of {keys}")
            )

    if config.backend == Backend.QUBEX:
        checks.append(_config_check(project, config))
    checks.append(_override_check(project, config, runtime.environ))
    if config.raw.get(EnvKey.COPILOT_CONFIG_PATH, ""):
        checks.append(
            DoctorCheck(
                name=EnvKey.COPILOT_CONFIG_PATH,
                status=WARN,
                detail="deprecated; rename it to AGENT_CONFIG_PATH in .env",
            )
        )
    return checks


def _compose_config_check(
    runtime: RuntimeContext, project: Project, config: EnvConfig
) -> DoctorCheck:
    argv = project.compose("config", "--quiet", project_name=config.env_name)
    result = runtime.runner.run(argv, cwd=project.root)
    if result.ok:
        return DoctorCheck(name="compose config", status=OK, detail="compose.yaml and .env resolve")
    # Compose quotes the offending .env text, such as an unclosed quote around a secret,
    # so its message is not repeated here.
    return DoctorCheck(
        name="compose config",
        status=FAIL,
        detail="compose.yaml or .env failed validation; run 'docker compose config' "
        "locally to inspect",
    )


def run_checks(runtime: RuntimeContext, project: Project) -> list[DoctorCheck]:
    """Run every check for ``project``."""
    checks = _docker_checks(runtime)
    daemon_ok = any(c.name == "docker daemon" and c.status == OK for c in checks)
    projects = list_compose_projects(runtime) if daemon_ok else None
    for path in (project.compose_path, project.env_path):
        if path.is_file():
            checks.append(DoctorCheck(name=path.name, status=OK, detail=str(path)))
        else:
            checks.append(DoctorCheck(name=path.name, status=FAIL, detail=f"{path} not found"))
    if not project.env_path.is_file():
        return checks
    try:
        config = EnvConfig.from_text(project.env_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as err:
        strerror = err.strerror if isinstance(err, OSError) else None
        reason = strerror if strerror is not None else str(err)
        checks.append(
            DoctorCheck(name=".env readable", status=FAIL, detail=f"cannot read .env: {reason}")
        )
        return checks
    if daemon_ok and projects is None:
        checks.append(
            DoctorCheck(
                name="compose projects",
                status=WARN,
                detail="Compose project discovery failed (`docker compose ls` failed or "
                "printed unreadable output), so ENV collisions could not be verified",
            )
        )
    checks.extend(_env_checks(runtime, project, config, projects))
    if checks[0].status == OK and project.compose_path.is_file():
        checks.append(_compose_config_check(runtime, project, config))
    return checks


def run_doctor(options: DoctorOptions, runtime: RuntimeContext) -> DoctorReport:
    """Check ``options.directory``; the report is not ok on a failure, or a warning if strict."""
    project = Project.at(options.directory)
    checks = run_checks(runtime, project)
    failed = any(check.status == FAIL for check in checks)
    warned = any(check.status == WARN for check in checks)
    return DoctorReport(
        directory=project.root,
        ok=not failed and not (options.strict and warned),
        checks=tuple(checks),
    )
