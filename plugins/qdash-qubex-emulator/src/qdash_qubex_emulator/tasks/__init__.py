"""Calibration tasks of the ``qubex_emulator`` backend.

This package is the own task module of the ``qubex_emulator`` backend in the
``qdash-qubex-emulator`` plugin spec. The backend
runs the production Qubex task implementations against ``QubexEmulatorExperiment``, a
Qubex-compatible simulator, so an emulator execution exercises the same task code, parameter
declarations and result shapes as a hardware run. The only task the package implements itself
is :class:`~qdash_qubex_emulator.tasks.bring_up.QubexEmulatorBringUp`, which seeds a fresh
project with the simulator's device parameters in place of the hardware bring-up tasks the
simulator does not emulate.

Which Qubex tasks the backend offers is decided in one place, the ``qubex_emulator`` section of
``config/app/plugins.yaml``. The backend's manifest sets ``inherits_tasks_from="qubex"``, so
after the QDash task loader has loaded every task source of the backend, it routes each task
listed there that this package does not implement to the ``qubex`` class of the same name.
``tests/tasks/test_backend_sync.py`` fails when that list names a task Qubex no longer has, or
when the default emulator calibration chain can no longer resolve its inputs.
"""

from __future__ import annotations

from qdash_qubex_emulator.tasks.base import QubexEmulatorTask
from qdash_qubex_emulator.tasks.bring_up import QubexEmulatorBringUp
from qdash_qubex_emulator.tasks.registry import ALL_TASKS

__all__ = [
    "ALL_TASKS",
    "QubexEmulatorBringUp",
    "QubexEmulatorTask",
]
