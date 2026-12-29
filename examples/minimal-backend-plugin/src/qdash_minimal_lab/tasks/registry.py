"""Every task of the ``minimal_lab`` backend, grouped by category.

The QDash task loader loads exactly the tasks of ``ALL_TASKS``. A new category adds its package
import and its tuple here and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_minimal_lab.tasks.one_qubit_coarse import CheckT1

if TYPE_CHECKING:
    from qdash_minimal_lab.tasks.base import (
        MinimalLabTask,
    )

# In the order a new qubit is brought up: each task may read what the ones before it stored.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[MinimalLabTask], ...]] = (CheckT1,)

ALL_TASKS: Final[tuple[type[MinimalLabTask], ...]] = ONE_QUBIT_COARSE_TASKS

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS"]
