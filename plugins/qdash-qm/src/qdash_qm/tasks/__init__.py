"""Calibration tasks of the ``qm`` backend.

This package is the own task module of the ``qm`` backend in the plugin spec. Defining each
task class registers it under ``BaseTask.registry["qm"]``; the QDash task loader imports this
package through the spec or a ``task_modules`` entry in ``plugins.yaml``.
"""

from typing import Final

from qdash_qm.tasks.base import QMTask
from qdash_qm.tasks.check_resonator_spectroscopy import CheckResonatorSpectroscopy
from qdash_qm.tasks.check_t1 import CheckT1

# In the order a new qubit is brought up.
ALL_TASKS: Final[tuple[type[QMTask], ...]] = (CheckResonatorSpectroscopy, CheckT1)

__all__ = ["ALL_TASKS", "CheckResonatorSpectroscopy", "CheckT1", "QMTask"]
