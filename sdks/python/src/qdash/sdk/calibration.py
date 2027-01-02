"""Calibration definitions for the SDK: the shared :mod:`qdash.calibration` classes.

The same targets, steps, :class:`TaskCall` and :mod:`sweep` describe a calibration here and in
a saved workflow (``qdash.workflow.CalibrationSession``), and serialize to the calibration spec
the server validates and the worker runs. Building them sends no request and needs no worker
packages:

.. code-block:: python

    from qdash.sdk import CalibrationSession, QDash
    from qdash.sdk.calibration import OneQubit, QubitTargets, TaskCall

    client = QDash.from_env()
    session = CalibrationSession.create(client, chip_id="64Qv3", name="T1 check")
    result = session.run(
        targets=QubitTargets(["0", "1"]),
        steps=[OneQubit(step_id="t1", tasks=[TaskCall(name="CheckT1")])],
    )

:class:`CalibrationSpec` (from :mod:`qdash.sdk.calibration_spec`) holds a whole spec for the legacy
``Chip.calibrate(spec)``; it accepts these definitions too.
"""

from typing import TYPE_CHECKING, Any

from qdash.calibration import (
    Barrier,
    BringUp,
    CalibrationResult,
    CalibrationRunError,
    CalibrationStepDefinition,
    CalibrationTargets,
    CalibrationValidation,
    ConfigureAll,
    CouplingTargets,
    ExecutionStep,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    MuxTargets,
    OneQubit,
    OneQubitExecutionMode,
    OneQubitStepExecutionMode,
    OnFailure,
    QubitTargets,
    TaskCall,
    TwoQubit,
    TwoQubitExecutionMode,
    sweep,
)
from qdash.calibration.steps import removed_step_getattr
from qdash.sdk.calibration_spec import CalibrationSpec

__all__ = [
    "Barrier",
    "BringUp",
    "CalibrationResult",
    "CalibrationRunError",
    "CalibrationSpec",
    "CalibrationStepDefinition",
    "CalibrationTargets",
    "CalibrationValidation",
    "ConfigureAll",
    "CouplingTargets",
    "ExecutionStep",
    "FilterByMetric",
    "FilterByStatus",
    "GenerateCRSchedule",
    "MuxTargets",
    "OnFailure",
    "OneQubit",
    "OneQubitExecutionMode",
    "OneQubitStepExecutionMode",
    "QubitTargets",
    "TaskCall",
    "TwoQubit",
    "TwoQubitExecutionMode",
    "sweep",
]


if not TYPE_CHECKING:
    # Spec v2 step classes raise ImportError with migration guidance; see removed_step_getattr.

    def __getattr__(name: str) -> Any:
        return removed_step_getattr(__name__, name)
