from typing import Any

from qdash.dbmodel.agent_chat_session import AgentChatSessionDocument
from qdash.dbmodel.agent_chat_share import AgentChatShareDocument
from qdash.dbmodel.agent_chat_turn import AgentChatTurnDocument
from qdash.dbmodel.agent_feedback_quota import AgentFeedbackQuotaDocument
from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentBackendApplyLockDocument,
    AgentCandidateCommitDocument,
    AgentCandidateSetCommitDocument,
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)
from qdash.dbmodel.backend import BackendDocument
from qdash.dbmodel.calibration_note import CalibrationNoteDocument
from qdash.dbmodel.calibration_plan import CalibrationPlanDocument
from qdash.dbmodel.calibration_session import (
    CalibrationDecisionDocument,
    CalibrationSessionDocument,
)
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.chip_history import ChipHistoryDocument
from qdash.dbmodel.chip_note import ChipNoteDocument
from qdash.dbmodel.cooldown import CooldownDocument
from qdash.dbmodel.cooldown_wiring_event import CooldownWiringEventDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.cryostat import CryostatDocument
from qdash.dbmodel.dashboard import DashboardDocument
from qdash.dbmodel.deployment import DeploymentDocument
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.evaluation_asset import EvaluationAssetDocument
from qdash.dbmodel.evaluation_run import EvaluationRunDocument
from qdash.dbmodel.execution_counter import ExecutionCounterDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution_lock import ExecutionLockDocument
from qdash.dbmodel.execution_triage import ExecutionTriageDocument
from qdash.dbmodel.flow import FlowDocument
from qdash.dbmodel.forum import (
    ForumCategoryDocument,
    ForumCounterDocument,
    ForumLabelDocument,
    ForumPostDocument,
)
from qdash.dbmodel.metric_note import MetricNoteDocument
from qdash.dbmodel.metric_script import MetricScriptDocument
from qdash.dbmodel.note_event import NoteEventDocument
from qdash.dbmodel.notification import NotificationDocument
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_execution_counter import ProjectExecutionCounterDocument
from qdash.dbmodel.project_import import (
    ProjectImportDocument,
    ProjectImportLineageDocument,
    ProjectImportLockDocument,
)
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
)
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument
from qdash.dbmodel.run import RunDocument
from qdash.dbmodel.run_launch import RunLaunchDocument
from qdash.dbmodel.tag import TagDocument
from qdash.dbmodel.target_note import TargetNoteDocument
from qdash.dbmodel.task import TaskDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.user import UserDocument
from qdash.dbmodel.user_avatar import UserAvatarDocument


def document_models() -> list[Any]:
    """Initialize the repository and create initial data if needed."""
    return [
        AgentSessionDocument,
        AgentActionDocument,
        AgentCandidateCommitDocument,
        AgentBackendApplyLockDocument,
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
        ChipNoteDocument,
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
        ExecutionCounterDocument,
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
        ForumCategoryDocument,
        ForumPostDocument,
        ForumCounterDocument,
        ForumLabelDocument,
        MetricNoteDocument,
        TargetNoteDocument,
        EvaluationRunDocument,
        ExecutionTriageDocument,
        EvaluationDocument,
        EvaluationAssetDocument,
        NoteEventDocument,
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
