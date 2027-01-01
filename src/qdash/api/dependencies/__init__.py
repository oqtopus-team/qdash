"""FastAPI dependency providers that inject repositories and services into route handlers.

Each module holds the providers of one domain; import the providers from this package.
"""

from qdash.api.dependencies.admin import (
    get_admin_execution_lock_service,
    get_admin_service,
)
from qdash.api.dependencies.agent import (
    get_agent_chat_session_service,
    get_agent_chat_share_service,
    get_agent_intervention_forum_service,
    get_agent_intervention_service,
    get_agent_investigation_service,
    get_agent_runtime,
    get_agent_session_audit_service,
    get_agent_session_service,
    get_evaluation_service,
    get_execution_triage_service,
    get_run_triage_service,
    get_source_access_service,
)
from qdash.api.dependencies.auth import (
    get_auth_service,
    get_user_avatar_service,
)
from qdash.api.dependencies.cache import clear_dependency_caches
from qdash.api.dependencies.calibration import (
    get_calibration_plan_service,
    get_calibration_run_service,
    get_calibration_service,
    get_calibration_session_audit_service,
    get_calibration_session_service,
)
from qdash.api.dependencies.chip import (
    get_chip_config_setup,
    get_chip_service,
    get_cooldown_service,
    get_cooldown_wiring_event_service,
    get_cryostat_service,
    get_device_topology_service,
)
from qdash.api.dependencies.config import (
    get_backend_service,
    get_config_file_service,
    get_config_service,
    get_file_service,
)
from qdash.api.dependencies.execution import (
    get_execution_group_service,
    get_execution_service,
)
from qdash.api.dependencies.flow import (
    get_flow_schedule_service,
    get_flow_service,
)
from qdash.api.dependencies.forum import (
    get_agent_feedback_forum_service,
    get_forum_service,
    get_notification_service,
)
from qdash.api.dependencies.mcp_usage import get_mcp_usage_service
from qdash.api.dependencies.metrics import (
    get_dashboard_bundle_service,
    get_dashboard_service,
    get_metric_script_service,
    get_metrics_service,
)
from qdash.api.dependencies.plugin_hooks import get_plugin_hook_service
from qdash.api.dependencies.project import (
    get_project_import_service,
    get_project_service,
)
from qdash.api.dependencies.provenance import (
    get_manual_update_service,
    get_provenance_service,
    get_seed_import_service,
)
from qdash.api.dependencies.repositories import (
    get_activity_repository,
    get_backend_repository,
    get_calibration_note_repository,
    get_calibration_state_store,
    get_chip_repository,
    get_cooldown_repository,
    get_cooldown_wiring_event_repository,
    get_coupling_calibration_repository,
    get_cryostat_repository,
    get_dashboard_repository,
    get_execution_counter_repository,
    get_execution_history_repository,
    get_execution_lock_repository,
    get_flow_repository,
    get_membership_repository,
    get_metric_script_repository,
    get_parameter_version_repository,
    get_project_repository,
    get_provenance_relation_repository,
    get_qubit_calibration_repository,
    get_tag_repository,
    get_task_definition_repository,
    get_task_result_repository,
    get_user_repository,
)
from qdash.api.dependencies.task import (
    get_knowledge_draft_store,
    get_reanalysis_service,
    get_task_file_service,
    get_task_result_service,
    get_task_service,
)

__all__ = [
    "clear_dependency_caches",
    "get_activity_repository",
    "get_admin_execution_lock_service",
    "get_admin_service",
    "get_agent_chat_session_service",
    "get_agent_chat_share_service",
    "get_agent_feedback_forum_service",
    "get_agent_intervention_forum_service",
    "get_agent_intervention_service",
    "get_agent_investigation_service",
    "get_agent_runtime",
    "get_agent_session_audit_service",
    "get_agent_session_service",
    "get_auth_service",
    "get_backend_repository",
    "get_backend_service",
    "get_calibration_note_repository",
    "get_calibration_plan_service",
    "get_calibration_run_service",
    "get_calibration_service",
    "get_calibration_session_audit_service",
    "get_calibration_session_service",
    "get_calibration_state_store",
    "get_chip_config_setup",
    "get_chip_repository",
    "get_chip_service",
    "get_config_file_service",
    "get_config_service",
    "get_cooldown_repository",
    "get_cooldown_service",
    "get_cooldown_wiring_event_repository",
    "get_cooldown_wiring_event_service",
    "get_coupling_calibration_repository",
    "get_cryostat_repository",
    "get_cryostat_service",
    "get_dashboard_bundle_service",
    "get_dashboard_repository",
    "get_dashboard_service",
    "get_device_topology_service",
    "get_evaluation_service",
    "get_execution_counter_repository",
    "get_execution_group_service",
    "get_execution_history_repository",
    "get_execution_lock_repository",
    "get_execution_service",
    "get_execution_triage_service",
    "get_file_service",
    "get_flow_repository",
    "get_flow_schedule_service",
    "get_flow_service",
    "get_forum_service",
    "get_knowledge_draft_store",
    "get_manual_update_service",
    "get_mcp_usage_service",
    "get_membership_repository",
    "get_metric_script_repository",
    "get_metric_script_service",
    "get_metrics_service",
    "get_notification_service",
    "get_parameter_version_repository",
    "get_plugin_hook_service",
    "get_project_import_service",
    "get_project_repository",
    "get_project_service",
    "get_provenance_relation_repository",
    "get_provenance_service",
    "get_qubit_calibration_repository",
    "get_reanalysis_service",
    "get_run_triage_service",
    "get_seed_import_service",
    "get_source_access_service",
    "get_tag_repository",
    "get_task_definition_repository",
    "get_task_file_service",
    "get_task_result_repository",
    "get_task_result_service",
    "get_task_service",
    "get_user_avatar_service",
    "get_user_repository",
]
