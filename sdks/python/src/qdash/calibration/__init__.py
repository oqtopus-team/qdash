"""Calibration definitions shared by the QDash SDK and QDash workflows.

The same classes describe a calibration in a script that talks to QDash through
``qdash.sdk.CalibrationSession`` and in a saved workflow that runs on the worker through
``qdash.workflow.CalibrationSession``: targets (:class:`QubitTargets`, :class:`MuxTargets`,
:class:`CouplingTargets`), the built-in steps, :class:`TaskCall` and :mod:`sweep`. Building
them sends no request, runs nothing and needs neither Prefect nor a database; they serialize
to the calibration spec (version 4) that the server validates and the worker runs.

.. code-block:: python

    from qdash.calibration import (
        ExecutionStep,
        FilterByStatus,
        OneQubit,
        QubitTargets,
        TaskCall,
        sweep,
    )

    targets = QubitTargets(["0", "1"])
    steps: list[ExecutionStep] = [
        OneQubit(
            step_id="t1",
            tasks=[TaskCall(name="CheckT1", run={"time_range": sweep.linspace(0, 100_000, 51)})],
        ),
        FilterByStatus(step="t1"),
    ]

Every step is an :class:`ExecutionStep`. Calibration steps that run together, with the filters
and barriers among them, are recorded in one Execution; a hardware step or a schedule has its
own.

:class:`CalibrationResult` and :class:`CalibrationValidation` are what both sessions' ``run``
and ``validate`` return; :class:`CalibrationRunError` is what the SDK raises for a run that
did not complete.
"""

from typing import TYPE_CHECKING, Any

from qdash.calibration import sweep
from qdash.calibration._spec import SPEC_VERSION, calibration_spec, step_spec, targets_spec
from qdash.calibration._task_call import OnFailure, TaskCall
from qdash.calibration.results import (
    CalibrationResult,
    CalibrationRunError,
    CalibrationValidation,
)
from qdash.calibration.steps import (
    STEP_TYPES,
    Barrier,
    BringUp,
    CalibrationStepDefinition,
    ConfigureAll,
    ExecutionStep,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubit,
    OneQubitExecutionMode,
    OneQubitStepExecutionMode,
    TwoQubit,
    TwoQubitExecutionMode,
    removed_step_getattr,
)
from qdash.calibration.targets import (
    CalibrationTargets,
    CouplingTargets,
    MuxTargets,
    QubitTargets,
    resolve_targets,
    targets_from_rounds,
)

__all__ = [
    "SPEC_VERSION",
    "STEP_TYPES",
    "Barrier",
    "BringUp",
    "CalibrationResult",
    "CalibrationRunError",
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
    "calibration_spec",
    "resolve_targets",
    "step_spec",
    "sweep",
    "targets_from_rounds",
    "targets_spec",
]


if not TYPE_CHECKING:
    # Spec v2 step classes raise ImportError with migration guidance; see removed_step_getattr.

    def __getattr__(name: str) -> Any:
        return removed_step_getattr(__name__, name)
