"""Service for task file operations.

Built-in tasks are served from the task catalogs installed plugins ship with their bundled
task packages, so the API needs no access to task sources. The service reads task directories only
when an operator configures them, each through its ``task_catalog.json`` if present, otherwise
its sources, parsed statically and never imported:

- ``CALIB_TASKS_PATH`` (or an explicit ``calibtasks_base_path``) replaces the built-in tasks.
- The backend's plugin task modules, its own ``qdash.plugins`` task modules, the
  ``task_modules`` of its ``plugins.yaml`` entry, and then the ``TaskSpec`` modules
  of other plugins, are overlaid on the base tasks in that order. Their
  sources are located with ``qdash.api.lib.task_catalog.plugins`` without importing them, so
  the API needs none of a plugin's dependencies. A plugin source that cannot be found is
  logged and skipped.
- A plugin that declares a catalog, ``BackendSpec.task_catalog`` or ``TaskSpec.catalog``,
  has that catalog overlaid in place of its modules' sources, so tasks built from functions
  or generated at run time are listed, and a backend without a manifest or task sources is
  listed through its catalog alone. A declared catalog is imported from the plugin when the
  tasks are first listed; one that fails is logged and skipped.
- Each ``CALIB_TASKS_EXTRA_PATHS`` directory (or explicit ``extra_paths``) is overlaid on the
  base tasks in order, as the workflow registers them: a task replaces the base task of the
  same name, and a backend directory the base lacks adds a backend. These directories are
  always parsed from source with the workflow loader's naming and last-wins rules, never
  through a ``task_catalog.json``, so the API lists exactly the classes the worker runs.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Final

from fastapi import HTTPException

from qdash.api.lib.task_catalog import (
    TASK_CATALOG_FILENAME,
    PluginTaskCatalog,
    PluginTaskLayer,
    PluginTaskSource,
    TaskCatalog,
    TaskCatalogFormatError,
    borrow_overlay_tasks,
    declared_catalog_tasks,
    discover_tasks,
    is_extension_task_entry,
    iter_python_files,
    load_bundled_task_catalog,
    merge_overlay_layers,
    overlay_tasks,
    parse_task_catalog,
    plugin_backends,
    plugin_task_layers,
    task_inheritance,
)
from qdash.api.schemas.task_file import (
    BackendConfigResponse,
    ListTaskFileBackendsResponse,
    ListTaskInfoResponse,
    TaskFileBackend,
    TaskFileSettings,
    TaskInfo,
)
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.path_resolver import (
    is_extension_module_name,
    resolve_custom_calibtasks_path,
    resolve_extra_calibtasks_paths,
)
from qdash.common.config.plugins import (
    get_available_backends,
    get_default_backend,
    get_task_category,
    get_tasks,
    has_task_allowlist,
    load_plugins_config,
    resolve_inherited_tasks,
    resolve_task_groups,
    resolve_tasks,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)

TASK_METADATA_CACHE_VERSION: Final = 6


class CatalogUnavailableError(ValueError):
    """The generated catalog is missing, unreadable, or lacks the requested backend."""


def _fallback_default_backend() -> str:
    """The default backend when ``plugins.yaml`` cannot be loaded.

    ``DEFAULT_BACKEND`` still wins because ``get_default_backend`` reads it
    before the file; when the file is the failing source, no backend is
    known and the result is empty.
    """
    try:
        return get_default_backend()
    except Exception:
        return ""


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


def _exposure_fingerprint(backend: str) -> str:
    """The settings that decide which tasks of ``backend`` are enabled and how grouped.

    Part of the task cache fingerprint, so a ``plugins.yaml`` change to ``tasks`` or
    ``disabled_tasks`` takes effect on the next listing.
    """
    definition = load_plugins_config().backends.get(backend)
    settings = {
        "available": backend in get_available_backends(),
        # A list of pairs, so the category order, which orders the tasks, is kept.
        "tasks": (
            [[category, list(names)] for category, names in definition.tasks.items()]
            if definition is not None
            else None
        ),
        "disabled_tasks": definition.disabled_tasks if definition is not None else None,
    }
    return json.dumps(settings, sort_keys=True)


# A custom task directory and one of its backend directories.
ExtraLayer = tuple[Path, Path]
# The summed source mtimes, the plugin layers, and the backend's exposure settings
# (``plugins.yaml`` entry and availability) a cached task list was built from.
_CacheFingerprint = tuple[float, tuple[PluginTaskLayer, ...], str]


class TaskFileService:
    """Service for task discovery and metadata extraction."""

    def __init__(
        self,
        calibtasks_base_path: Path | None = None,
        extra_paths: Sequence[Path] | None = None,
    ) -> None:
        """Initialize the service.

        Parameters
        ----------
        calibtasks_base_path : Path | None
            Task directory to read instead of the bundled task catalogs. Defaults
            to the directory ``CALIB_TASKS_PATH`` names, or None for the built-in tasks.
        extra_paths : Sequence[Path] | None
            Custom task directories overlaid on the base tasks, in order. Defaults to
            the directories ``CALIB_TASKS_EXTRA_PATHS`` lists; missing ones are ignored.

        """
        self._base_path = calibtasks_base_path or resolve_custom_calibtasks_path()
        configured = resolve_extra_calibtasks_paths() if extra_paths is None else extra_paths
        self._extra_paths: tuple[Path, ...] = ()
        for path in configured:
            if not path.is_dir():
                logger.debug("Custom calibration task directory %s does not exist", path)
            elif path not in self._extra_paths and path != self._base_path:
                self._extra_paths = (*self._extra_paths, path)
        self._task_cache: dict[str, tuple[_CacheFingerprint, list[TaskInfo]]] = {}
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
            The backends of the plugins' bundled task catalogs, or the backend directories
            of the configured task directory, plus the backends with a plugin task
            source and the backend directories of each ``CALIB_TASKS_EXTRA_PATHS``
            directory.

        Raises
        ------
        HTTPException
            404 if the configured task directory does not exist.

        """
        if self._base_path is None:
            names = set(load_bundled_task_catalog()["backends"])
        elif not self._base_path.exists():
            raise HTTPException(
                status_code=404, detail=f"Caltasks directory not found: {self._base_path}"
            )
        else:
            names = {
                item.name
                for item in self._list_directories(self._base_path)
                if not item.name.startswith(".") and item.name != "__pycache__"
            }

        names.update(plugin_backends())

        for root in self._extra_paths:
            names.update(
                item.name
                for item in self._list_directories(root)
                if is_extension_module_name(item.name)
            )

        return ListTaskFileBackendsResponse(
            backends=[TaskFileBackend(name=name, path=name) for name in sorted(names)]
        )

    def get_backend_config(self) -> BackendConfigResponse:
        """Get backend configuration from config/app/plugins.yaml.

        Returns
        -------
        BackendConfigResponse
            Backend configuration.

        """
        try:
            config = load_plugins_config()
            default_backend = get_default_backend()
            return BackendConfigResponse(
                default_backend=default_backend,
                backends={
                    name: {
                        "description": (
                            config.backends[name].description if name in config.backends else ""
                        ),
                        "tasks": self.enabled_task_names(name),
                    }
                    for name in get_available_backends()
                },
                categories=resolve_task_groups(
                    default_backend, self._discovered_task_types(default_backend)
                ),
            )
        except Exception as e:
            logger.warning("Failed to load backend config: %s", e)
            return BackendConfigResponse(default_backend=_fallback_default_backend())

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
            Backend name (e.g., "qubex", "qubex_emulator").
        sort_order : str | None
            Sort order for tasks.
        enabled_only : bool
            If True, only return tasks enabled in config/app/plugins.yaml.

        Returns
        -------
        ListTaskInfoResponse
            List of task information.

        """
        _validate_backend_name(backend)
        extra_layers = self._extra_backend_layers(backend)
        plugin_layers = plugin_task_layers(backend)
        required = not extra_layers and not plugin_layers and not self._inherits_tasks(backend)
        backend_path: Path | None = None
        # The plugins' bundled catalogs do not change while the process runs.
        current_mtime = 0.0
        if self._base_path is not None:
            backend_path = self._find_source_backend_path(
                self._base_path, backend, required=required
            )
            if backend_path is not None:
                current_mtime = self._get_directory_mtime_sum(self._base_path, backend_path)
        mtime_layers = list(extra_layers)
        fingerprint_layers = list(plugin_layers)
        lender = task_inheritance().get(backend)
        if lender is not None:
            mtime_layers += self._extra_backend_layers(lender)
            fingerprint_layers += plugin_task_layers(lender)
            if self._base_path is not None:
                lender_path = self._find_source_backend_path(
                    self._base_path, lender, required=False
                )
                if lender_path is not None:
                    current_mtime += self._get_directory_mtime_sum(self._base_path, lender_path)
        current_mtime += sum(
            self._get_directory_mtime_sum(root, path, is_extension_task_entry)
            for root, path in mtime_layers
        )
        # Declared catalogs are resolved once per process, so only their identity counts.
        current_mtime += sum(
            self._get_directory_mtime_sum(source.directory, source.directory, source.include)
            for source in fingerprint_layers
            if isinstance(source, PluginTaskSource)
        )
        fingerprint: _CacheFingerprint = (
            current_mtime,
            tuple(fingerprint_layers),
            _exposure_fingerprint(backend),
        )

        cache_key = (
            f"v{TASK_METADATA_CACHE_VERSION}:{backend}:{sort_order or 'default'}:{enabled_only}"
        )
        cached = self._task_cache.get(cache_key)
        if cached is not None:
            cached_fingerprint, cached_tasks = cached
            if cached_fingerprint == fingerprint:
                logger.debug("Using cached task list for backend: %s", backend)
                return ListTaskInfoResponse(tasks=cached_tasks)

        base_tasks = self._base_tasks(backend, backend_path, required=required)
        tasks = self._overlay_layered_tasks(backend, base_tasks, extra_layers, plugin_layers)

        exposed = resolve_tasks(backend, (task.name for task in tasks))
        available_tasks = set(exposed)
        enriched_tasks = []
        for task in tasks:
            task.category = get_task_category(task.name, backend, task.task_type)
            task.enabled = task.name in available_tasks
            enriched_tasks.append(task)

        if enabled_only:
            enriched_tasks = [t for t in enriched_tasks if t.enabled]

        if sort_order == "name_only":
            enriched_tasks.sort(key=lambda t: t.name)
        elif sort_order == "file_path":
            enriched_tasks.sort(key=lambda t: (t.file_path, t.name))
        elif sort_order == "category":
            task_order = {
                task_name: index
                for index, task_name in enumerate(
                    exposed
                    if has_task_allowlist(backend)
                    else [
                        name
                        for names in resolve_task_groups(
                            backend, ((task.name, task.task_type) for task in tasks)
                        ).values()
                        for name in names
                    ]
                )
            }
            enriched_tasks.sort(
                key=lambda task: (task_order.get(task.name, len(task_order)), task.name)
            )
        else:
            enriched_tasks.sort(key=lambda t: (t.task_type or "", t.name))

        self._task_cache[cache_key] = (fingerprint, enriched_tasks)

        return ListTaskInfoResponse(tasks=enriched_tasks)

    def enabled_task_names(self, backend: str) -> list[str]:
        """Return the tasks ``backend`` exposes, as ``resolve_tasks`` resolves them.

        A backend with an explicit ``tasks`` list in ``plugins.yaml`` needs no task
        discovery. Otherwise every task its sources define is exposed, minus
        ``disabled_tasks``; a backend whose tasks cannot be found exposes none.
        """
        if has_task_allowlist(backend):
            return get_tasks(backend)
        return resolve_tasks(backend, (name for name, _ in self._discovered_task_types(backend)))

    def _discovered_task_types(self, backend: str) -> list[tuple[str, str | None]]:
        """Return ``(task name, task type)`` of every task ``backend`` defines.

        Empty for a backend with an explicit ``tasks`` list, which needs none, and for a
        backend whose tasks cannot be found.
        """
        if not backend or has_task_allowlist(backend):
            return []
        try:
            tasks = self.list_task_info(backend).tasks
        except HTTPException as exc:
            logger.debug("No tasks found for backend %s: %s", backend, exc.detail)
            return []
        return [(task.name, task.task_type) for task in tasks]

    def task_names(self, backend: str) -> list[str]:
        """Return the task names of ``backend`` in source file order.

        Built-in tasks come from the bundled task catalogs. For a configured task directory,
        the backend directory's sources are parsed; a missing backend has no tasks. Plugin
        tasks, then tasks of ``CALIB_TASKS_EXTRA_PATHS``, replace base tasks in place or
        follow them.
        """
        _validate_backend_name(backend)
        extra_layers = self._extra_backend_layers(backend)
        plugin_layers = plugin_task_layers(backend)
        layered = bool(extra_layers or plugin_layers) or self._inherits_tasks(backend)
        tasks: list[TaskInfo] = []
        if self._base_path is None:
            try:
                tasks = self._builtin_tasks(backend)
            except HTTPException as exc:
                if exc.status_code != 404 or not layered:
                    raise
            tasks.sort(key=lambda task: (task.file_path, task.name))
        else:
            backend_path = self._base_path / backend
            if backend_path.is_dir():
                tasks = self._discover_source_tasks(self._base_path, backend_path)
            elif not layered:
                logger.warning("Backend directory not found: %s", backend_path)
                return []
        overlaid = self._overlay_layered_tasks(backend, tasks, extra_layers, plugin_layers)
        return [task.name for task in overlaid]

    # --- Private helpers ---

    @staticmethod
    def _list_directories(path: Path) -> list[Path]:
        """Return the subdirectories of ``path`` in name order; unreadable means none."""
        try:
            return sorted(item for item in path.iterdir() if item.is_dir())
        except OSError as exc:
            logger.warning("Cannot list task directory %s: %s", path, exc)
            return []

    def _extra_backend_layers(self, backend: str) -> list[ExtraLayer]:
        """Return the ``CALIB_TASKS_EXTRA_PATHS`` directories that hold ``backend``.

        Each backend directory must resolve inside its custom task directory; one that
        does not is skipped with a warning instead of failing the whole catalog.
        """
        if not is_extension_module_name(backend):
            return []
        layers: list[ExtraLayer] = []
        for root in self._extra_paths:
            try:
                path = self._find_source_backend_path(root, backend, required=False)
            except HTTPException as exc:
                logger.warning("Skipping custom task backend %s in %s: %s", backend, root, exc)
                continue
            if path is not None:
                layers.append((root, path))
        return layers

    def _inherits_tasks(self, backend: str) -> bool:
        """Whether ``backend`` borrows from a backend that defines tasks of its own.

        Such a backend lists the borrowed tasks even when it has no task source itself.
        Only the lender's own sources count, so a cycle of inheriting backends ends here. A
        configured ``CALIB_TASKS_PATH`` keeps its rule that a backend needs its own
        directory there, so a lender's directory alone does not count.
        """
        lender = task_inheritance().get(backend)
        if lender is None or lender == backend:
            return False
        if self._extra_backend_layers(lender):
            return True
        if any(
            isinstance(layer, PluginTaskSource) or declared_catalog_tasks(layer)
            for layer in plugin_task_layers(lender)
        ):
            return True
        if self._base_path is not None:
            return False
        return bool(load_bundled_task_catalog()["backends"].get(lender))

    def _base_tasks(
        self, backend: str, backend_path: Path | None, *, required: bool
    ) -> list[TaskInfo]:
        """Return the built-in or ``CALIB_TASKS_PATH`` tasks of ``backend``.

        With ``required`` false, a backend the base lacks has no tasks instead of a 404.
        """
        if self._base_path is None:
            try:
                return self._builtin_tasks(backend)
            except HTTPException as exc:
                if required or exc.status_code != 404:
                    raise
                return []
        if backend_path is None:
            return []
        return self._source_tasks(self._base_path, backend, backend_path)

    def _overlay_layered_tasks(
        self,
        backend: str,
        tasks: list[TaskInfo],
        extra_layers: list[ExtraLayer],
        plugin_layers: list[PluginTaskLayer],
    ) -> list[TaskInfo]:
        """Overlay the plugin, then the ``CALIB_TASKS_EXTRA_PATHS``, tasks of ``backend``.

        A backend whose manifest sets ``inherits_tasks_from`` also follows the plugin and
        custom tasks it borrows from that backend, as the workflow routes its borrowed
        tasks to the lender's current classes. Without a ``plugins.yaml`` task list, it
        borrows every lender task it does not define, minus its ``disabled_tasks``. A
        backend without base tasks of its own holds no catalog copies of the lender's base
        declarations, so it borrows those as well, listed or not.
        """
        has_base = bool(tasks)
        plugin_overlay = self._plugin_tasks(plugin_layers)
        extra_overlay = merge_overlay_layers(
            self._extension_tasks(root, path) for root, path in extra_layers
        )
        if plugin_overlay:
            tasks = overlay_tasks(tasks, plugin_overlay)
        if extra_overlay:
            tasks = overlay_tasks(tasks, extra_overlay)
        lender = task_inheritance().get(backend)
        if lender is None:
            return tasks
        lender_sources = plugin_task_layers(lender)
        lender_layers = self._extra_backend_layers(lender)
        allowlist = has_task_allowlist(backend)
        # A listed backend's catalog already holds the lender's base declarations of its
        # listed tasks; without a list, every lender task is borrowed here.
        if allowlist and has_base and not lender_sources and not lender_layers:
            return tasks
        lender_path = (
            None
            if self._base_path is None
            else self._find_source_backend_path(self._base_path, lender, required=False)
        )
        lender_base = {
            task.name: task for task in self._base_tasks(lender, lender_path, required=False)
        }
        lender_overlay = merge_overlay_layers(
            [
                self._plugin_tasks(lender_sources).values(),
                *(self._extension_tasks(root, path) for root, path in lender_layers),
            ]
        )
        lender_tasks = {**lender_base, **lender_overlay}
        return borrow_overlay_tasks(
            tasks,
            configured=resolve_inherited_tasks(backend, sorted(lender_tasks)),
            lender_base=lender_base,
            lender_overlay=lender_tasks if not allowlist or not has_base else lender_overlay,
            own_overlay=plugin_overlay.keys() | extra_overlay.keys(),
        )

    def _discover_source_tasks(
        self,
        base_path: Path,
        backend_path: Path,
        include: Callable[[str, bool], bool] | None = None,
        *,
        include_package_init: bool = False,
    ) -> list[TaskInfo]:
        """Parse the task sources of a backend directory inside ``base_path``.

        Sources are read statically and never imported; rejected documentation
        declarations are recorded in ``documentation_errors``. ``include`` and
        ``include_package_init`` are passed to ``discover_tasks``.
        """
        discovery = discover_tasks(
            base_path, backend_path, include=include, include_package_init=include_package_init
        )
        for error in discovery.documentation_errors:
            if error not in self.documentation_errors:
                self.documentation_errors.append(error)
        return discovery.tasks

    @staticmethod
    def _builtin_tasks(backend: str) -> list[TaskInfo]:
        """Return fresh ``TaskInfo`` records of ``backend`` from its plugin's task catalog.

        Raises
        ------
        HTTPException
            400 for an invalid name, 404 when no bundled catalog lists ``backend``.

        """
        _validate_backend_name(backend)
        try:
            return _catalog_backend_tasks(load_bundled_task_catalog(), backend)
        except CatalogUnavailableError as exc:
            raise HTTPException(
                status_code=404, detail=f"Backend directory not found: {backend}"
            ) from exc

    def _plugin_tasks(self, layers: Sequence[PluginTaskLayer]) -> dict[str, TaskInfo]:
        """Read plugin task layers in load order; the last declaration of a name wins.

        A package is parsed whole, each ``__init__.py`` after its submodules, since the
        workflow registers a module's classes again after the submodules it imports. A
        declared catalog that cannot be loaded adds no tasks.
        """
        return merge_overlay_layers(self._plugin_layer_tasks(layer) for layer in layers)

    def _plugin_layer_tasks(self, layer: PluginTaskLayer) -> list[TaskInfo]:
        if isinstance(layer, PluginTaskCatalog):
            return declared_catalog_tasks(layer) or []
        return self._discover_source_tasks(
            layer.directory,
            layer.directory,
            layer.include,
            include_package_init=layer.is_package,
        )

    def _extension_tasks(self, root: Path, backend_path: Path) -> list[TaskInfo]:
        """Parse a ``CALIB_TASKS_EXTRA_PATHS`` backend directory as the workflow loads it.

        Only entries the workflow imports are parsed, in relative path order, so the
        last declaration of a name is the class the worker registers last.
        """
        return self._discover_source_tasks(root, backend_path, is_extension_task_entry)

    def _source_tasks(self, base_path: Path, backend: str, backend_path: Path) -> list[TaskInfo]:
        """Return the tasks of a configured directory, preferring its generated catalog."""
        try:
            return self._load_directory_catalog_tasks(base_path, backend)
        except CatalogUnavailableError as exc:
            logger.debug("Task catalog unavailable for backend %s: %s", backend, exc)
            return self._discover_source_tasks(base_path, backend_path)

    def _find_source_backend_path(
        self, base_path: Path, backend: str, *, required: bool
    ) -> Path | None:
        """Resolve ``backend`` in ``base_path``; a missing one is None unless ``required``."""
        if not required and not (base_path / backend).exists():
            return None
        return self._resolve_source_backend_path(base_path, backend)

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
    def _get_directory_mtime_sum(
        base_path: Path,
        directory: Path,
        include: Callable[[str, bool], bool] | None = None,
    ) -> float:
        """Calculate sum of modification times for all Python files in directory."""
        mtime_sum = sum(
            entry.stat.st_mtime for entry in iter_python_files(base_path, directory, include)
        )
        with contextlib.suppress(OSError):
            mtime_sum += (base_path / TASK_CATALOG_FILENAME).stat().st_mtime
        return mtime_sum
