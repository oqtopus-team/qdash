"""Calibration tasks of the ``laboneq`` backend.

This package is the task module of the ``laboneq`` backend in the plugin spec. Importing it
imports :mod:`~qdash_laboneq.tasks.registry`, which registers every task under
``BaseTask.registry["laboneq"]``; the QDash task loader imports it through the spec or a
``task_modules`` entry in ``plugins.yaml``. Each task describes one native laboneq-applications
experiment and analyzes its acquisition; none of them imports ``laboneq``.
"""

from qdash_laboneq.tasks.base import LabOneQTask
from qdash_laboneq.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_laboneq.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

__all__ = [
    "ALL_TASKS",
    "ONE_QUBIT_COARSE_TASKS",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckRamsey",
    "CheckResonatorSpectroscopy",
    "CheckT1",
    "LabOneQTask",
]
