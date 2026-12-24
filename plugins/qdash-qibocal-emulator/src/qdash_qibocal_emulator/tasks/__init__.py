"""Calibration tasks of the ``qibocal_emulator`` backend.

This package is the own task module of the ``qibocal_emulator`` backend in the plugin spec.
Importing it imports :mod:`~qdash_qibocal_emulator.tasks.registry`, which registers every task
under ``BaseTask.registry["qibocal_emulator"]``; the QDash task loader imports it through the
spec or a ``task_modules`` entry in ``plugins.yaml``. The tasks live in category packages,
such as :mod:`~qdash_qibocal_emulator.tasks.one_qubit_coarse`.
"""

from qdash_qibocal_emulator.tasks.base import QibocalEmulatorTask
from qdash_qibocal_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_qibocal_emulator.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

__all__ = [
    "ALL_TASKS",
    "ONE_QUBIT_COARSE_TASKS",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckResonatorSpectroscopy",
    "CheckT1",
    "QibocalEmulatorTask",
]
