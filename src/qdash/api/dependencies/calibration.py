"""Providers of the calibration, pipeline, and calibration session services."""

from typing import TYPE_CHECKING, Any

from qdash.api.dependencies.agent import get_agent_session_audit_service
from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.execution import get_execution_service
from qdash.api.dependencies.repositories import (
    get_calibration_note_repository,
    get_qubit_calibration_repository,
    get_task_definition_repository,
    get_task_result_repository,
)
from qdash.api.dependencies.task import get_task_file_service
from qdash.api.services.calibration_service import CalibrationService

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo
    from qdash.api.services.calibration_pipeline_plan_service import PipelinePlanService
    from qdash.api.services.calibration_pipeline_service import CalibrationPipelineService
    from qdash.api.services.calibration_session.audit import CalibrationSessionAuditService
    from qdash.api.services.calibration_session.service import CalibrationSessionService


@cached_dependency_provider
def get_calibration_service() -> CalibrationService:
    """Get the calibration service instance.

    Returns
    -------
    CalibrationService
        The calibration service

    """
    return CalibrationService(
        calibration_note_repository=get_calibration_note_repository(),
    )


@cached_dependency_provider
def get_calibration_pipeline_service() -> "CalibrationPipelineService":
    """Get the calibration pipeline service instance."""
    from fastapi import HTTPException

    from qdash.api.services.calibration_pipeline_service import CalibrationPipelineService

    def task_catalog(backend: str) -> "dict[str, TaskInfo]":
        try:
            tasks = get_task_file_service().list_task_info(backend).tasks
        except HTTPException as exc:
            # The preflight must not pass a spec it could not check.
            raise LookupError(str(exc.detail)) from exc
        return {task.name: task for task in tasks}

    def qubit_data(project_id: str, chip_id: str, qid: str) -> dict[str, Any]:
        return get_qubit_calibration_repository().get_calibration_data(
            project_id=project_id, chip_id=chip_id, qid=qid
        )

    def source_run_parameters(project_id: str, task_id: str) -> dict[str, Any] | None:
        results = get_task_result_repository().find(
            {"project_id": project_id, "task_id": task_id}, limit=1
        )
        return dict(results[0].run_parameters) if results else None

    def backend_tasks(backend: str) -> list[str]:
        return get_task_file_service().enabled_task_names(backend)

    return CalibrationPipelineService(
        task_definition_repository=get_task_definition_repository(),
        backend_tasks=backend_tasks,
        task_catalog=task_catalog,
        qubit_data=qubit_data,
        source_run_parameters=source_run_parameters,
    )


def get_pipeline_plan_service() -> "PipelinePlanService":
    """Get the stored calibration pipeline plan service instance."""
    from qdash.api.services.calibration_pipeline_plan_service import PipelinePlanService

    return PipelinePlanService(get_calibration_pipeline_service())


@cached_dependency_provider
def get_calibration_session_service() -> "CalibrationSessionService":
    """Get the calibration session service instance."""
    from qdash.api.services.calibration_session.service import CalibrationSessionService

    return CalibrationSessionService(execution_service=get_execution_service())


@cached_dependency_provider
def get_calibration_session_audit_service() -> "CalibrationSessionAuditService":
    """Get the calibration session audit service, with the agent session audit's timeline."""
    from qdash.api.services.calibration_session.audit import CalibrationSessionAuditService

    return CalibrationSessionAuditService(agent_timeline=get_agent_session_audit_service().timeline)
