"""Calibration tasks of the ``tergite_emulator`` backend.

This package is the own task module of the ``tergite_emulator`` backend in the plugin spec.
Importing it imports :mod:`~qdash_tergite_emulator.tasks.registry`, which registers every task
under ``BaseTask.registry["tergite_emulator"]``; the QDash task loader imports it through the
spec or a ``task_modules`` entry in ``plugins.yaml``. The tasks live in category packages,
such as :mod:`~qdash_tergite_emulator.tasks.one_qubit_coarse`.
"""

from qdash_tergite_emulator.tasks.base import TergiteEmulatorTask
from qdash_tergite_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_tergite_emulator.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

__all__ = [
    "ALL_TASKS",
    "ONE_QUBIT_COARSE_TASKS",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckRamsey",
    "CheckResonatorSpectroscopy",
    "CheckT1",
    "TergiteEmulatorTask",
]
