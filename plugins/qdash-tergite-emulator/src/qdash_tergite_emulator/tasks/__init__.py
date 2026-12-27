"""Calibration tasks of the ``tergite_emulator`` backend.

This package is the task module of the ``tergite_emulator`` backend in the plugin spec. Importing it
imports :mod:`~qdash_tergite_emulator.tasks.registry`, which registers every task under
``BaseTask.registry["tergite_emulator"]``; a new task or category changes only the registry, never
this module. The plugin names :data:`TASK_CATALOG` as the backend's declared ``task_catalog``,
so the QDash API lists the live task classes instead of parsing source files. The API imports
this module only when it lists the backend's tasks.

The tasks live in category packages, such as
:mod:`~qdash_tergite_emulator.tasks.one_qubit_coarse`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_tergite_emulator.tasks.registry import ALL_TASKS

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

__all__ = ["ALL_TASKS", "TASK_CATALOG"]

TASK_CATALOG: tuple[type[BaseTask], ...] = ALL_TASKS
"""Every task the backend offers, in the order the QDash API lists them."""
