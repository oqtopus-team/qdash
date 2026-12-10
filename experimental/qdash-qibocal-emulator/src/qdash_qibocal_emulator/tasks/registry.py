"""Every task of the ``qibocal_emulator`` backend, grouped by category.

Importing this module imports each category package, and defining a task class registers it
under ``BaseTask.registry["qibocal_emulator"]``. A new category adds its package import and
its tuple here and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qibocal_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckResonatorSpectroscopy,
    CheckT1,
)

if TYPE_CHECKING:
    from qdash_qibocal_emulator.tasks.base import QibocalEmulatorTask

# In the order a new qubit is brought up: each task reads what the previous ones stored.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[QibocalEmulatorTask], ...]] = (
    CheckResonatorSpectroscopy,
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckT1,
)

ALL_TASKS: Final[tuple[type[QibocalEmulatorTask], ...]] = (*ONE_QUBIT_COARSE_TASKS,)

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS"]
