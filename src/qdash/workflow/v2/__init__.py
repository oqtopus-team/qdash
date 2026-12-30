"""Workflow Core V2: plan calibrations and schedule them safely.

The core stays at the QDash orchestration layer. A backend says how the chip is wired
(:class:`Device`) and what its hardware can do (:class:`HardwareProfile`); QDash decides
which task runs go together, in what order, whether running them is safe, and which
calibration values are valid. Nothing here imports Prefect, MongoDB, or a backend plugin.

This package is the pure scheduling core. It decides; it never measures. The production
driver is :class:`qdash.workflow.engine.v2_bridge.V2ExecutionSession`, which runs the
batches the engine admits on V1's task runner and persists their results:

```python
plan = plan_from_calls(["0", "1"], calls, registry, backend=backend)
engine = Engine(device_from_backend(backend, qid_to_mux), profile, store=ParamStore())
engine.submit(plan.ops, now)
batches = engine.dispatch(BatchPolicy(), now)
engine.complete_batch(batches[0].batch_id, outcomes, later)  # what each op published
```

Modules, in reading order:

* :mod:`~qdash.workflow.v2.model`: targets, resources, devices, hardware profiles, runs.
* :mod:`~qdash.workflow.v2.plan`: ``TaskSpec``, ``TaskCall``, and ``PlanBuilder``.
* :mod:`~qdash.workflow.v2.state`: the versioned parameter store and dependencies.
* :mod:`~qdash.workflow.v2.crosstalk`: which runs may share the chip.
* :mod:`~qdash.workflow.v2.engine`: the engine, the only authority on what starts.
* :mod:`~qdash.workflow.v2.policy`: policies that propose batches to the engine.
* :mod:`~qdash.workflow.v2.adapter`: plugin ``BaseTask``/``BaseBackend``/``TaskCall`` to V2.

Plumbing types (resource tracking, event logs, dependency tracking, feasibility reports)
stay importable from their modules.
"""

from qdash.workflow.v2.adapter import (
    StepPlanInput,
    device_from_backend,
    plan_from_calls,
    plan_from_steps,
    task_spec_from_base_task,
)
from qdash.workflow.v2.crosstalk import CrosstalkBudget, CrosstalkRule, DistanceRule, NoCrosstalk
from qdash.workflow.v2.engine import Engine, OpOutcome
from qdash.workflow.v2.model import Device, HardwareProfile, TargetId, TaskRun
from qdash.workflow.v2.plan import CalibrationPlan, PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.v2.policy import (
    BatchPolicy,
    Context,
    Policy,
    PriorityPolicy,
    SerialPolicy,
    StepPolicy,
    WavefrontPolicy,
)
from qdash.workflow.v2.state import ParamStore

__all__ = [
    "BatchPolicy",
    "CalibrationPlan",
    "Context",
    "CrosstalkBudget",
    "CrosstalkRule",
    "Device",
    "DistanceRule",
    "Engine",
    "HardwareProfile",
    "NoCrosstalk",
    "OpOutcome",
    "ParamStore",
    "PlanBuilder",
    "Policy",
    "PriorityPolicy",
    "SerialPolicy",
    "StepPlanInput",
    "StepPolicy",
    "TargetId",
    "TaskCall",
    "TaskRun",
    "TaskSpec",
    "WavefrontPolicy",
    "device_from_backend",
    "plan_from_calls",
    "plan_from_steps",
    "task_spec_from_base_task",
]
