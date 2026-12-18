"""Every task of the ``qm`` backend, grouped by category.

Importing this module imports each category package, and defining a task class registers it
under ``BaseTask.registry["qm"]``. A new category adds its package import and its tuple here
and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qm.tasks.one_qubit_coarse import CheckResonatorSpectroscopy, CheckT1

if TYPE_CHECKING:
    from qdash_qm.tasks.base import QMTask

# In the order a new qubit is brought up: CheckT1 reads the readout frequency stored first.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[QMTask], ...]] = (CheckResonatorSpectroscopy, CheckT1)

ALL_TASKS: Final[tuple[type[QMTask], ...]] = (*ONE_QUBIT_COARSE_TASKS,)

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS"]
