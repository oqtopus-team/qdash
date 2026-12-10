"""Backend-neutral contract for writing calibration results to backend params files.

The contract lives in ``qdash.plugin_sdk.params_updater`` so plugins can implement it
without the QDash server; this module re-exports it for QDash code.
"""

from qdash.plugin_sdk.params_updater import (
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
    ParamsUpdater,
)

__all__ = [
    "ParamsApplyRecord",
    "ParamsFieldUndo",
    "ParamsFileUndo",
    "ParamsRollbackResult",
    "ParamsUpdater",
]
