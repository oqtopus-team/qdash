"""Workflow service module: the worker-side calibration API.

Main API:
    CalibrationSession: The launch's calibration session; ``run(targets, steps)``
    calibration_flow: Prefect ``@flow`` with QDash's terminal hooks and a session name
    CalibContext: The checked user, chip and project of a run
    resolve_calib_context: Resolve a CalibContext
    CalibService: Legacy entry point, kept for saved flows
    generate_execution_id: Generate unique execution IDs

Targets and steps:
    Write them with :mod:`qdash.calibration`. The runtime classes re-exported here
    (``MuxTargets``, ``OneQubit``, ``Step``, ...) are the worker's implementation;
    they remain for custom steps and saved flows that build them directly.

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
from qdash.repository.execution_id import generate_execution_id
from qdash.workflow.service.calib_service import CalibService
from qdash.workflow.service.calibration_flow import calibration_flow
from qdash.workflow.service.calibration_session import CalibrationSession
from qdash.workflow.service.context import (
    CalibContext,
    CalibContextError,
    resolve_calib_context,
)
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
    "CalibService",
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
