"""Workflow core: the pure scheduling layer that decides what may run on the chip now.

The core stays at the QDash orchestration layer. A backend says how the chip is wired
(:class:`Device`) and what its hardware can do (:class:`HardwareProfile`); QDash decides
which task runs go together, in what order, whether running them is safe, and which
calibration values are valid. Nothing here imports Prefect, Dask, MongoDB, a backend
plugin, or the planning and execution layers built on top of it; the core boundary test
enforces that.

The core decides; it never measures. :mod:`qdash.workflow.planning` lowers plugin tasks
and calibration specs into a :class:`CalibrationPlan`, and
:class:`qdash.workflow.execution.session.ExecutionSession` runs the batches the scheduler
admits on the task runner and persists their results:

```python
plan = plan_from_calls(["0", "1"], calls, registry, backend=backend)  # planning
scheduler = Scheduler(device_from_backend(backend, qid_to_mux), profile, store=ParamStore())
scheduler.submit(plan.ops, now)
batches = scheduler.dispatch(BatchPolicy(), now)
scheduler.complete_batch(batches[0].batch_id, outcomes, later)  # what each op published
```

Modules, in reading order:

* :mod:`~qdash.workflow.core.operation`: targets, devices, hardware profiles, runs, batches.
* :mod:`~qdash.workflow.core.resources`: resource claims and the tracker that holds them.
* :mod:`~qdash.workflow.core.plan`: ``TaskSpec``, ``TaskCall``, and ``PlanBuilder``.
* :mod:`~qdash.workflow.core.parameters`: the versioned parameter store.
* :mod:`~qdash.workflow.core.dependencies`: read-write dependencies between runs.
* :mod:`~qdash.workflow.core.conditions`: the gates that let a target's later runs go on.
* :mod:`~qdash.workflow.core.crosstalk`: which runs may share the chip.
* :mod:`~qdash.workflow.core.scheduler`: the scheduler, the only authority on what starts.
* :mod:`~qdash.workflow.core.policy`: policies that propose batches to the scheduler.
"""

from qdash.workflow.core.conditions import (
    ConditionGate,
    GateDecision,
    PlannedFilter,
    evaluate_gate,
)
from qdash.workflow.core.crosstalk import CrosstalkRule, NoCrosstalk
from qdash.workflow.core.operation import Batch, Device, HardwareProfile, TargetId, TaskRun
from qdash.workflow.core.parameters import ParamStore, ParamStoreView, ParamValue
from qdash.workflow.core.plan import CalibrationPlan, PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.core.policy import (
    BatchPolicy,
    Context,
    MuxFirstPolicy,
    PluginPolicy,
    Policy,
    RoundPolicy,
    SerialPolicy,
)
from qdash.workflow.core.resources import AdmissionError, Claim, ResourceSpec
from qdash.workflow.core.scheduler import (
    Admission,
    Event,
    EventLog,
    OpOutcome,
    PolicyStallError,
    Scheduler,
)

__all__ = [
    "Admission",
    "AdmissionError",
    "Batch",
    "BatchPolicy",
    "CalibrationPlan",
    "Claim",
    "ConditionGate",
    "Context",
    "CrosstalkRule",
    "Device",
    "Event",
    "EventLog",
    "GateDecision",
    "HardwareProfile",
    "MuxFirstPolicy",
    "NoCrosstalk",
    "OpOutcome",
    "ParamStore",
    "ParamStoreView",
    "ParamValue",
    "PlanBuilder",
    "PlannedFilter",
    "PluginPolicy",
    "Policy",
    "PolicyStallError",
    "ResourceSpec",
    "RoundPolicy",
    "Scheduler",
    "SerialPolicy",
    "TargetId",
    "TaskCall",
    "TaskRun",
    "TaskSpec",
    "evaluate_gate",
]
