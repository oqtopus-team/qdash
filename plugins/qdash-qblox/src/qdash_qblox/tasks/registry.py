"""Every task of the ``qblox`` backend, grouped by category.

Importing this module imports each category package, and defining a task class registers it
under ``BaseTask.registry["qblox"]``. A new category adds its package import and its tuple
here and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qblox.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)

if TYPE_CHECKING:
    from qdash_qblox.tasks.base import QbloxTask

# In the order a new qubit is brought up: each task may read what the ones before it stored.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[QbloxTask], ...]] = (
    CheckResonatorSpectroscopy,
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckT1,
    CheckRamsey,
)

ALL_TASKS: Final[tuple[type[QbloxTask], ...]] = ONE_QUBIT_COARSE_TASKS

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS"]
