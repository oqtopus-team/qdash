"""Service for task file operations.

Built-in tasks are served from the catalog manifest packaged with the API, so the API
needs no access to ``src/qdash/workflow/calibtasks/``. Only when an operator configures a
task directory (``CALIB_TASKS_PATH``, or an explicit ``calibtasks_base_path``) does the
service read that directory: its ``task_catalog.json`` if present, otherwise its sources,
parsed statically and never imported.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import PurePath
from typing import TYPE_CHECKING, Final

from fastapi import HTTPException

from qdash.api.lib.task_catalog import (
    TASK_CATALOG_FILENAME,
    TaskCatalog,
    TaskCatalogFormatError,
    discover_tasks,
    iter_python_files,
    load_builtin_task_catalog,
    parse_task_catalog,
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
from qdash.common.config.path_resolver import resolve_custom_calibtasks_path

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

TASK_METADATA_CACHE_VERSION: Final = 5


class CatalogUnavailableError(ValueError):
    """The generated catalog is missing, unreadable, or lacks the requested backend."""


def _catalog_backend_tasks(catalog: TaskCatalog, backend: str) -> list[TaskInfo]:
    """Return the tasks ``catalog`` lists for ``backend``.

    Raises ``CatalogUnavailableError`` for an unlisted backend.
    """
    backend_tasks = catalog["backends"].get(backend)
    if backend_tasks is None:
        raise CatalogUnavailableError(f"catalog does not list backend {backend!r}")
    return [TaskInfo.model_validate(task) for task in backend_tasks]


def _validate_backend_name(backend: str) -> None:
    """Reject a backend that is not a single, visible directory-style name.

    Raises
    ------
    HTTPException
        400 for separators, ``..``, absolute paths, and hidden names.

    """
    if (
        not backend
        or backend in {".", ".."}
        or backend.startswith(".")
        or backend == "__pycache__"
        or any(separator in backend for separator in ("/", "\\", "\0"))
        or PurePath(backend).is_absolute()
        or PurePath(backend).name != backend
    ):
        raise HTTPException(status_code=400, detail=f"Invalid backend name: {backend}")


class TaskFileService:
    """Service for task discovery and metadata extraction."""

    def __init__(self, calibtasks_base_path: Path | None = None) -> None:
        """Initialize the service.

        Parameters
        ----------
        calibtasks_base_path : Path | None
            Task directory to read instead of the built-in catalog manifest. Defaults
            to the directory ``CALIB_TASKS_PATH`` names, or None for the built-in tasks.

        """
        self._base_path = calibtasks_base_path or resolve_custom_calibtasks_path()
        self._task_cache: dict[str, tuple[float, list[TaskInfo]]] = {}
        # Task documentation declarations that could not be read statically, as
        # "<file>:<class>: <reason>". The catalog generator refuses to publish them.
        self.documentation_errors: list[str] = []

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
        """List the available backends.

        Returns
        -------
        ListTaskFileBackendsResponse
            The backends of the built-in catalog manifest, or the backend directories
            of the configured task directory.

        Raises
        ------
        HTTPException
            404 if the configured task directory does not exist.

        """
        if self._base_path is None:
            names = sorted(load_builtin_task_catalog()["backends"])
            return ListTaskFileBackendsResponse(
                backends=[TaskFileBackend(name=name, path=name) for name in names]
            )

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
        """List all task definitions of a backend.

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
        backend_path: Path | None = None
        if self._base_path is None:
            _validate_backend_name(backend)
            # The packaged manifest does not change while the process runs.
            current_mtime = 0.0
        else:
            backend_path = self._resolve_source_backend_path(self._base_path, backend)
            current_mtime = self._get_directory_mtime_sum(self._base_path, backend_path)

        cache_key = (
            f"v{TASK_METADATA_CACHE_VERSION}:{backend}:{sort_order or 'default'}:{enabled_only}"
        )
        cached = self._task_cache.get(cache_key)
        if cached is not None:
            cached_mtime, cached_tasks = cached
            if cached_mtime == current_mtime:
                logger.debug("Using cached task list for backend: %s", backend)
                return ListTaskInfoResponse(tasks=cached_tasks)

        if self._base_path is None or backend_path is None:
            tasks = self._builtin_tasks(backend)
        else:
            tasks = self._source_tasks(self._base_path, backend, backend_path)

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

    def task_names(self, backend: str) -> list[str]:
        """Return the task names of ``backend`` in source file order.

        Built-in tasks come from the catalog manifest. For a configured task directory,
        the backend directory's sources are parsed; a missing backend has no tasks.
        """
        if self._base_path is None:
            tasks = self._builtin_tasks(backend)
            tasks.sort(key=lambda task: (task.file_path, task.name))
            return [task.name for task in tasks]
        backend_path = self._base_path / backend
        if not backend_path.is_dir():
            logger.warning("Backend directory not found: %s", backend_path)
            return []
        return [task.name for task in self._discover_source_tasks(self._base_path, backend_path)]

    # --- Private helpers ---

    def _discover_source_tasks(self, base_path: Path, backend_path: Path) -> list[TaskInfo]:
        """Parse the task sources of a backend directory inside ``base_path``.

        Sources are read statically and never imported; rejected documentation
        declarations are recorded in ``documentation_errors``.
        """
        discovery = discover_tasks(base_path, backend_path)
        for error in discovery.documentation_errors:
            if error not in self.documentation_errors:
                self.documentation_errors.append(error)
        return discovery.tasks

    @staticmethod
    def _builtin_tasks(backend: str) -> list[TaskInfo]:
        """Return fresh ``TaskInfo`` records of ``backend`` from the built-in manifest.

        Raises
        ------
        HTTPException
            400 for an invalid name, 404 when the manifest does not list ``backend``.

        """
        _validate_backend_name(backend)
        try:
            return _catalog_backend_tasks(load_builtin_task_catalog(), backend)
        except CatalogUnavailableError as exc:
            raise HTTPException(
                status_code=404, detail=f"Backend directory not found: {backend}"
            ) from exc

    def _source_tasks(self, base_path: Path, backend: str, backend_path: Path) -> list[TaskInfo]:
        """Return the tasks of a configured directory, preferring its generated catalog."""
        try:
            return self._load_directory_catalog_tasks(base_path, backend)
        except CatalogUnavailableError as exc:
            logger.debug("Task catalog unavailable for backend %s: %s", backend, exc)
            return self._discover_source_tasks(base_path, backend_path)

    @staticmethod
    def _resolve_source_backend_path(base_path: Path, backend: str) -> Path:
        """Return the directory of ``backend``, confined to the configured task directory.

        A backend is a single directory name under the base directory, as listed by
        ``list_backends``; the resolved directory must stay inside the base directory.

        Raises
        ------
        HTTPException
            400 for an invalid name or a directory outside the base directory,
            404 when the backend directory does not exist.

        """
        _validate_backend_name(backend)
        resolved_base = base_path.resolve()
        candidate = resolved_base / backend
        if not candidate.exists():
            raise HTTPException(status_code=404, detail=f"Backend directory not found: {backend}")
        resolved = candidate.resolve()
        if resolved == resolved_base or not resolved.is_relative_to(resolved_base):
            raise HTTPException(status_code=400, detail=f"Invalid backend name: {backend}")
        if not resolved.is_dir():
            raise HTTPException(status_code=400, detail=f"Not a directory: {backend}")
        return resolved

    @staticmethod
    def _load_directory_catalog_tasks(base_path: Path, backend: str) -> list[TaskInfo]:
        """Return the tasks of ``backend`` from the configured directory's catalog file.

        Raises
        ------
        CatalogUnavailableError
            If the catalog file is missing, unreadable, has another schema
            version, or does not list ``backend``.

        """
        catalog_path = base_path / TASK_CATALOG_FILENAME
        if not catalog_path.is_file():
            raise CatalogUnavailableError(f"{catalog_path} does not exist")
        try:
            catalog = parse_task_catalog(json.loads(catalog_path.read_text(encoding="utf-8")))
            return _catalog_backend_tasks(catalog, backend)
        except CatalogUnavailableError:
            raise
        except TaskCatalogFormatError as exc:
            raise CatalogUnavailableError(str(exc)) from exc
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Failed to load task catalog %s: %s", catalog_path, exc)
            raise CatalogUnavailableError(str(exc)) from exc

    @staticmethod
    def _get_directory_mtime_sum(base_path: Path, directory: Path) -> float:
        """Calculate sum of modification times for all Python files in directory."""
        mtime_sum = sum(entry.stat.st_mtime for entry in iter_python_files(base_path, directory))
        with contextlib.suppress(OSError):
            mtime_sum += (base_path / TASK_CATALOG_FILENAME).stat().st_mtime
        return mtime_sum
