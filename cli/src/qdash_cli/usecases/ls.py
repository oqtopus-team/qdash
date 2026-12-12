"""``qdash ls``: the QDash installations on this Docker host."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_cli.domain.enums import EnvKey
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import InstanceSummary, LsOptions
from qdash_cli.infra.docker import is_qdash_project, list_compose_projects, read_sibling_env

if TYPE_CHECKING:
    from qdash_cli.infra.docker import ComposeProject
    from qdash_cli.infra.runtime import RuntimeContext

UNKNOWN = "-"


def summarize(project: ComposeProject) -> InstanceSummary:
    """Describe ``project`` from its status and the ``.env`` beside its Compose file."""
    config = read_sibling_env(project)

    def value(key: EnvKey) -> str:
        return (config.expanded(key) if config is not None else "") or UNKNOWN

    directory = project.directory
    return InstanceSummary(
        name=project.name,
        status=project.status or UNKNOWN,
        version=value(EnvKey.QDASH_VERSION),
        backend=value(EnvKey.DEFAULT_BACKEND),
        port=value(EnvKey.UI_PORT),
        directory=str(directory) if directory is not None else UNKNOWN,
    )


def run_ls(options: LsOptions, runtime: RuntimeContext) -> list[InstanceSummary]:
    """Return the QDash installations among the host's Compose projects, by name.

    ``options`` is accepted for a uniform use case signature; ``ls`` has no options yet.
    """
    projects = list_compose_projects(runtime)
    if projects is None:
        raise CliError("cannot query Docker Compose; is Docker installed and running?")
    ordered = sorted(projects, key=lambda project: project.name)
    return [summarize(project) for project in ordered if is_qdash_project(project)]
