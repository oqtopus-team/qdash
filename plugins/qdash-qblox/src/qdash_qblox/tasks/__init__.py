"""Calibration tasks of the ``qblox`` backend.

This package is the task module of the ``qblox`` backend in the plugin spec. Importing it
imports :mod:`~qdash_qblox.tasks.registry`, which registers every task under
``BaseTask.registry["qblox"]``; a new task or category changes only the registry, never
this module. The plugin names :data:`TASK_CATALOG` as the backend's declared ``task_catalog``,
so the QDash API lists the live task classes instead of parsing source files. The API imports
this module only when it lists the backend's tasks.

Each task module defines its own native Qblox Scheduler schedule builder.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_qblox.tasks.registry import ALL_TASKS

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

__all__ = ["ALL_TASKS", "TASK_CATALOG"]

TASK_CATALOG: tuple[type[BaseTask], ...] = ALL_TASKS
"""Every task the backend offers, in the order the QDash API lists them."""
