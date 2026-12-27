"""Calibration tasks of the ``qm`` backend.

This package is the task module of the ``qm`` backend in the plugin spec. Importing it
imports :mod:`~qdash_qm.tasks.registry`, which registers every task under
``BaseTask.registry["qm"]``; a new task or category changes only the registry, never
this module. The plugin names :data:`TASK_CATALOG` as the backend's declared ``task_catalog``,
so the QDash API lists the live task classes instead of parsing source files. The API imports
this module only when it lists the backend's tasks.

The tasks live in category packages, such as :mod:`~qdash_qm.tasks.one_qubit_coarse`
and :mod:`~qdash_qm.tasks.measurement`, and each task module defines its own QUA program.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_qm.tasks.registry import ALL_TASKS

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

__all__ = ["ALL_TASKS", "TASK_CATALOG"]

TASK_CATALOG: tuple[type[BaseTask], ...] = ALL_TASKS
"""Every task the backend offers, in the order the QDash API lists them."""
