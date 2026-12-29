"""Calibration tasks of the ``minimal_lab`` backend.

This package is the backend's task module in the plugin spec. The QDash task loader loads the
tasks :data:`ALL_TASKS` lists, which :mod:`~qdash_minimal_lab.tasks.registry` collects; a new task or
category changes only the registry, never this module. The plugin names
:data:`TASK_CATALOG` as the backend's declared ``task_catalog``, so the
QDash API lists the live task classes instead of parsing source files. The API imports this
module only when it lists the backend's tasks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_minimal_lab.tasks.registry import ALL_TASKS

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

__all__ = ["ALL_TASKS", "TASK_CATALOG"]

TASK_CATALOG: tuple[type[BaseTask], ...] = ALL_TASKS
"""Every task the backend offers, in the order the QDash API lists them."""
