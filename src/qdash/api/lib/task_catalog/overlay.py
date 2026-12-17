"""Overlay custom task directories on a base task list, as the workflow registers them.

The workflow loads the directories in ``CALIB_TASKS_EXTRA_PATHS`` after the built-in tasks,
in order, and the modules of each in relative path order; a later class with the same
backend and name replaces an earlier one. The catalog applies the same rule to the parsed
declarations, which ``discover_tasks`` returns in that path order: the last declaration of a
name wins, an overlay task replaces the base task of the same name in place, and tasks the
base lacks are appended in overlay order.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from qdash.api.schemas.task_file import TaskInfo


def merge_overlay_layers(layers: Iterable[Iterable[TaskInfo]]) -> dict[str, TaskInfo]:
    """Return one declaration per task name across ``layers``; the last declaration wins.

    Unlike the built-in catalog, which keeps the most complete declaration, this follows the
    workflow's registration order, so the API lists the class the worker runs.
    """
    merged: dict[str, TaskInfo] = {}
    for layer in layers:
        for task in layer:
            merged[task.name] = task
    return merged


def overlay_tasks(base: Iterable[TaskInfo], overlay: Mapping[str, TaskInfo]) -> list[TaskInfo]:
    """Return ``base`` with each task ``overlay`` names replaced, then the new overlay tasks.

    A replaced task keeps the position of its first base declaration; later base
    declarations of the same name are dropped.
    """
    merged: list[TaskInfo] = []
    placed: set[str] = set()
    for task in base:
        replacement = overlay.get(task.name)
        if replacement is None:
            merged.append(task)
        elif task.name not in placed:
            merged.append(replacement)
            placed.add(task.name)
    merged.extend(task for name, task in overlay.items() if name not in placed)
    return merged


def borrow_overlay_tasks(
    tasks: list[TaskInfo],
    *,
    configured: Iterable[str],
    lender_base: Mapping[str, TaskInfo],
    lender_overlay: Mapping[str, TaskInfo],
    own_overlay: Collection[str],
) -> list[TaskInfo]:
    """Point configured borrowed tasks at the lender backend's overlay declarations.

    A backend whose manifest sets ``inherits_tasks_from`` runs the lender's class of each
    configured task it does not implement itself, including a custom class of the lender. A configured task follows the lender's overlay
    declaration unless the borrowing backend's own overlay defines it, or its base
    declaration is its own rather than a copy of the lender's base declaration.
    """
    result = list(tasks)
    positions = {task.name: index for index, task in enumerate(result)}
    for name in configured:
        lent = lender_overlay.get(name)
        if lent is None or name in own_overlay:
            continue
        index = positions.get(name)
        if index is None:
            positions[name] = len(result)
            result.append(lent.model_copy(deep=True))
        elif result[index] == lender_base.get(name):
            result[index] = lent.model_copy(deep=True)
    return result
