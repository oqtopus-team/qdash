"""Workflow Core V2: plan calibrations, schedule them safely, and run or simulate them.

The core stays at the QDash orchestration layer. A backend says how the chip is wired
(:class:`Device`) and what its hardware can do (:class:`HardwareProfile`); QDash decides
which task runs go together, in what order, whether running them is safe, and which
calibration values are valid. Nothing here imports Prefect, MongoDB, or a backend plugin.

```python
plan = plan_from_calls(["0", "1"], calls, registry, backend=backend)
summary = Runner(device_from_backend(backend, qid_to_mux), backend, registry).run(plan)
```

Modules, in reading order:

* :mod:`~qdash.workflow.v2.model`: targets, resources, devices, hardware profiles, runs.
* :mod:`~qdash.workflow.v2.plan`: ``TaskSpec``, ``TaskCall``, and ``PlanBuilder``.
* :mod:`~qdash.workflow.v2.state`: the versioned parameter store and dependencies.
* :mod:`~qdash.workflow.v2.crosstalk`: which runs may share the chip.
* :mod:`~qdash.workflow.v2.engine`: the engine, the only authority on what starts.
* :mod:`~qdash.workflow.v2.policy`: policies that propose batches to the engine.
* :mod:`~qdash.workflow.v2.adapter`: plugin ``BaseTask``/``BaseBackend``/``TaskCall`` to V2.
* :mod:`~qdash.workflow.v2.runner`: run a plan on a real backend.
* :mod:`~qdash.workflow.v2.sim`: the same engine on a virtual clock, with synthetic chips
  (imported on its own, as ``qdash.workflow.v2.sim``).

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
from qdash.workflow.v2.engine import Engine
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
from qdash.workflow.v2.runner import (
    CommitSink,
    Runner,
    RunObserver,
    RunSummary,
    TaskResultProvider,
)
from qdash.workflow.v2.state import ParamStore, task_id_of

__all__ = [
    "BatchPolicy",
    "CalibrationPlan",
    "CommitSink",
    "Context",
    "CrosstalkBudget",
    "CrosstalkRule",
    "Device",
    "DistanceRule",
    "Engine",
    "HardwareProfile",
    "NoCrosstalk",
    "ParamStore",
    "PlanBuilder",
    "Policy",
    "PriorityPolicy",
    "RunObserver",
    "RunSummary",
    "Runner",
    "SerialPolicy",
    "StepPlanInput",
    "StepPolicy",
    "TargetId",
    "TaskCall",
    "TaskResultProvider",
    "TaskRun",
    "TaskSpec",
    "WavefrontPolicy",
    "device_from_backend",
    "plan_from_calls",
    "plan_from_steps",
    "task_id_of",
    "task_spec_from_base_task",
]
