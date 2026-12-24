"""Calibration tasks of the ``qblox`` backend.

This package is the task module of the ``qblox`` backend in the plugin spec. Importing it
imports :mod:`~qdash_qblox.tasks.registry`, which registers every task under
``BaseTask.registry["qblox"]``. Each task module defines its own native Qblox Scheduler
schedule builder.
"""

from qdash_qblox.tasks.base import QbloxTask
from qdash_qblox.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_qblox.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

__all__ = [
    "ALL_TASKS",
    "ONE_QUBIT_COARSE_TASKS",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckRamsey",
    "CheckResonatorSpectroscopy",
    "CheckT1",
    "QbloxTask",
]
