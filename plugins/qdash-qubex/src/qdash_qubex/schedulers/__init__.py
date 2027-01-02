"""Qubex target planners for scheduled calibration steps.

They choose which targets a step runs and how QDash should prefer to run them, from the
plugin SDK's view of the chip alone; QDash still keeps targets that share hardware apart.
``qdash_qubex.plugin`` registers them by name without importing this package.
"""

from qdash_qubex.schedulers.cr import QubexCRTargetPlanner
from qdash_qubex.schedulers.one_qubit import (
    QubexCheckerboardTargetPlanner,
    QubexLocalSlotTargetPlanner,
)

__all__ = [
    "QubexCRTargetPlanner",
    "QubexCheckerboardTargetPlanner",
    "QubexLocalSlotTargetPlanner",
]
