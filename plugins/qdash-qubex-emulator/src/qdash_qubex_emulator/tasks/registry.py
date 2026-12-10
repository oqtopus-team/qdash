"""Every task the ``qubex_emulator`` backend implements itself.

Importing this module imports each task module, and defining a task class registers it
under ``BaseTask.registry["qubex_emulator"]``. The backend borrows its other tasks from
``qubex`` (see :func:`qdash_qubex_emulator.tasks.on_tasks_loaded`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qubex_emulator.tasks.bring_up import QubexEmulatorBringUp

if TYPE_CHECKING:
    from qdash_qubex_emulator.tasks.base import QubexEmulatorTask

ALL_TASKS: Final[tuple[type[QubexEmulatorTask], ...]] = (QubexEmulatorBringUp,)

__all__ = ["ALL_TASKS", "QubexEmulatorBringUp"]
