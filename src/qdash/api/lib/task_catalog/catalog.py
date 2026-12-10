"""Build the task catalog from task sources.

``scripts/generate_task_catalog.py`` writes the catalog of the built-in sources, the backend
directories of ``src/qdash/workflow/calibtasks/`` and the bundled task packages of the default
workspace plugins (``plugins.BUNDLED_TASK_MODULES``), to ``builtin_task_catalog.json`` (see
``manifest``). The catalog is a JSON object
``{"version": 1, "backends": {<backend>: [<task>, ...]}}`` where each task is a ``TaskInfo`` dump without the runtime-only ``category`` and
``enabled`` fields, sorted by name. ``render_task_catalog`` serializes it with
sorted keys, so the same sources always produce the same bytes.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from qdash.api.lib.task_catalog.discovery import discover_tasks, task_constant_collector
from qdash.api.lib.task_catalog.manifest import TASK_CATALOG_VERSION, TaskCatalog
from qdash.common.config.backend import get_tasks

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from qdash.api.schemas.task_file import TaskInfo

# Fields set from runtime configuration when tasks are listed, never published.
RUNTIME_TASK_FIELDS: Final = frozenset({"category", "enabled"})
# The qubex_emulator backend runs the qubex implementation of every configured task
# it does not define itself.
INHERITING_BACKEND: Final = "qubex_emulator"
INHERITED_BACKEND: Final = "qubex"


class TaskCatalogError(RuntimeError):
    """Task sources cannot be published as a complete catalog."""


def build_task_catalog(base_path: Path, packages: Mapping[str, Path] | None = None) -> TaskCatalog:
    """Return deterministic task metadata for every backend under ``base_path``.

    Backend directories whose names start with ``_`` are skipped. ``packages`` maps a
    backend name to a task package directory outside ``base_path``, such as a bundled
    plugin's ``qdash_qubex/tasks``, whose tasks are listed under that backend. Nothing is
    imported from the task sources.

    Raises
    ------
    TaskCatalogError
        If a backend has both a directory under ``base_path`` and a package, a task
        documentation declaration is not literal, the qubex_emulator backend lists a
        task no qubex source defines, or a run parameter default could not be resolved
        statically.

    """
    collector = task_constant_collector(base_path)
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
        discovery = discover_tasks(root, backend_path, collector)
        discovered[backend] = select_tasks_by_name(discovery.tasks)
        documentation_errors.extend(
            error for error in discovery.documentation_errors if error not in documentation_errors
        )

    if documentation_errors:
        raise TaskCatalogError(
            "Task documentation must be a literal TaskDocumentation(...) call: "
            + "; ".join(documentation_errors)
        )
    inherit_configured_tasks(discovered)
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


def inherit_configured_tasks(discovered: dict[str, dict[str, TaskInfo]]) -> None:
    """Publish the qubex declaration of each configured emulator task the emulator lacks.

    Raises
    ------
    TaskCatalogError
        If ``backend.yaml`` lists a qubex_emulator task that no qubex source defines.

    """
    inherited_tasks = discovered.get(INHERITED_BACKEND, {})
    inheriting_tasks = discovered.setdefault(INHERITING_BACKEND, {})
    for task_name in get_tasks(INHERITING_BACKEND):
        if task_name in inheriting_tasks:
            continue
        inherited = inherited_tasks.get(task_name)
        if inherited is None:
            raise TaskCatalogError(
                f"backend.yaml lists '{task_name}' for the {INHERITING_BACKEND} backend, "
                f"but no {INHERITED_BACKEND} task defines it"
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
