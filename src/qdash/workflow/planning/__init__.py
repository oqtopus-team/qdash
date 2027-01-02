"""Workflow planning: lower calibration specs and plugin tasks into core plans.

Planning sits between the plugin contracts and the pure scheduling core
(:mod:`qdash.workflow.core`). It reads what tasks and backends declare, asks a step's
``TargetPlanner`` which targets to run, and builds the :class:`CalibrationPlan` the
scheduler admits. It never runs a task: :mod:`qdash.workflow.execution` does, and planning
never imports it.

* :mod:`~qdash.workflow.planning.lowering`: plugin ``BaseTask``/``BaseBackend``/``TaskCall``
  to core task specs, devices, and plans.
* :mod:`~qdash.workflow.planning.graph`: a calibration spec to calibration and barrier
  segments, with its filters as per-qubit conditions.
* :mod:`~qdash.workflow.planning.registry`: resolves a step's ``TargetPlanner``.
* :mod:`~qdash.workflow.planning.wiring`: loads a chip's wiring for planners and schedulers.
* :mod:`~qdash.workflow.planning.task_parameters`: validates and resolves task parameters.
"""

from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    ExecutionSegment,
    PlanningContext,
    StepExecution,
    lower_calibration_spec,
    lower_logical_graph,
    plan_spec_targets,
    preview_spec_target_plans,
    resolve_step_planner,
    run_target_planner,
    target_plan_summary,
    validate_target_plan,
)
from qdash.workflow.planning.lowering import (
    BarrierPlanInput,
    FilterPlanInput,
    StepPlanInput,
    device_from_backend,
    output_refs,
    plan_from_calls,
    plan_from_steps,
    task_spec_from_base_task,
)
from qdash.workflow.planning.registry import (
    TargetPlannerRegistrationError,
    get_target_planner,
    list_target_planners,
    register_target_planner,
    resolve_target_planner,
)
from qdash.workflow.planning.wiring import load_backend_wiring_ir, load_wiring

__all__ = [
    "BarrierPlanInput",
    "BarrierSegment",
    "CalibrationSegment",
    "ExecutionSegment",
    "FilterPlanInput",
    "PlanningContext",
    "StepExecution",
    "StepPlanInput",
    "TargetPlannerRegistrationError",
    "device_from_backend",
    "get_target_planner",
    "list_target_planners",
    "load_backend_wiring_ir",
    "load_wiring",
    "lower_calibration_spec",
    "lower_logical_graph",
    "output_refs",
    "plan_from_calls",
    "plan_from_steps",
    "plan_spec_targets",
    "preview_spec_target_plans",
    "register_target_planner",
    "resolve_step_planner",
    "resolve_target_planner",
    "run_target_planner",
    "target_plan_summary",
    "task_spec_from_base_task",
    "validate_target_plan",
]
