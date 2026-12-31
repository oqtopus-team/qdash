"""Workflow Core V2: plan calibrations and schedule them safely.

The core stays at the QDash orchestration layer. A backend says how the chip is wired
(:class:`Device`) and what its hardware can do (:class:`HardwareProfile`); QDash decides
which task runs go together, in what order, whether running them is safe, and which
calibration values are valid. Nothing here imports Prefect, MongoDB, or a backend plugin.

This package is the pure scheduling core. It decides; it never measures. The production
driver is :class:`qdash.workflow.engine.bridge.ExecutionSession`, which runs the
batches the engine admits on V1's task runner and persists their results:

```python
plan = plan_from_calls(["0", "1"], calls, registry, backend=backend)
engine = Engine(device_from_backend(backend, qid_to_mux), profile, store=ParamStore())
engine.submit(plan.ops, now)
batches = engine.dispatch(BatchPolicy(), now)
engine.complete_batch(batches[0].batch_id, outcomes, later)  # what each op published
```

Modules, in reading order:

* :mod:`~qdash.workflow.core.model`: targets, resources, devices, hardware profiles, runs.
* :mod:`~qdash.workflow.core.plan`: ``TaskSpec``, ``TaskCall``, and ``PlanBuilder``.
* :mod:`~qdash.workflow.core.state`: the versioned parameter store and dependencies.
* :mod:`~qdash.workflow.core.crosstalk`: which runs may share the chip.
* :mod:`~qdash.workflow.core.engine`: the engine, the only authority on what starts.
* :mod:`~qdash.workflow.core.policy`: policies that propose batches to the engine.
* :mod:`~qdash.workflow.core.adapter`: plugin ``BaseTask``/``BaseBackend``/``TaskCall`` to V2.

Plumbing types (resource tracking, event logs, dependency tracking)
stay importable from their modules.
"""

from qdash.workflow.core.adapter import (
    StepPlanInput,
    device_from_backend,
    plan_from_calls,
    plan_from_steps,
    task_spec_from_base_task,
)
from qdash.workflow.core.crosstalk import CrosstalkRule, NoCrosstalk
from qdash.workflow.core.engine import Engine, OpOutcome
from qdash.workflow.core.model import Device, HardwareProfile, TargetId, TaskRun
from qdash.workflow.core.plan import CalibrationPlan, PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.core.policy import BatchPolicy, Context, Policy, SerialPolicy
from qdash.workflow.core.state import ParamStore

__all__ = [
    "BatchPolicy",
    "CalibrationPlan",
    "Context",
    "CrosstalkRule",
    "Device",
    "Engine",
    "HardwareProfile",
    "NoCrosstalk",
    "OpOutcome",
    "ParamStore",
    "PlanBuilder",
    "Policy",
    "SerialPolicy",
    "StepPlanInput",
    "TargetId",
    "TaskCall",
    "TaskRun",
    "TaskSpec",
    "device_from_backend",
    "plan_from_calls",
    "plan_from_steps",
    "task_spec_from_base_task",
]
