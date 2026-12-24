"""Calibration tasks of the ``minimal_lab`` backend.

This package is the backend's task module in the plugin spec. Importing it imports
:mod:`~qdash_minimal_lab.tasks.registry`, which registers every task. The plugin names
:data:`TASK_CATALOG` as the backend's declared ``task_catalog``, so the
QDash API lists the live task classes instead of parsing source files. The API imports this
module only when it lists the backend's tasks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_minimal_lab.tasks.one_qubit_coarse import CheckT1
from qdash_minimal_lab.tasks.registry import (
    ALL_TASKS,
    ONE_QUBIT_COARSE_TASKS,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS", "TASK_CATALOG", "CheckT1"]

TASK_CATALOG: tuple[type[BaseTask], ...] = ALL_TASKS
"""Every task the backend offers, in the order the QDash API lists them."""
