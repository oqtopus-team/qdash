"""Calibration tasks of the ``qibocal`` backend.

Importing this package registers every task under ``BaseTask.registry["qibocal"]``; the
QDash task loader imports it through the ``qdash.calibtasks`` entry point or a
``task_modules`` entry in ``backend.yaml``.
"""

from qdash_qibocal.tasks.base import QibocalTask
from qdash_qibocal.tasks.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qibocal.tasks.check_rabi import CheckRabi
from qdash_qibocal.tasks.check_resonator_spectroscopy import CheckResonatorSpectroscopy
from qdash_qibocal.tasks.check_t1 import CheckT1

__all__ = [
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckResonatorSpectroscopy",
    "CheckT1",
    "QibocalTask",
]
