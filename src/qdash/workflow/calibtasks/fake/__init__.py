"""Calibration tasks of the fake backend.

The fake backend runs the production qubex task implementations against ``FakeExperiment``,
a QUBEX-compatible simulator, so a fake execution exercises the same task code, parameter
declarations and result shapes as a hardware run. The only task the package implements itself
is ``FakeBringUp``, which seeds a fresh project with the simulator's device parameters in place
of the hardware bring-up tasks the simulator does not emulate.

Which qubex tasks the fake backend offers is decided in one place, the ``fake`` section of
``config/app/backend.yaml``: every task listed there that the fake package does not implement
is routed to the qubex class of the same name. ``tests/qdash/workflow/calibtasks/
test_fake_backend_sync.py`` fails when that list names a task qubex no longer has, or when the
default fake calibration chain can no longer resolve its inputs.
"""

import logging

from qdash.workflow.calibtasks.active_protocols import generate_task_instances
from qdash.workflow.calibtasks.fake.base import FakeTask
from qdash.workflow.calibtasks.fake.fake_bring_up import FakeBringUp

__all__ = [
    "FakeBringUp",
    "FakeTask",
    "generate_task_instances",
    "route_qubex_tasks_to_fake_backend",
]

logger = logging.getLogger(__name__)


def route_qubex_tasks_to_fake_backend() -> None:
    """Route every configured fake task without a fake implementation to its qubex class.

    ``ensure_backend_tasks_loaded("fake")`` calls this after it loads custom tasks, so a
    custom qubex task that replaces a built-in one, or that ``backend.yaml`` lists for the
    fake backend, is routed too. Running it again re-routes borrowed entries to the current qubex classes
    and keeps the classes that declare ``backend = "fake"``.
    """
    import qdash.workflow.calibtasks.qubex  # noqa: F401
    from qdash.common.config.backend import get_tasks
    from qdash.workflow.calibtasks.base import BaseTask

    qubex_registry = BaseTask.registry.get("qubex", {})
    fake_registry = BaseTask.registry.setdefault("fake", {})
    for task_name in get_tasks("fake"):
        current = fake_registry.get(task_name)
        if current is not None and current.backend == "fake":
            continue
        qubex_task = qubex_registry.get(task_name)
        if qubex_task is None:
            logger.error(
                "backend.yaml lists '%s' for the fake backend, but qubex defines no such task",
                task_name,
            )
            continue
        fake_registry[task_name] = qubex_task
