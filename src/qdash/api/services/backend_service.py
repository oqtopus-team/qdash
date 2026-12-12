"""The backends a project can run calibrations on.

The list merges three sources by backend name: the backends ``plugins.yaml`` configures,
the backends of enabled ``qdash.plugins`` plugins, and the backend records stored for the
project in MongoDB.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.schemas.backend import BackendResponseModel, BackendSource, ListBackendsResponse
from qdash.common.config.loader import PluginsConfigError
from qdash.common.config.plugins import (
    get_available_backends,
    get_backend_work_pool,
    get_default_backend,
    load_plugins_config,
)
from qdash.common.plugins import iter_backend_specs
from qdash.common.work_pools import DEFAULT_WORK_POOL

if TYPE_CHECKING:
    from qdash.repository.backend import MongoBackendRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _DeploymentBackend:
    """A backend the deployment provides, as ``plugins.yaml`` and plugins describe it."""

    name: str
    source: BackendSource
    description: str
    work_pool: str


class BackendService:
    """List the deployment's backends together with a project's backend records."""

    def __init__(self, backend_repo: MongoBackendRepository) -> None:
        self._backend_repo = backend_repo

    def list_backends(self, project_id: str) -> ListBackendsResponse:
        """Return the deployment's backends, then the project's database-only backends.

        Deployment backends keep the order of ``get_available_backends``; database-only
        records follow sorted by name. An invalid ``plugins.yaml`` is logged, and the
        enabled plugin backends are listed with the project's records instead.
        """
        db_usernames = self._project_usernames(project_id)
        deployment, default_backend = _deployment_backends()

        items: list[BackendResponseModel] = []
        emitted: set[str] = set()
        for backend in deployment:
            items.append(
                BackendResponseModel(
                    name=backend.name,
                    username=db_usernames.get(backend.name, ""),
                    display_name=_display_name(backend.name),
                    description=backend.description,
                    source=backend.source,
                    work_pool=backend.work_pool,
                    is_default=bool(default_backend) and backend.name == default_backend,
                )
            )
            emitted.add(backend.name)
        items.extend(
            BackendResponseModel(
                name=name,
                username=db_usernames[name],
                display_name=name,
                source="database",
                work_pool=DEFAULT_WORK_POOL,
                is_default=bool(default_backend) and name == default_backend,
            )
            for name in sorted(db_usernames)
            if name not in emitted
        )
        return ListBackendsResponse(backends=items, default_backend=default_backend)

    def _project_usernames(self, project_id: str) -> dict[str, str]:
        """The project's backend names, each with the first non-empty creator username."""
        usernames: dict[str, str] = {}
        for record in self._backend_repo.list_by_project(project_id):
            name = str(record.get("name") or "")
            if name == "":
                continue
            username = str(record.get("username") or "")
            if usernames.get(name, "") == "":
                usernames[name] = username
        return usernames


def _deployment_backends() -> tuple[list[_DeploymentBackend], str]:
    """The deployment's backends and its default backend name.

    Falls back to the enabled plugin backends, with no default, when ``plugins.yaml``
    is invalid.
    """
    try:
        config = load_plugins_config()
        names = get_available_backends()
        default_backend = get_default_backend()
        plugin_names = _plugin_backend_names()
        backends: list[_DeploymentBackend] = []
        for name in names:
            definition = config.backends.get(name)
            backends.append(
                _DeploymentBackend(
                    name=name,
                    source="plugin" if name in plugin_names else "configured",
                    description=definition.description if definition is not None else "",
                    work_pool=get_backend_work_pool(name),
                )
            )
    except PluginsConfigError as exc:
        logger.warning("Listing plugin backends only; the plugin configuration is invalid: %s", exc)
        try:
            plugin_names = _plugin_backend_names()
        except PluginsConfigError:
            plugin_names = []
        fallback = [
            _DeploymentBackend(
                name=name, source="plugin", description="", work_pool=DEFAULT_WORK_POOL
            )
            for name in plugin_names
        ]
        return fallback, ""
    return backends, default_backend


def _plugin_backend_names() -> list[str]:
    """The backend names of the enabled ``qdash.plugins`` plugins, in plugin id order."""
    return list(dict.fromkeys(backend.name for _spec, backend in iter_backend_specs()))


def _display_name(name: str) -> str:
    """The manifest's display name of ``name``; the name itself when its manifest fails."""
    try:
        return get_backend_manifest(name).display_name
    except ValueError as exc:
        # PluginCompatibilityError is a ValueError, as is a manifest two plugins publish.
        logger.warning("Cannot load the manifest of backend '%s': %s", name, exc)
        return name
