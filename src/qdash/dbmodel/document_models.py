from typing import Any

from qdash.dbmodel.calibration.agent_session import (
    AgentActionDocument,
    AgentBackendApplyLockDocument,
    AgentCandidateCommitDocument,
    AgentCandidateSetCommitDocument,
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)
from qdash.dbmodel.calibration.backend_apply_lease import BackendApplyLeaseDocument
from qdash.dbmodel.calibration.calibration_plan import CalibrationPlanDocument
from qdash.dbmodel.calibration.calibration_session import (
    CalibrationDecisionDocument,
    CalibrationSessionDocument,
)
from qdash.dbmodel.calibration.run import RunDocument
from qdash.dbmodel.calibration.run_launch import RunLaunchDocument
from qdash.dbmodel.execution.calibration_note import CalibrationNoteDocument
from qdash.dbmodel.execution.evaluation import EvaluationDocument
from qdash.dbmodel.execution.evaluation_asset import EvaluationAssetDocument
from qdash.dbmodel.execution.evaluation_run import EvaluationRunDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.dbmodel.execution.execution_triage import ExecutionTriageDocument
from qdash.dbmodel.execution.flow import FlowDocument
from qdash.dbmodel.execution.project_execution_counter import ProjectExecutionCounterDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.backend import BackendDocument
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.chip_history import ChipHistoryDocument
from qdash.dbmodel.hardware.cooldown import CooldownDocument
from qdash.dbmodel.hardware.cooldown_wiring_event import CooldownWiringEventDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.hardware.cryostat import CryostatDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument
from qdash.dbmodel.hardware.task import TaskDocument
from qdash.dbmodel.identity.deployment import DeploymentDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_import import (
    ProjectImportDocument,
    ProjectImportLineageDocument,
    ProjectImportLockDocument,
)
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.identity.user_avatar import UserAvatarDocument
from qdash.dbmodel.provenance.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
)
from qdash.dbmodel.workspace.agent_chat_session import AgentChatSessionDocument
from qdash.dbmodel.workspace.agent_chat_share import AgentChatShareDocument
from qdash.dbmodel.workspace.agent_chat_turn import AgentChatTurnDocument
from qdash.dbmodel.workspace.agent_feedback_quota import AgentFeedbackQuotaDocument
from qdash.dbmodel.workspace.dashboard import DashboardDocument
from qdash.dbmodel.workspace.forum import (
    ForumCategoryDocument,
    ForumCounterDocument,
    ForumLabelDocument,
    ForumPostDocument,
)
from qdash.dbmodel.workspace.mcp_usage import McpToolUsageBucketDocument
from qdash.dbmodel.workspace.metric_script import MetricScriptDocument
from qdash.dbmodel.workspace.notification import NotificationDocument
from qdash.dbmodel.workspace.tag import TagDocument


def document_models() -> list[Any]:
    """Initialize the repository and create initial data if needed."""
    return [
        AgentSessionDocument,
        AgentActionDocument,
        AgentCandidateCommitDocument,
        AgentBackendApplyLockDocument,
        BackendApplyLeaseDocument,
        AgentCandidateSetCommitDocument,
        AgentDecisionDocument,
        AgentInterventionDocument,
        CalibrationSessionDocument,
        RunDocument,
        CalibrationDecisionDocument,
        RunLaunchDocument,
        CalibrationPlanDocument,
        ExecutionHistoryDocument,
        TaskResultHistoryDocument,
        QubitDocument,
        ChipDocument,
        TaskDocument,
        CouplingDocument,
        ProjectDocument,
        ProjectMembershipDocument,
        ProjectImportDocument,
        ProjectImportLineageDocument,
        ProjectImportLockDocument,
        DeploymentDocument,
        UserDocument,
        UserAvatarDocument,
        ProjectExecutionCounterDocument,
        ExecutionLockDocument,
        TagDocument,
        CalibrationNoteDocument,
        QubitHistoryDocument,
        ChipHistoryDocument,
        CouplingHistoryDocument,
        BackendDocument,
        FlowDocument,
        AgentFeedbackQuotaDocument,
        McpToolUsageBucketDocument,
        ForumCategoryDocument,
        ForumPostDocument,
        ForumCounterDocument,
        ForumLabelDocument,
        EvaluationRunDocument,
        ExecutionTriageDocument,
        EvaluationDocument,
        EvaluationAssetDocument,
        NotificationDocument,
        CryostatDocument,
        DashboardDocument,
        MetricScriptDocument,
        CooldownDocument,
        CooldownWiringEventDocument,
        AgentChatSessionDocument,
        AgentChatTurnDocument,
        AgentChatShareDocument,
        # Provenance tracking
        ParameterVersionDocument,
        ProvenanceRelationDocument,
        ActivityDocument,
    ]
