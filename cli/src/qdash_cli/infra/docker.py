"""Docker Compose on this host: other projects, published ports, and API health.

Several installations can share one host only when each has its own Compose project name
(``ENV``) and UI port; these helpers let use cases see the other installations.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from qdash_cli.domain.env import parse_port
from qdash_cli.domain.models import DEFAULT_UI_PORT, EnvConfig, ServiceStatus, StartupFailure

if TYPE_CHECKING:
    from qdash_cli.domain.events import Events
    from qdash_cli.infra.project import Project
    from qdash_cli.infra.runtime import RuntimeContext

COMPOSE_LS = ("docker", "compose", "ls", "--all", "--format", "json")
# Image names that only a QDash compose.yaml references.
QDASH_MARKERS = ("qdash-api", "qdash-ui")
# Lines of `docker compose logs api` that point at a startup or migration failure.
_FAILURE_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        # A failure near the word, not any mention: "applied 3 migrations" is no failure.
        re.compile(
            r"migrat\w*.*(?:fail|error|exception|abort|timeout)"
            r"|(?:fail|error|exception).*migrat",
            re.IGNORECASE,
        ),
        "A database migration did not finish. Restore the backup or fix the cause and run "
        "`qdash up` again; see the migration lines above.",
    ),
    (
        re.compile(r"Authentication failed|auth(?:entication)? error", re.IGNORECASE),
        "MongoDB rejected the credentials. MONGO_INITDB_ROOT_PASSWORD only applies when the "
        "data directory is first created; it must match the existing data.",
    ),
    (
        re.compile(r"ServerSelectionTimeout|connection refused", re.IGNORECASE),
        "The API could not reach a database. Check `qdash status` and `qdash logs mongo`.",
    ),
    (
        re.compile(r"Traceback", re.IGNORECASE),
        "The API raised an exception on startup; the traceback above names the cause.",
    ),
)


class ComposeProject(BaseModel):
    """One entry of ``docker compose ls --all``."""

    model_config = ConfigDict(frozen=True)

    name: str
    status: str
    config_files: tuple[Path, ...]

    @property
    def running(self) -> bool:
        """Whether at least one container of the project is running."""
        return "running" in self.status

    @property
    def directory(self) -> Path | None:
        """The directory of the first Compose file, or None when none is known."""
        return self.config_files[0].parent if self.config_files else None

    def belongs_to(self, project: Project) -> bool:
        """Whether this Compose project was started from ``project``'s ``compose.yaml``."""
        target = project.compose_path.resolve()
        return any(path.resolve() == target for path in self.config_files)


def _config_files(value: object) -> tuple[Path, ...]:
    if isinstance(value, str):
        names = value.split(",")
    elif isinstance(value, list):
        names = [item for item in value if isinstance(item, str)]
    else:
        return ()
    return tuple(Path(name.strip()) for name in names if name.strip())


def _entries(output: str) -> list[object] | None:
    text = output.strip()
    if not text:
        return []
    try:
        document: object = json.loads(text)
    except json.JSONDecodeError:
        pass
    else:
        return list(document) if isinstance(document, list) else [document]
    entries: list[object] = []
    # Older Compose releases print one JSON object per line.
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            return None
    return entries


def _ports(publishers: object) -> tuple[int, ...]:
    if not isinstance(publishers, list):
        return ()
    ports = {
        item["PublishedPort"]
        for item in publishers
        if isinstance(item, dict)
        and isinstance(item.get("PublishedPort"), int)
        and item["PublishedPort"] > 0
    }
    return tuple(sorted(ports))


def _text(entry: dict[str, object], key: str) -> str:
    value = entry.get(key)
    return value if isinstance(value, str) else ""


def parse_compose_ps(output: str) -> list[ServiceStatus] | None:
    """Parse ``docker compose ps --format json`` output, or return None when unreadable."""
    entries = _entries(output)
    if entries is None:
        return None
    services: list[ServiceStatus] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        services.append(
            ServiceStatus(
                name=_text(entry, "Name"),
                service=_text(entry, "Service"),
                state=_text(entry, "State"),
                health=_text(entry, "Health"),
                status=_text(entry, "Status"),
                published_ports=_ports(entry.get("Publishers")),
            )
        )
    return services


def parse_compose_ls(output: str) -> list[ComposeProject] | None:
    """Parse ``docker compose ls --format json`` output, as a JSON array or NDJSON.

    Return None when the output is not that format, so a caller never mistakes
    unreadable output for a host without projects.
    """
    entries = _entries(output)
    if entries is None:
        return None
    projects: list[ComposeProject] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        name = entry.get("Name")
        if not isinstance(name, str) or not name:
            continue
        status = entry.get("Status")
        projects.append(
            ComposeProject(
                name=name,
                status=status if isinstance(status, str) else "",
                config_files=_config_files(entry.get("ConfigFiles")),
            )
        )
    return projects


def list_compose_projects(runtime: RuntimeContext) -> list[ComposeProject] | None:
    """Return the host's Compose projects, or None when Docker cannot be queried.

    None also covers output this module cannot parse.
    """
    if runtime.runner.which("docker") is None:
        return None
    result = runtime.runner.run(list(COMPOSE_LS))
    if not result.ok:
        return None
    return parse_compose_ls(result.stdout)


def name_conflict(
    projects: list[ComposeProject], name: str, project: Project
) -> ComposeProject | None:
    """Return another installation's Compose project named ``name``, if any.

    A project without Compose file paths counts as another installation; callers decide
    whether that is an error or only a warning.
    """
    for other in projects:
        if other.name == name and not other.belongs_to(project):
            return other
    return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def is_qdash_project(project: ComposeProject) -> bool:
    """Whether any Compose file of ``project`` references a QDash image."""
    for path in project.config_files:
        text = _read(path)
        if text is not None and any(marker in text for marker in QDASH_MARKERS):
            return True
    return False


def read_sibling_env(project: ComposeProject) -> EnvConfig | None:
    """Return the settings in the ``.env`` beside ``project``'s Compose file, if readable."""
    directory = project.directory
    text = None if directory is None else _read(directory / ".env")
    return None if text is None else EnvConfig.from_text(text)


def published_ports(output: str) -> tuple[int, ...]:
    """Return the host ports in ``docker compose port`` output such as ``[::]:5714``."""
    ports: list[int] = []
    for line in output.splitlines():
        _, sep, value = line.strip().rpartition(":")
        port = parse_port(value) if sep else None
        if port is not None:
            ports.append(port)
    return tuple(ports)


def published_caddy_ports(runtime: RuntimeContext, project: Project) -> tuple[int, ...] | None:
    """Return the host ports caddy publishes, or None when Docker cannot answer.

    An empty tuple means caddy publishes no port.
    """
    result = runtime.runner.run(project.compose("port", "caddy", "80"), cwd=project.root)
    if not result.ok:
        return None
    return published_ports(result.stdout)


def health_url(config: EnvConfig) -> str:
    """Return the API health URL on this host, through Caddy at ``UI_PORT``.

    The published port on localhost is used instead of ``CLIENT_URL``: a tunnel or proxy
    domain may not be reachable from the server itself.
    """
    return f"http://localhost:{config.ui_port or DEFAULT_UI_PORT}/api/health"


def running_health_url(runtime: RuntimeContext, project: Project) -> str:
    """Return the health URL on the port caddy actually publishes, else from ``.env``.

    A UI_PORT exported in the shell overrides ``.env`` for Compose, so the published port
    is the one to poll once the stack runs.
    """
    published = published_caddy_ports(runtime, project)
    if published is not None and len(published) > 0:
        return f"http://localhost:{published[0]}/api/health"
    return health_url(project.load_env_config())


def wait_for_health(
    runtime: RuntimeContext, url: str, timeout: float, events: Events, interval: float = 3.0
) -> bool:
    """Poll ``url`` until it answers 200 or ``timeout`` seconds pass."""
    deadline = runtime.monotonic() + timeout
    events.info(f"Waiting up to {timeout:.0f}s for {url} (migrations run before the API answers)")
    while True:
        if runtime.http_ok(url):
            return True
        if runtime.monotonic() >= deadline:
            return False
        runtime.sleep(interval)


def report_startup_failure(
    runtime: RuntimeContext, project: Project, reason: str
) -> StartupFailure:
    """Collect the API's recent log lines and hints for the failures they match."""
    result = runtime.runner.run(
        project.compose("logs", "--no-color", "--tail", "50", "api"), cwd=project.root
    )
    logs = (result.stdout + result.stderr).rstrip()
    hints = tuple(hint for pattern, hint in _FAILURE_HINTS if pattern.search(logs))
    return StartupFailure(reason=reason, logs=logs, hints=hints)
