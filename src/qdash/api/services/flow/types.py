"""Contracts of what the API hands a dispatched flow run: its context, note, and parameters.

Saved user flows take arbitrary parameters, kept as ``dict[str, Any]``. The system flows
(single task, calibration pipeline, agent candidate apply) declare fixed parameters, typed
here so a dispatch cannot send a key the flow does not accept.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

if TYPE_CHECKING:
    from qdash.datamodel.calibration_plan import ReviewContentDict


class FlowRunContext(TypedDict, total=False):
    """The Prefect flow-run context the worker reads its run identity and targets from."""

    # ``TARGET_CONTEXT_KEY``: a ``FlowTargetOverride`` dumped without its unselected modes.
    qdash_target_override: dict[str, Any]
    # ``RUN_CONTEXT_KEY``: a ``RunIdentity`` dump, or ``{UNGROUPED_MARKER: True}``.
    qdash_calibration_run: dict[str, Any]


class CalibrationRunNote(TypedDict, total=False):
    """The note keys naming the run, and its session, of a pre-created execution."""

    # ``NOTE_RUN_KEY``
    calibration_run_id: str
    # ``NOTE_SESSION_KEY``
    calibration_session_id: str


class ApprovedPlanContract(TypedDict):
    """A stored plan's approval, as ``ApprovedPipelinePlan`` JSON, checked by the worker."""

    plan_id: str
    review_digest: str
    review: ReviewContentDict


class SingleTaskFlowParameters(TypedDict):
    """Parameters of the system single-task deployment."""

    username: str
    chip_id: str
    qid: str
    task_name: str
    source_execution_id: str | None
    project_id: str
    flow_name: str
    tags: list[str]
    source_task_id: str | None
    parameter_overrides: dict[str, dict[str, Any]] | None
    update_calibration_parameters: bool
    update_params: bool
    reconfigure: bool
    backend_name: str | None
    default_run_parameters: dict[str, Any] | None
    task_run_parameters: dict[str, dict[str, Any]] | None


class CalibrationPipelineFlowParameters(TypedDict):
    """Parameters of the system calibration-pipeline deployment."""

    username: str
    chip_id: str
    # A validated ``CalibrationPipelineSpec`` as JSON.
    spec: dict[str, Any]
    project_id: str
    flow_name: str | None
    tags: list[str]
    backend_name: str | None
    approved_plan: NotRequired[ApprovedPlanContract]


class AgentCandidateApplyFlowParameters(TypedDict):
    """Parameters of the system agent-candidate-apply deployment."""

    project_id: str
    session_id: str
    commit_id: str
    push_to_github: bool
    dispatch_token: NotRequired[str]
