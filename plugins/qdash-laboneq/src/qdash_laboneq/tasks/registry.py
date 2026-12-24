"""Every task of the ``laboneq`` backend, grouped by category.

Importing this module imports each category package, and defining a task class registers it
under ``BaseTask.registry["laboneq"]``. A new category adds its package import and its tuple
here and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_laboneq.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)

if TYPE_CHECKING:
    from qdash_laboneq.tasks.base import LabOneQTask

# In the order a new qubit is brought up: each task may read what the ones before it stored.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[LabOneQTask], ...]] = (
    CheckResonatorSpectroscopy,
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckT1,
    CheckRamsey,
)

ALL_TASKS: Final[tuple[type[LabOneQTask], ...]] = ONE_QUBIT_COARSE_TASKS

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS"]
