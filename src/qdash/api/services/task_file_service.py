"""Service for task file operations."""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from typing import Any, Final

from fastapi import HTTPException

from qdash.api.lib.task_catalog import (
    TASK_CATALOG_FILENAME,
    TASK_CATALOG_VERSION,
    discover_tasks,
    iter_python_files,
)
from qdash.api.schemas.task_file import (
    BackendConfigResponse,
    ListTaskFileBackendsResponse,
    ListTaskInfoResponse,
    TaskFileBackend,
    TaskFileSettings,
    TaskInfo,
)
from qdash.common.config.backend import (
    get_default_backend,
    get_task_category,
    get_task_groups,
    get_tasks,
    load_backend_config,
)
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.path_resolver import resolve_calibtasks_base_path

logger = logging.getLogger(__name__)

TASK_METADATA_CACHE_VERSION: Final = 5


class CatalogUnavailableError(ValueError):
    """The generated catalog is missing, unreadable, or lacks the requested backend."""


def _catalog_backend_tasks(catalog: Any, backend: str) -> Any:
    """Return the raw task entries ``catalog`` lists for ``backend``.

    Raises ``CatalogUnavailableError`` for another schema version or an unlisted backend.
    """
    if catalog.get("version") != TASK_CATALOG_VERSION:
        raise CatalogUnavailableError(f"unsupported catalog version {catalog.get('version')!r}")
    backend_tasks = catalog["backends"].get(backend)
    if backend_tasks is None:
        raise CatalogUnavailableError(f"catalog does not list backend {backend!r}")
    return backend_tasks


class TaskFileService:
    """Service for task discovery and metadata extraction."""

    def __init__(self, calibtasks_base_path: Path | None = None) -> None:
        """Initialize the service.

        Parameters
        ----------
        calibtasks_base_path : Path | None
            Base path for calibration task files. Defaults to CALIBTASKS_DIR.

        """
        self._base_path = calibtasks_base_path or resolve_calibtasks_base_path()
        self._task_cache: dict[str, tuple[float, list[TaskInfo]]] = {}
        # Task documentation declarations that could not be read statically, as
        # "<file>:<class>: <reason>". The catalog generator refuses to publish them.
        self.documentation_errors: list[str] = []

    @property
    def base_path(self) -> Path:
        """Task base directory that contains the backend directories and the catalog."""
        return self._base_path

    def get_settings(self) -> TaskFileSettings:
        """Get task file settings from config/app/settings.yaml.

        Returns
        -------
        TaskFileSettings
            Task file settings including default backend.

        """
        try:
            settings = ConfigLoader.load_settings()
            ui_settings = settings.get("ui", {})
            task_files_settings = ui_settings.get("task_files", {})
            return TaskFileSettings(
                default_backend=get_default_backend(),
                default_view_mode=task_files_settings.get("default_view_mode"),
                sort_order=task_files_settings.get("sort_order"),
            )
        except Exception as e:
            logger.warning("Failed to load task file settings: %s", e)

        return TaskFileSettings()

    def list_backends(self) -> ListTaskFileBackendsResponse:
        """List all available backend directories.

        Returns
        -------
        ListTaskFileBackendsResponse
            List of backend names and paths.

        Raises
        ------
        HTTPException
            404 if calibtasks directory not found.

        """
        if not self._base_path.exists():
            raise HTTPException(
                status_code=404, detail=f"Caltasks directory not found: {self._base_path}"
            )

        backends = []
        try:
            for item in sorted(self._base_path.iterdir()):
                if item.name.startswith(".") or item.name == "__pycache__" or not item.is_dir():
                    continue
                backends.append(TaskFileBackend(name=item.name, path=item.name))
        except PermissionError:
            logger.warning("Permission denied accessing directory: %s", self._base_path)

        return ListTaskFileBackendsResponse(backends=backends)

    def get_backend_config(self) -> BackendConfigResponse:
        """Get backend configuration from config/app/backend.yaml.

        Returns
        -------
        BackendConfigResponse
            Backend configuration.

        """
        try:
            config = load_backend_config()
            default_backend = get_default_backend()
            return BackendConfigResponse(
                default_backend=default_backend,
                backends={
                    name: {"description": b.description, "tasks": get_tasks(name)}
                    for name, b in config.backends.items()
                },
                categories=get_task_groups(default_backend),
            )
        except Exception as e:
            logger.warning("Failed to load backend config: %s", e)
            return BackendConfigResponse()

    def list_task_info(
        self,
        backend: str,
        sort_order: str | None = None,
        enabled_only: bool = False,
    ) -> ListTaskInfoResponse:
        """List all task definitions found in a backend directory.

        Parameters
        ----------
        backend : str
            Backend name (e.g., "qubex", "fake").
        sort_order : str | None
            Sort order for tasks.
        enabled_only : bool
            If True, only return tasks enabled in config/app/backend.yaml.

        Returns
        -------
        ListTaskInfoResponse
            List of task information.

        """
        backend_path = self._resolve_backend_path(backend)

        # Check cache
        cache_key = (
            f"v{TASK_METADATA_CACHE_VERSION}:{backend}:{sort_order or 'default'}:{enabled_only}"
        )
        current_mtime = self._get_directory_mtime_sum(backend_path)
        cached = self._task_cache.get(cache_key)

        if cached is not None:
            cached_mtime, cached_tasks = cached
            if cached_mtime == current_mtime:
                logger.debug("Using cached task list for backend: %s", backend)
                return ListTaskInfoResponse(tasks=cached_tasks)

        try:
            tasks = self._load_catalog_tasks(backend)
        except CatalogUnavailableError as exc:
            logger.debug("Task catalog unavailable for backend %s: %s", backend, exc)
            tasks = self.discover_source_tasks(backend_path)

        available_tasks = set(get_tasks(backend))
        enriched_tasks = []
        for task in tasks:
            task.category = get_task_category(task.name, backend)
            task.enabled = task.name in available_tasks
            enriched_tasks.append(task)

        if enabled_only:
            enriched_tasks = [t for t in enriched_tasks if t.enabled]

        if sort_order == "name_only":
            enriched_tasks.sort(key=lambda t: t.name)
        elif sort_order == "file_path":
            enriched_tasks.sort(key=lambda t: (t.file_path, t.name))
        elif sort_order == "category":
            task_order = {task_name: index for index, task_name in enumerate(get_tasks(backend))}
            enriched_tasks.sort(
                key=lambda task: (task_order.get(task.name, len(task_order)), task.name)
            )
        else:
            enriched_tasks.sort(key=lambda t: (t.task_type or "", t.name))

        self._task_cache[cache_key] = (current_mtime, enriched_tasks)

        return ListTaskInfoResponse(tasks=enriched_tasks)

    # --- Private helpers ---

    def _resolve_backend_path(self, backend: str) -> Path:
        """Return the directory of ``backend``, confined to the task base directory.

        A backend is a single directory name under the base directory, as listed by
        ``list_backends``; separators, ``..``, absolute paths, and hidden names are
        rejected, and the resolved directory must stay inside the base directory.

        Raises
        ------
        HTTPException
            400 for an invalid name or a directory outside the base directory,
            404 when the backend directory does not exist.

        """
        if (
            not backend
            or backend in {".", ".."}
            or backend.startswith(".")
            or backend == "__pycache__"
            or any(separator in backend for separator in ("/", "\\", "\0"))
            or Path(backend).is_absolute()
            or Path(backend).name != backend
        ):
            raise HTTPException(status_code=400, detail=f"Invalid backend name: {backend}")

        base_path = self._base_path.resolve()
        candidate = base_path / backend
        if not candidate.exists():
            raise HTTPException(status_code=404, detail=f"Backend directory not found: {backend}")
        resolved = candidate.resolve()
        if resolved == base_path or not resolved.is_relative_to(base_path):
            raise HTTPException(status_code=400, detail=f"Invalid backend name: {backend}")
        if not resolved.is_dir():
            raise HTTPException(status_code=400, detail=f"Not a directory: {backend}")
        return resolved

    def discover_source_tasks(self, backend_path: Path) -> list[TaskInfo]:
        """Runtime fallback: parse the task sources of a backend directory.

        Used when the generated catalog cannot serve a backend. Sources are read
        statically and never imported; rejected documentation declarations are
        recorded in ``documentation_errors``.

        Parameters
        ----------
        backend_path : Path
            Backend directory inside the task base directory.

        """
        discovery = discover_tasks(self._base_path, backend_path)
        for error in discovery.documentation_errors:
            if error not in self.documentation_errors:
                self.documentation_errors.append(error)
        return discovery.tasks

    def _load_catalog_tasks(self, backend: str) -> list[TaskInfo]:
        """Return the generated catalog tasks of ``backend``.

        Raises
        ------
        CatalogUnavailableError
            If the catalog file is missing, unreadable, has another schema
            version, or does not list ``backend``.

        """
        catalog_path = self._base_path / TASK_CATALOG_FILENAME
        if not catalog_path.is_file():
            raise CatalogUnavailableError(f"{catalog_path} does not exist")
        try:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            tasks = [
                TaskInfo.model_validate(task) for task in _catalog_backend_tasks(catalog, backend)
            ]
        except CatalogUnavailableError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Failed to load task catalog %s: %s", catalog_path, exc)
            raise CatalogUnavailableError(str(exc)) from exc
        return tasks

    def _get_directory_mtime_sum(self, directory: Path) -> float:
        """Calculate sum of modification times for all Python files in directory."""
        mtime_sum = sum(
            entry.stat.st_mtime for entry in iter_python_files(self._base_path, directory)
        )
        catalog_path = self._base_path / TASK_CATALOG_FILENAME
        with contextlib.suppress(OSError):
            mtime_sum += catalog_path.stat().st_mtime
        return mtime_sum
