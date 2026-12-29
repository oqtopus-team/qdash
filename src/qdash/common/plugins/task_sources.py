"""The ordered task sources of a backend, shared by the worker and the API task catalog.

A backend's calibration tasks come from these plugin sources, and a later source replaces a
task of the same name from an earlier one:

1. The backend's own: the ``task_modules`` of the ``BackendSpec`` that provides it.
2. The ``task_modules`` of its ``plugins.yaml`` entry, in the listed order.
3. The ``modules`` of each ``TaskSpec`` for the backend, in plugin id order.

The directories of ``CALIB_TASKS_EXTRA_PATHS`` come after all of them.

This module only orders references: it imports no task module and checks no name. The worker
(``qdash.workflow.calibtasks.loader``) imports the modules, and the API
(``qdash.api.lib.task_catalog.plugins``) parses their sources or reads the declared catalog.
Each caller passes the specs and configuration it read, because they treat a failure
differently: the worker raises, so a run never uses an incomplete task set, while the API logs
the problem and lists the other tasks.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.plugin_sdk import BackendSpec, PluginSpec, TaskSpec


class TaskSourceKind(Enum):
    """Where a task source is declared."""

    OWN = "own"
    CONFIGURED = "configured"
    CONTRIBUTED = "contributed"


@dataclass(frozen=True)
class TaskSource:
    """Task modules one declaration adds to a backend, in load order.

    ``catalog`` is the ``"<module>:<attribute>"`` reference that describes the tasks of
    ``modules`` to the API in place of parsing them; the worker ignores it. ``plugin`` is the
    declaring plugin, or ``None`` for a ``plugins.yaml`` entry.
    """

    kind: TaskSourceKind
    modules: tuple[str, ...]
    catalog: str | None = None
    plugin: PluginSpec | None = None


def order_task_sources(
    backend: str,
    *,
    backend_specs: Iterable[tuple[PluginSpec, BackendSpec]],
    configured_modules: Iterable[str],
    task_specs: Iterable[tuple[PluginSpec, TaskSpec]],
) -> tuple[TaskSource, ...]:
    """Return the task sources of ``backend`` in load order.

    ``configured_modules`` are returned as written, repeated and malformed names included.
    A module that a ``TaskSpec`` names after the backend itself or an earlier ``TaskSpec``
    does is dropped: loading it again would undo the sources in between.

    A ``TaskSpec`` with a catalog is one unit, because the catalog does not tell which module
    defines a task. It is dropped when it names no new module, and otherwise keeps all its
    modules, so the worker loads at its position exactly the tasks the API lists there.
    """
    seen: set[str] = set()

    def unseen(modules: Iterable[str]) -> tuple[str, ...]:
        fresh = tuple(module for module in dict.fromkeys(modules) if module not in seen)
        seen.update(fresh)
        return fresh

    own = [
        TaskSource(TaskSourceKind.OWN, unseen(spec.task_modules), spec.task_catalog, plugin)
        for plugin, spec in backend_specs
        if spec.name == backend
    ]
    configured = [TaskSource(TaskSourceKind.CONFIGURED, (module,)) for module in configured_modules]
    contributed = [
        TaskSource(
            TaskSourceKind.CONTRIBUTED,
            fresh if spec.catalog is None else spec.modules,
            spec.catalog,
            plugin,
        )
        for plugin, spec in task_specs
        if spec.backend == backend and (fresh := unseen(spec.modules))
    ]
    return (*own, *configured, *contributed)
