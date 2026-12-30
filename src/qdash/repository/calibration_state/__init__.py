"""The authoritative calibration state of qubits and couplings, behind one store.

Workflow results, manual edits, seed imports, and agent commits all change the current
calibration parameters (``qubit.data`` / ``coupling.data``) through a
``CalibrationStateStore``. The store validates names and values, writes only the touched
``data.<name>`` fields atomically, returns the values each write replaced, optionally
compares and sets, records the daily history snapshot, and reverts its own fields when that
snapshot fails. The store is internal to QDash core; plugins never see it.
"""

from qdash.repository.calibration_state.inmemory import (
    InMemoryCalibrationRecord,
    InMemoryCalibrationStateStore,
    InMemoryHistoryEntry,
)
from qdash.repository.calibration_state.mongo import MongoCalibrationStateStore
from qdash.repository.calibration_state.types import (
    BulkRevisionReader,
    CalibrationStateStore,
    CalibrationTarget,
    CalibrationTargetType,
    CalibrationWriteOptions,
    CalibrationWriteResult,
    CalibrationWriteSource,
    RevisionedCalibrationStateStore,
    StoredParameter,
    parameter_matches,
)
from qdash.repository.calibration_state.validation import check_parameters

__all__ = [
    "BulkRevisionReader",
    "CalibrationStateStore",
    "CalibrationTarget",
    "CalibrationTargetType",
    "CalibrationWriteOptions",
    "CalibrationWriteResult",
    "CalibrationWriteSource",
    "InMemoryCalibrationRecord",
    "InMemoryCalibrationStateStore",
    "InMemoryHistoryEntry",
    "MongoCalibrationStateStore",
    "RevisionedCalibrationStateStore",
    "StoredParameter",
    "check_parameters",
    "parameter_matches",
]
