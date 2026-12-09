"""The Compose projects on this Docker host, from ``docker compose ls``.

Several installations can share one host only when each has its own Compose project name
(``ENV``) and UI port; these helpers let commands see the other installations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qdash_cli.context import CliContext
    from qdash_cli.project import Project

COMPOSE_LS = ("docker", "compose", "ls", "--all", "--format", "json")


@dataclass(frozen=True)
class ComposeProject:
    """One entry of ``docker compose ls --all``."""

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


def parse_compose_ls(output: str) -> list[ComposeProject] | None:
    """Parse ``docker compose ls --format json`` output, as a JSON array or NDJSON.

    Return None when the output is not that format, so a caller never mistakes
    unreadable output for a host without projects.
    """
    entries = _entries(output)
    if entries is None or not all(isinstance(entry, dict) for entry in entries):
        return None
    projects: list[ComposeProject] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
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


def list_compose_projects(ctx: CliContext) -> list[ComposeProject] | None:
    """Return the host's Compose projects, or None when Docker cannot be queried.

    None also covers output this module cannot parse.
    """
    if ctx.runner.which("docker") is None:
        return None
    result = ctx.runner.run(list(COMPOSE_LS))
    if not result.ok:
        return None
    return parse_compose_ls(result.stdout)


def name_conflict(
    projects: list[ComposeProject], name: str, project: Project
) -> ComposeProject | None:
    """Return another installation's Compose project named ``name``, if any."""
    for other in projects:
        if other.name == name and not other.belongs_to(project):
            return other
    return None
