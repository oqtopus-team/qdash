"""Every task of the ``qm`` backend, grouped by category.

Importing this module imports each category package, and defining a task class registers it
under ``BaseTask.registry["qm"]``. A new category adds its package import and its tuple here
and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qm.tasks.measurement import ReadoutClassification
from qdash_qm.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
    CheckT2Echo,
)

if TYPE_CHECKING:
    from qdash_qm.tasks.base import QMTask

# In the order a new qubit is brought up: each task may read what the ones before it stored.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[QMTask], ...]] = (
    CheckResonatorSpectroscopy,
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckT1,
    CheckRamsey,
    CheckT2Echo,
)
MEASUREMENT_TASKS: Final[tuple[type[QMTask], ...]] = (ReadoutClassification,)

ALL_TASKS: Final[tuple[type[QMTask], ...]] = (*ONE_QUBIT_COARSE_TASKS, *MEASUREMENT_TASKS)

__all__ = ["ALL_TASKS", "MEASUREMENT_TASKS", "ONE_QUBIT_COARSE_TASKS"]
