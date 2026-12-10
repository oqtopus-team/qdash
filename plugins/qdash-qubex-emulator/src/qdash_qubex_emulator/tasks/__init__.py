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
``config/app/plugins.yaml``: after the QDash task loader has loaded every task source of the
backend, it calls :func:`on_tasks_loaded`, which routes each task listed there that this package
does not implement to the ``qubex`` class of the same name. ``tests/tasks/test_backend_sync.py``
fails when that list names a task Qubex no longer has, or when the default emulator calibration
chain can no longer resolve its inputs.
"""

from __future__ import annotations

import logging

from qdash_qubex_emulator.tasks.base import QubexEmulatorTask
from qdash_qubex_emulator.tasks.bring_up import QubexEmulatorBringUp
from qdash_qubex_emulator.tasks.registry import ALL_TASKS

__all__ = [
    "ALL_TASKS",
    "QubexEmulatorBringUp",
    "QubexEmulatorTask",
    "on_tasks_loaded",
    "route_qubex_tasks_to_emulator_backend",
]

logger = logging.getLogger(__name__)


def route_qubex_tasks_to_emulator_backend(backend: str = QubexEmulatorTask.backend) -> None:
    """Route every configured task of ``backend`` without its own class to its Qubex class.

    Run it after the ``qubex`` tasks are loaded, as :func:`on_tasks_loaded` does, so a custom
    Qubex task that replaces a built-in one, or that ``plugins.yaml`` lists for ``backend``, is
    routed too. Running it again re-routes borrowed entries to the current Qubex classes and
    keeps the classes that declare ``backend`` themselves.
    """
    from qdash.common.config.plugins import get_tasks
    from qdash.plugin_sdk import BaseTask

    qubex_registry = BaseTask.registry.get("qubex", {})
    emulator_registry = BaseTask.registry.setdefault(backend, {})
    for task_name in get_tasks(backend):
        current = emulator_registry.get(task_name)
        if current is not None and current.backend == backend:
            continue
        qubex_task = qubex_registry.get(task_name)
        if qubex_task is None:
            logger.error(
                "plugins.yaml lists '%s' for the %s backend, but qubex defines no such task",
                task_name,
                backend,
            )
            continue
        emulator_registry[task_name] = qubex_task


def on_tasks_loaded(backend: str) -> None:
    """Borrow the ``qubex`` tasks once every task source of ``backend`` has loaded.

    The QDash task loader calls this hook of an own task module after it has
    loaded the backend's own, plugin, and custom tasks. The ``qubex`` backend is loaded
    completely first, a no-op when it is already loaded, so its local overrides keep winning
    and the registry is the same whichever backend loads first.
    """
    from qdash.workflow.calibtasks import ensure_backend_tasks_loaded

    ensure_backend_tasks_loaded("qubex")
    route_qubex_tasks_to_emulator_backend(backend)
