"""Every task the ``qubex_emulator`` backend implements itself.

The QDash task loader loads exactly the tasks of ``ALL_TASKS``. The backend borrows its other
tasks from ``qubex`` through its manifest's ``inherits_tasks_from``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash_qubex_emulator.tasks.bring_up import QubexEmulatorBringUp

if TYPE_CHECKING:
    from qdash_qubex_emulator.tasks.base import QubexEmulatorTask

ALL_TASKS: Final[tuple[type[QubexEmulatorTask], ...]] = (QubexEmulatorBringUp,)

__all__ = ["ALL_TASKS", "QubexEmulatorBringUp"]
