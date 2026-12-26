"""Build the task catalog from task sources.

``scripts/generate_task_catalog.py`` builds the catalog of the bundled task packages of the
installed plugins (``plugins.bundled_task_modules``) and writes each backend's tasks to the
catalog file its plugin ships (see ``manifest``). A catalog is a JSON object
``{"version": 1, "backends": {<backend>: [<task>, ...]}}`` where each task is a ``TaskInfo``
dump without the runtime-only ``category`` and ``enabled`` fields, sorted by name.
``render_task_catalog`` serializes it with sorted keys, so the same sources always produce
the same bytes.
"""

from __future__ import annotations

import json
import os
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.api.lib.task_catalog.discovery import discover_tasks, task_constant_collector
from qdash.api.lib.task_catalog.manifest import (
    RUNTIME_TASK_FIELDS,
    TASK_CATALOG_VERSION,
    TaskCatalog,
    load_bundled_task_catalog,
)
from qdash.api.lib.task_catalog.parameter_helpers import installed_parameter_helpers
from qdash.api.lib.task_catalog.plugins import bundled_task_directories, task_inheritance
from qdash.common.config.plugins import resolve_inherited_tasks

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.api.lib.task_catalog.parameter_helpers import ParameterHelpers
    from qdash.api.schemas.task_file import TaskInfo


class TaskCatalogError(RuntimeError):
    """Task sources cannot be published as a complete catalog."""


def build_task_catalog(
    base_path: Path,
    packages: Mapping[str, Path] | None = None,
    inheritance: Mapping[str, str] | None = None,
    helpers: ParameterHelpers | None = None,
    *,
    allow_undefined_tasks: bool = False,
) -> TaskCatalog:
    """Return deterministic task metadata for every backend under ``base_path``.

    Backend directories whose names start with ``_`` are skipped. ``packages`` maps a
    backend name to a task package directory outside ``base_path``, such as a bundled
    plugin's ``qdash_qubex/tasks``, whose tasks are listed under that backend.
    ``inheritance`` maps a backend to the backend it inherits its unimplemented tasks from;
    it defaults to the registered manifests' ``inherits_tasks_from``. ``helpers`` reads the
    backend helper calls of parameter declarations and defaults to the parameter helpers of
    the installed backend plugins. With ``allow_undefined_tasks``, a task that ``plugins.yaml``
    lists for an inheriting backend but no source defines is left out instead of rejected.
    Nothing is imported from the task sources.

    Raises
    ------
    TaskCatalogError
        If a backend has both a directory under ``base_path`` and a package, a task
        documentation declaration is not literal, an inheriting backend lists a task
        that neither it nor the backend it inherits from defines (unless
        ``allow_undefined_tasks``), or a run parameter default could not be resolved statically.

    """
    collector = task_constant_collector(base_path)
    helpers = installed_parameter_helpers() if helpers is None else helpers
    sources = [
        (backend_path.name, base_path, backend_path)
        for backend_path in sorted(base_path.iterdir())
        if backend_path.is_dir() and not backend_path.name.startswith("_")
    ]
    for backend, package_path in sorted((packages or {}).items()):
        if any(name == backend for name, _, _ in sources):
            raise TaskCatalogError(
                f"Backend {backend!r} has both a directory under {base_path} and the task "
                f"package {package_path}"
            )
        sources.append((backend, package_path, package_path))
    discovered: dict[str, dict[str, TaskInfo]] = {}
    documentation_errors: list[str] = []
    for backend, root, backend_path in sorted(sources):
        discovery = discover_tasks(root, backend_path, collector, helpers=helpers)
        discovered[backend] = select_tasks_by_name(discovery.tasks)
        documentation_errors.extend(
            error for error in discovery.documentation_errors if error not in documentation_errors
        )

    if documentation_errors:
        raise TaskCatalogError(
            "Task documentation must be a literal TaskDocumentation(...) call: "
            + "; ".join(documentation_errors)
        )
    inherit_configured_tasks(
        discovered,
        task_inheritance() if inheritance is None else inheritance,
        allow_undefined_tasks=allow_undefined_tasks,
    )
    _check_run_parameter_defaults(discovered)
    return {
        "version": TASK_CATALOG_VERSION,
        "backends": {
            backend: [
                task.model_dump(mode="json", exclude=set(RUNTIME_TASK_FIELDS))
                for task in sorted(tasks_by_name.values(), key=lambda task: task.name)
            ]
            for backend, tasks_by_name in discovered.items()
        },
    }


def render_task_catalog(catalog: TaskCatalog) -> str:
    """Serialize a catalog deterministically, as written to the manifest."""
    return json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


def select_tasks_by_name(tasks: Iterable[TaskInfo]) -> dict[str, TaskInfo]:
    """Keep one declaration per task name, preferring the most complete one.

    A declaration with a ``task_type`` wins, then the one with more parameters;
    on a tie the first in discovery order is kept.
    """
    selected: dict[str, TaskInfo] = {}
    for task in tasks:
        current = selected.get(task.name)
        if current is None or _completeness(task) > _completeness(current):
            selected[task.name] = task
    return selected


def _completeness(task: TaskInfo) -> tuple[bool, int]:
    return task.task_type is not None, len(task.input_parameters) + len(task.run_parameters)


def inherit_configured_tasks(
    discovered: dict[str, dict[str, TaskInfo]],
    inheritance: Mapping[str, str],
    *,
    allow_undefined_tasks: bool = False,
) -> None:
    """Publish the lender's declaration of each borrowed task an inheriting backend lacks.

    ``inheritance`` maps a backend to the backend it inherits from. Only backends whose
    sources this catalog covers inherit, and only from the lender's own declarations:
    inheritance does not chain. The borrowed tasks are those ``resolve_inherited_tasks``
    names: the ``plugins.yaml`` list of the backend, or every lender task when the backend
    has none, minus its ``disabled_tasks``.

    Raises
    ------
    TaskCatalogError
        If ``plugins.yaml`` lists a task for an inheriting backend that the backend it
        inherits from does not define either, unless ``allow_undefined_tasks``.

    """
    own_tasks = {backend: set(tasks) for backend, tasks in discovered.items()}
    for backend, lender in sorted(inheritance.items()):
        inheriting_tasks = discovered.get(backend)
        if inheriting_tasks is None:
            continue
        lender_tasks = discovered.get(lender, {})
        lender_own = sorted(own_tasks.get(lender, set()))
        for task_name in resolve_inherited_tasks(backend, lender_own):
            if task_name in own_tasks[backend]:
                continue
            inherited = lender_tasks.get(task_name)
            if inherited is None or task_name not in own_tasks.get(lender, set()):
                if allow_undefined_tasks:
                    continue
                raise TaskCatalogError(
                    f"plugins.yaml lists '{task_name}' for the {backend} backend, "
                    f"but no {lender} task defines it"
                )
            inheriting_tasks[task_name] = inherited.model_copy(deep=True)


def _check_run_parameter_defaults(discovered: dict[str, dict[str, TaskInfo]]) -> None:
    unresolved = [
        f"{backend}.{task.name}.{name}"
        for backend, tasks_by_name in discovered.items()
        for task in tasks_by_name.values()
        for name, metadata in task.run_parameters.items()
        if "value" not in metadata
    ]
    if unresolved:
        raise TaskCatalogError(
            "Run parameter defaults could not be resolved. Ensure all workspace dependencies "
            "are available by running this script with `uv run --all-packages`: "
            + ", ".join(unresolved)
        )


def active_task_catalog() -> TaskCatalog:
    """Serve shipped metadata except in a lab API that reloads on editable source changes."""
    if os.environ.get("QDASH_LAB_MODE") == "1":
        return _lab_task_catalog()
    return load_bundled_task_catalog()


@cache
def _lab_task_catalog() -> TaskCatalog:
    """One static scan per reloaded API process, without modifying the checkout.

    ``plugins.yaml`` may list tasks that only a ``CALIB_TASKS_EXTRA_PATHS`` directory defines,
    which ``TaskFileService`` overlays later, so the scan accepts them like a shipped catalog.
    """
    base = Path(__file__).resolve().parents[3] / "workflow" / "calibtasks"
    return build_task_catalog(base, bundled_task_directories(), allow_undefined_tasks=True)
