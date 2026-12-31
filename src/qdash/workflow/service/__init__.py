"""Workflow service module: the worker-side calibration API.

Main API:
    CalibrationSession: The launch's calibration session; ``run(targets, steps)``
    calibration_flow: Prefect ``@flow`` with QDash's terminal hooks and a session name
    CalibContext: The checked user, chip and project of a run
    resolve_calib_context: Resolve a CalibContext
    generate_execution_id: Generate unique execution IDs

Targets and steps:
    Write them with :mod:`qdash.calibration`. The runtime classes re-exported here
    (``MuxTargets``, ``OneQubit``, ``Step``, ...) are the worker's implementation;
    they remain for custom steps and saved flows that build them directly.

Package map (everything but the names above is worker plumbing, not a public API):
    - ``flows/``: the Prefect system flows (a calibration spec, a single task, an agent's
      candidate apply)
    - ``definitions``, ``spec_builder``: definitions and specs to runtime targets and steps
    - ``runs``: the entry points every calibration goes through; ``spec_runner`` runs a
      run's spec on the scheduler and its barriers, with ``worker_factory`` building the
      worker processes' resources
    - ``runtime``: ``CalibrationRuntime``, which owns one run's Executions, with
      ``execution_lifecycle``, ``reservation``, ``topology`` and ``publication``
    - ``plan_approval``, ``flow_targets``, ``run_identity``, ``run_resources``,
      ``round_checks``: the checks and choices made before the first measurement
    - ``lifecycle``, ``github``: Prefect terminal hooks, configuration pull and push

    Calls go one way: ``service -> execution -> planning -> core``. The execution layer
    (:mod:`qdash.workflow.execution`) never imports the service; the service supplies what
    it needs (``worker_factory``, and the runtime a barrier's worker borrows).

Example:
    from qdash.calibration import FilterByMetric, MuxTargets, OneQubit, TaskCall
    from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

    @calibration_flow(session_name="Full calibration")
    def full_calibration(username, chip_id, flow_name=None, project_id=None):
        context = resolve_calib_context(username, chip_id, project_id=project_id)
        return CalibrationSession.from_context(context).run(
            targets=MuxTargets([0, 1, 2, 3]),
            steps=[
                OneQubit(
                    step_id="one_qubit_check",
                    tasks=[
                        TaskCall(name="CheckRabi"),
                        TaskCall(name="CreateHPIPulse"),
                        TaskCall(name="CreatePIPulse"),
                    ],
                ),
                OneQubit(
                    step_id="one_qubit_fine_tune",
                    tasks=[
                        TaskCall(name="CreateDRAGHPIPulse"),
                        TaskCall(name="CreateDRAGPIPulse"),
                        TaskCall(name="RandomizedBenchmarking"),
                        TaskCall(name="X90InterleavedRandomizedBenchmarking"),
                    ],
                ),
                FilterByMetric(
                    call_id="X90InterleavedRandomizedBenchmarking",
                    metric="x90_gate_fidelity",
                    threshold=0.9,
                ),
            ],
        )
"""

from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.calibration_flow import calibration_flow
from qdash.workflow.service.calibration_session import CalibrationSession
from qdash.workflow.service.context import (
    CalibContext,
    CalibContextError,
    resolve_calib_context,
)
from qdash.workflow.service.execution_id import generate_execution_id
from qdash.workflow.service.github import (
    ConfigFileType,
    GitHubIntegration,
    GitHubPushConfig,
)
from qdash.workflow.service.steps import (
    CalibrationStep,
    ConfigureAll,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubit,
    Step,
    StepContext,
    TransformStep,
    TwoQubit,
)
from qdash.workflow.service.targets import (
    AllMuxTargets,
    AllQubitTargets,
    CouplingTargets,
    MuxTargets,
    QubitTargets,
    Target,
)

__all__ = [
    "AllMuxTargets",
    "AllQubitTargets",
    # === High-level API ===
    "CalibContext",
    "CalibContextError",
    "CalibrationSession",
    "CalibrationStep",
    "ConfigFileType",
    "ConfigureAll",
    "CouplingTargets",
    "FilterByMetric",
    "FilterByStatus",
    "GenerateCRSchedule",
    # === GitHub Integration ===
    "GitHubIntegration",
    "GitHubPushConfig",
    "MuxTargets",
    "OneQubit",
    "QubitTargets",
    # === Steps ===
    "Step",
    "StepContext",
    # === Targets ===
    "Target",
    "TaskCall",
    "TransformStep",
    "TwoQubit",
    "calibration_flow",
    "generate_execution_id",
    "resolve_calib_context",
]
