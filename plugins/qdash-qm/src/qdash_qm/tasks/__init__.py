"""Calibration tasks of the ``qm`` backend.

This package is the own task module of the ``qm`` backend in the plugin spec. Importing it
imports :mod:`~qdash_qm.tasks.registry`, which registers every task under
``BaseTask.registry["qm"]``; the QDash task loader imports it through the spec or a
``task_modules`` entry in ``plugins.yaml``. The tasks live in category packages, such as
:mod:`~qdash_qm.tasks.one_qubit_coarse`, and each task module defines its own QUA program.
"""

from qdash_qm.tasks.base import QMTask
from qdash_qm.tasks.one_qubit_coarse import CheckResonatorSpectroscopy, CheckT1
from qdash_qm.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

__all__ = [
    "ALL_TASKS",
    "ONE_QUBIT_COARSE_TASKS",
    "CheckResonatorSpectroscopy",
    "CheckT1",
    "QMTask",
]
