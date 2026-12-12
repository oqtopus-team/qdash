"""An installation directory: its files, settings, and ``docker compose`` invocations."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import EnvConfig

COMPOSE_FILE = "compose.yaml"
ENV_FILE = ".env"


@dataclass(frozen=True)
class Project:
    """A directory holding ``compose.yaml`` and ``.env``."""

    root: Path

    @classmethod
    def at(cls, directory: Path | str) -> Project:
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

    def host_path(self, value: str) -> Path:
        """Return the host path a ``.env`` path setting names; relative to the root, as in Compose."""
        path = Path(value).expanduser()
        return path if path.is_absolute() else self.root / path

    def require_files(self) -> None:
        """Raise CliError unless ``compose.yaml`` and ``.env`` both exist."""
        missing = [p.name for p in (self.compose_path, self.env_path) if not p.is_file()]
        if missing:
            raise CliError(
                f"{', '.join(missing)} not found in {self.root}; run `qdash init {self.root}` first"
            )

    def read_env_text(self) -> str:
        """Return the text of ``.env``."""
        try:
            return self.env_path.read_text(encoding="utf-8")
        except FileNotFoundError as err:
            raise CliError(f"{self.env_path} not found; run `qdash init` first") from err

    def load_env_config(self) -> EnvConfig:
        """Return the settings in ``.env``."""
        return EnvConfig.from_text(self.read_env_text())

    def project_name(self) -> str:
        """Return the Compose project name from ``.env``; raise CliError when it is unreadable."""
        try:
            text = self.env_path.read_text(encoding="utf-8")
        except FileNotFoundError as err:
            raise CliError(f"{self.env_path} not found; run `qdash init` first") from err
        except (OSError, UnicodeDecodeError) as err:
            raise CliError(
                f"cannot read {self.env_path} to find the Compose project name: {err}"
            ) from err
        return EnvConfig.from_text(text).env_name

    def compose(self, *args: str, project_name: str | None = None) -> list[str]:
        """Return a ``docker compose`` command line; run it with ``cwd=self.root``.

        The project name from ``.env`` is passed with ``-p``, so a COMPOSE_PROJECT_NAME or
        ENV exported in the shell cannot point the command at another installation. Without
        a readable ``.env`` this raises CliError rather than run unbound; pass
        ``project_name=""`` to leave ``-p`` out deliberately.
        """
        name = self.project_name() if project_name is None else project_name
        selector = ["-p", name] if name else []
        return ["docker", "compose", *selector, *args]

    def describe(self, argv: list[str] | tuple[str, ...]) -> str:
        """Render ``argv`` as the shell command a user would type for this directory."""
        return f"(cd {shlex.quote(str(self.root))} && {shlex.join(argv)})"
