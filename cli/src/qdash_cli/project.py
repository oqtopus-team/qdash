"""An installation directory: its files, settings, and ``docker compose`` invocations."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from qdash_cli.context import CliError
from qdash_cli.env import expand, parse_env, parse_port

if TYPE_CHECKING:
    from qdash_cli.context import CliContext

COMPOSE_FILE = "compose.yaml"
# Docker Compose project names: lowercase letters, digits, dashes, and underscores,
# starting with a letter or digit. ENV in .env is the project name (compose.yaml `name:`).
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
DEFAULT_ENV_NAME = "qdash"
ENV_FILE = ".env"
DEFAULT_UI_PORT = 5714
# Lines of `docker compose logs api` that point at a startup or migration failure.
_FAILURE_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"migrat", re.IGNORECASE),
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


def validate_env_name(name: str) -> bool:
    """Return whether ``name`` is a valid Docker Compose project name."""
    # fullmatch, unlike `$`, does not accept a trailing newline.
    return _PROJECT_NAME.fullmatch(name) is not None


def sanitize_env_name(raw: str) -> str:
    """Turn ``raw``, such as a directory name, into a Compose project name, or ``""``."""
    name = re.sub(r"[^a-z0-9_-]+", "-", raw.lower())
    return re.sub(r"-{2,}", "-", name).lstrip("_-").rstrip("-")


@dataclass(frozen=True)
class Project:
    """A directory holding ``compose.yaml`` and ``.env``."""

    root: Path

    @classmethod
    def at(cls, directory: str) -> Project:
        """Return the project in ``directory``."""
        return cls(Path(directory).expanduser().resolve())

    @property
    def compose_path(self) -> Path:
        """Path of ``compose.yaml``."""
        return self.root / COMPOSE_FILE

    @property
    def env_path(self) -> Path:
        """Path of ``.env``."""
        return self.root / ENV_FILE

    def require_files(self) -> None:
        """Raise CliError unless ``compose.yaml`` and ``.env`` both exist."""
        missing = [p.name for p in (self.compose_path, self.env_path) if not p.is_file()]
        if missing:
            raise CliError(
                f"{', '.join(missing)} not found in {self.root}; run `qdash init {self.root}` first"
            )

    def load_env(self) -> dict[str, str]:
        """Return the settings in ``.env``."""
        try:
            return parse_env(self.env_path.read_text(encoding="utf-8"))
        except FileNotFoundError as err:
            raise CliError(f"{self.env_path} not found; run `qdash init` first") from err

    def compose(self, *args: str) -> list[str]:
        """Return a ``docker compose`` command line for this project."""
        return ["docker", "compose", *args]

    def describe(self, argv: list[str]) -> str:
        """Render ``argv`` as the shell command a user would type in this directory."""
        return f"(cd {shlex.quote(str(self.root))} && {shlex.join(argv)})"


def health_url(env: dict[str, str]) -> str:
    """Return the API health URL on this host, through Caddy at ``UI_PORT``.

    The published port on localhost is used instead of ``CLIENT_URL``: a tunnel or proxy
    domain may not be reachable from the server itself.
    """
    port = parse_port(expand(env.get("UI_PORT", ""), env)) or DEFAULT_UI_PORT
    return f"http://localhost:{port}/api/health"


def wait_for_health(ctx: CliContext, url: str, timeout: float, interval: float = 3.0) -> bool:
    """Poll ``url`` until it answers 200 or ``timeout`` seconds pass."""
    deadline = ctx.monotonic() + timeout
    ctx.out(f"Waiting up to {timeout:.0f}s for {url} (migrations run before the API answers)")
    while True:
        if ctx.http_ok(url):
            return True
        if ctx.monotonic() >= deadline:
            return False
        ctx.sleep(interval)


def report_startup_failure(ctx: CliContext, project: Project) -> None:
    """Show the API's recent log lines and hints for the failures they match."""
    result = ctx.runner.run(
        project.compose("logs", "--no-color", "--tail", "50", "api"), cwd=project.root
    )
    logs = result.stdout + result.stderr
    ctx.err("The API did not become healthy. Last 50 lines of `docker compose logs api`:")
    ctx.err(logs.rstrip() or "(no output)")
    hints = [hint for pattern, hint in _FAILURE_HINTS if pattern.search(logs)]
    for hint in hints:
        ctx.err(f"hint: {hint}")
    ctx.err("hint: `qdash status` shows each service; `qdash logs api -f` follows the API log.")
