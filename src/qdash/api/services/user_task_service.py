"""Register, list, and change the calibration tasks a project defines as Python source.

A project task is stored in MongoDB and checked statically when it is saved: the API parses it
with the task catalog rules and never imports it (see
``qdash.api.lib.task_catalog.user_tasks``). A task may not take the name of a task installed for
its backend, so a project never changes what another project runs. Enabled tasks join the
project's task catalog, and workers of the project's runs register them next to the installed
tasks (``qdash.workflow.calibtasks.user_tasks``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi import HTTPException

from qdash.api.lib.errors import ConflictError, NotFoundError, ValidationError
from qdash.api.lib.task_catalog.user_tasks import (
    SourceProblem,
    UserTaskAnalysis,
    analyze_user_task_source,
    user_task_file_path,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.schemas.task_file import ListTaskInfoResponse, TaskInfo
from qdash.api.schemas.user_task import (
    ListUserTasksResponse,
    UserTaskCreateRequest,
    UserTaskResponse,
    UserTaskSourceProblem,
    UserTaskSummary,
    UserTaskUpdateRequest,
    UserTaskValidateRequest,
    UserTaskValidateResponse,
)
from qdash.common.config.plugins import get_available_backends
from qdash.plugin_sdk import TaskDocumentation
from qdash.repository.user_task import (
    MongoUserTaskRepository,
    UserTaskExistsError,
    UserTaskMetadata,
    UserTaskRecord,
)

if TYPE_CHECKING:
    from qdash.api.lib.project import ProjectContext
    from qdash.api.services.task_file_service import TaskFileService

logger = logging.getLogger(__name__)

# The status of a source the API cannot accept; 400 is kept for malformed requests.
_INVALID_SOURCE_STATUS = 422


class UserTaskService:
    """Project-scoped registry of user-defined calibration tasks."""

    def __init__(
        self,
        repository: MongoUserTaskRepository,
        task_file_service: TaskFileService,
    ) -> None:
        self._repository = repository
        self._task_files = task_file_service

    def list_tasks(self, project_id: str, backend: str | None = None) -> ListUserTasksResponse:
        """The project's tasks, optionally of one backend, ordered by backend and name."""
        docs = self._repository.find_tasks(project_id=project_id, backend=backend)
        return ListUserTasksResponse(tasks=[_summary(doc) for doc in docs], total=len(docs))

    def get(self, project_id: str, backend: str, task_name: str) -> UserTaskResponse:
        """A task with its source and metadata.

        Raises:
            NotFoundError: The project has no such task.
        """
        return _detail(self._require(project_id, backend, task_name))

    def validate(self, body: UserTaskValidateRequest) -> UserTaskValidateResponse:
        """Check a source as a registration would, without storing anything."""
        problems = _backend_problems(body.backend)
        task: TaskInfo | None = None
        if not problems:
            analysis = analyze_user_task_source(
                body.source, backend=body.backend, task_name=body.task_name
            )
            problems = analysis.problems or self._installed_conflicts(analysis, body.backend)
            task = analysis.task if not problems else None
        return UserTaskValidateResponse(
            ok=not problems,
            task=task,
            problems=[_problem(problem) for problem in problems],
        )

    def create(self, ctx: ProjectContext, body: UserTaskCreateRequest) -> UserTaskResponse:
        """Register a task for the project.

        Raises:
            ValidationError: The backend is unknown (400) or the source is invalid (422).
            ConflictError: The name is taken by an installed task or a project task.
        """
        _raise_for_problems(_backend_problems(body.backend), status_code=400)
        task = self._checked_task(body.source, backend=body.backend, task_name=body.task_name)
        metadata = _metadata(task)
        doc = UserTaskRecord(
            project_id=ctx.project_id,
            backend=body.backend,
            task_name=task.name,
            source=body.source,
            enabled=body.enabled,
            created_by=ctx.user.username,
            created_by_user_id=ctx.user.user_id,
            updated_by=ctx.user.username,
            **metadata.fields(),
        )
        try:
            self._repository.insert(doc)
        except UserTaskExistsError:
            raise ConflictError(
                f"Task '{task.name}' is already registered for backend '{body.backend}' in "
                "this project"
            ) from None
        logger.info("Registered task %s/%s in project %s", body.backend, task.name, ctx.project_id)
        return _detail(doc)

    def update(
        self, ctx: ProjectContext, backend: str, task_name: str, body: UserTaskUpdateRequest
    ) -> UserTaskResponse:
        """Save new source as the next revision, enable or disable the task, or both.

        Raises:
            NotFoundError: The project has no such task.
            ValidationError: The new source is invalid (422).
            ConflictError: ``expected_revision`` is stale or another save landed first.
        """
        doc = self._require(ctx.project_id, backend, task_name)
        if body.source is not None and body.source != doc.source:
            expected = doc.revision if body.expected_revision is None else body.expected_revision
            if expected != doc.revision:
                raise ConflictError(
                    f"Task '{task_name}' is at revision {doc.revision}, not {expected}; "
                    "reload it and apply your change again"
                )
            task = self._checked_task(body.source, backend=backend, task_name=task_name)
            if not self._repository.update_source(
                doc,
                source=body.source,
                metadata=_metadata(task),
                updated_by=ctx.user.username,
                expected_revision=expected,
            ):
                raise ConflictError(
                    f"Task '{task_name}' changed while it was being saved; reload it and apply "
                    "your change again"
                )
        toggles = body.enabled is not None and body.enabled != doc.enabled
        if toggles and not self._repository.set_enabled(
            doc, enabled=bool(body.enabled), updated_by=ctx.user.username
        ):
            raise NotFoundError(_not_found(backend, task_name))
        return _detail(self._require(ctx.project_id, backend, task_name))

    def delete(self, ctx: ProjectContext, backend: str, task_name: str) -> SuccessResponse:
        """Remove a task from the project.

        Raises:
            NotFoundError: The project has no such task.
        """
        if not self._repository.delete(
            project_id=ctx.project_id, backend=backend, task_name=task_name
        ):
            raise NotFoundError(_not_found(backend, task_name))
        logger.info("Deleted task %s/%s in project %s", backend, task_name, ctx.project_id)
        return SuccessResponse(message=f"Deleted task '{task_name}'")

    def catalog_tasks(self, project_id: str, backend: str) -> list[TaskInfo]:
        """Catalog entries of the project's enabled tasks for ``backend``.

        A task whose name an installed task took after it was registered is left out, as the
        worker keeps the installed task in that case.
        """
        docs = self._repository.find_tasks(
            project_id=project_id, backend=backend, enabled_only=True
        )
        if not docs:
            return []
        installed = self._installed_task_names(backend)
        tasks = []
        for doc in docs:
            if doc.task_name in installed:
                logger.warning(
                    "Project %s task %s/%s is shadowed by an installed task of that name",
                    project_id,
                    backend,
                    doc.task_name,
                )
                continue
            tasks.append(_task_info(doc))
        return tasks

    def with_project_tasks(
        self,
        project_id: str,
        backend: str,
        installed: ListTaskInfoResponse,
    ) -> ListTaskInfoResponse:
        """``installed`` followed by the project's enabled tasks for ``backend``."""
        project_tasks = self.catalog_tasks(project_id, backend)
        if not project_tasks:
            return installed
        return ListTaskInfoResponse(tasks=[*installed.tasks, *project_tasks])

    def _require(self, project_id: str, backend: str, task_name: str) -> UserTaskRecord:
        doc = self._repository.get(project_id=project_id, backend=backend, task_name=task_name)
        if doc is None:
            raise NotFoundError(_not_found(backend, task_name))
        return doc

    def _checked_task(self, source: str, *, backend: str, task_name: str | None) -> TaskInfo:
        """The task ``source`` declares, or a 422/409 error explaining why it is refused."""
        analysis = analyze_user_task_source(source, backend=backend, task_name=task_name)
        _raise_for_problems(analysis.problems, status_code=_INVALID_SOURCE_STATUS)
        conflicts = self._installed_conflicts(analysis, backend)
        if conflicts:
            raise ConflictError(str(conflicts[0]))
        if analysis.task is None:  # analyze_user_task_source sets one task or problems
            raise ValidationError("The source declares no task", status_code=422)
        return analysis.task

    def _installed_conflicts(self, analysis: UserTaskAnalysis, backend: str) -> list[SourceProblem]:
        if analysis.task is None or analysis.task.name not in self._installed_task_names(backend):
            return []
        return [
            SourceProblem(
                f"Task '{analysis.task.name}' is already installed for backend '{backend}'; "
                "choose another name"
            )
        ]

    def _installed_task_names(self, backend: str) -> set[str]:
        """Names of the tasks QDash, its plugins, and task directories provide ``backend``."""
        try:
            return set(self._task_files.task_names(backend))
        except HTTPException as exc:
            # A backend whose installed tasks cannot be found has none to collide with.
            logger.debug("No installed tasks for backend %s: %s", backend, exc.detail)
            return set()


def _backend_problems(backend: str) -> list[SourceProblem]:
    available = get_available_backends()
    if backend in available:
        return []
    known = ", ".join(sorted(available)) or "none"
    return [SourceProblem(f"Unknown backend '{backend}'; available backends: {known}")]


def _raise_for_problems(problems: list[SourceProblem], *, status_code: int) -> None:
    if problems:
        details = "; ".join(str(problem) for problem in problems)
        raise ValidationError(f"Invalid task source: {details}", status_code=status_code)


def _not_found(backend: str, task_name: str) -> str:
    return f"Task '{task_name}' is not registered for backend '{backend}' in this project"


def _metadata(task: TaskInfo) -> UserTaskMetadata:
    return UserTaskMetadata(
        class_name=task.class_name,
        task_type=task.task_type,
        description=task.description,
        documentation=(
            task.documentation.model_dump(mode="json") if task.documentation is not None else None
        ),
        input_parameters=task.input_parameters,
        run_parameters=task.run_parameters,
        output_parameters=task.output_parameters,
    )


def _problem(problem: SourceProblem) -> UserTaskSourceProblem:
    return UserTaskSourceProblem(message=problem.message, line=problem.line, column=problem.column)


def _documentation(doc: UserTaskRecord) -> TaskDocumentation | None:
    if doc.documentation is None:
        return None
    return TaskDocumentation.model_validate(doc.documentation)


def _summary(doc: UserTaskRecord) -> UserTaskSummary:
    return UserTaskSummary(
        task_name=doc.task_name,
        backend=doc.backend,
        class_name=doc.class_name,
        enabled=doc.enabled,
        revision=doc.revision,
        task_type=doc.task_type,
        description=doc.description,
        created_by=doc.created_by,
        updated_by=doc.updated_by,
        created_at=doc.system_info.created_at,
        updated_at=doc.system_info.updated_at,
    )


def _detail(doc: UserTaskRecord) -> UserTaskResponse:
    return UserTaskResponse(
        **_summary(doc).model_dump(),
        source=doc.source,
        documentation=_documentation(doc),
        input_parameters=doc.input_parameters,
        run_parameters=doc.run_parameters,
        output_parameters=doc.output_parameters,
    )


def _task_info(doc: UserTaskRecord) -> TaskInfo:
    return TaskInfo(
        name=doc.task_name,
        class_name=doc.class_name,
        task_type=doc.task_type,
        description=doc.description,
        documentation=_documentation(doc),
        file_path=user_task_file_path(doc.backend, doc.task_name),
        category=doc.task_type or "other",
        enabled=True,
        input_parameters=doc.input_parameters,
        run_parameters=doc.run_parameters,
        output_parameters=doc.output_parameters,
        origin="project",
    )
