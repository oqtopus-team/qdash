"""Runtime step classes: the worker's implementation of the barrier steps.

Write calibrations with the step definitions of :mod:`qdash.calibration`
(``OneQubit``, ``TwoQubit``, ``BringUp``, ``ConfigureAll``, ``FilterByStatus``,
``FilterByMetric``, ``GenerateCRSchedule``) and :class:`~qdash.calibration.TaskCall`
entries, or submit a :class:`~qdash.datamodel.calibration_spec.CalibrationSpec`.
The scheduler runs those spec steps itself. Only a step it cannot run op by op, a barrier
(a filter, a CR schedule, ``ConfigureAll``, a MUX-level ``BringUp`` or a ``OneQubit`` in a
hardware mode), gets a runtime step from here, which
``qdash.workflow.service.spec_conversion.build_barrier_step`` builds when the run reaches
it. ``TwoQubit`` is never a barrier and has none.

Custom ``Step`` subclasses are rejected by ``CalibrationSession.run`` because they have
no declarative spec to lower. Extend calibration behavior through the plugin SDK
(:mod:`qdash.plugin_sdk`): add custom tasks as ``BaseTask`` subclasses and custom target
selection or ordering as ``TargetPlanner`` plugins.
"""

# Base classes
from qdash.workflow.service.barriers.base import (
    CalibrationStep,
    Step,
    TransformStep,
)

# Box setup steps
from qdash.workflow.service.barriers.box_setup import (
    ConfigureAll,
)

# MUX-level bring-up steps
from qdash.workflow.service.barriers.bringup import (
    BringUp,
)

# Context the steps of a run share
from qdash.workflow.service.barriers.context import StepContext

# CR schedule step
from qdash.workflow.service.barriers.cr_schedule import GenerateCRSchedule

# Filter steps
from qdash.workflow.service.barriers.filters import (
    FilterByMetric,
    FilterByStatus,
)

# 1-Qubit steps
from qdash.workflow.service.barriers.one_qubit import OneQubit

__all__ = [
    # MUX-level bring-up steps
    "BringUp",
    "CalibrationStep",
    # Box setup steps
    "ConfigureAll",
    # Filter steps
    "FilterByMetric",
    "FilterByStatus",
    # CR schedule step
    "GenerateCRSchedule",
    # 1-Qubit steps
    "OneQubit",
    # Base classes
    "Step",
    # Context the steps of a run share
    "StepContext",
    "TransformStep",
]
