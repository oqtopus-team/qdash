"""Runtime step classes: the worker's implementation of built-in calibration steps.

Write calibrations with the step definitions of :mod:`qdash.calibration`
(``OneQubit``, ``TwoQubit``, ``BringUp``, ``ConfigureAll``, ``FilterByStatus``,
``FilterByMetric``, ``GenerateCRSchedule``) and :class:`~qdash.calibration.TaskCall`
entries, or submit a :class:`~qdash.datamodel.calibration_spec.CalibrationSpec`.
``qdash.workflow.service.spec_conversion`` maps each spec step onto its runtime class
here so scripts, saved flows, and API runs execute identically.

Custom ``Step`` subclasses are rejected by ``CalibrationSession.run`` because they have
no declarative spec to lower. Extend calibration behavior through the plugin SDK
(:mod:`qdash.plugin_sdk`): add custom tasks as ``BaseTask`` subclasses and custom target
selection or ordering as ``TargetPlanner`` plugins.
"""

# Base classes
from qdash.workflow.service.steps.base import (
    CalibrationStep,
    Step,
    TransformStep,
)

# Box setup steps
from qdash.workflow.service.steps.box_setup import (
    ConfigureAll,
)

# MUX-level bring-up steps
from qdash.workflow.service.steps.bringup import (
    BringUp,
)

# Filter steps
from qdash.workflow.service.steps.filters import (
    FilterByMetric,
    FilterByStatus,
)

# 1-Qubit steps
from qdash.workflow.service.steps.one_qubit import OneQubit

# Context and the internal step sequence validator
from qdash.workflow.service.steps.sequence import (
    StepContext,
    StepSequence,
)

# 2-Qubit and system steps
from qdash.workflow.service.steps.two_qubit import (
    GenerateCRSchedule,
    TwoQubit,
)

__all__ = [
    # MUX-level bring-up steps
    "BringUp",
    "CalibrationStep",
    # Box setup steps
    "ConfigureAll",
    # Filter steps
    "FilterByMetric",
    "FilterByStatus",
    # 2-Qubit steps
    "GenerateCRSchedule",
    # 1-Qubit steps
    "OneQubit",
    # Base classes
    "Step",
    # Context and the step sequence
    "StepContext",
    "StepSequence",
    "TransformStep",
    "TwoQubit",
]
