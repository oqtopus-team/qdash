"""Admin inspection, reconciliation, and force release of execution locks.

A worker that dies without running its closing hooks can leave a project's execution lock
held. ``LockReconciler`` releases such claims when Prefect confirms the run ended; force
release is the emergency path for when Prefect cannot confirm it. Force release cancels the
Prefect flow runs best-effort, fails the open executions and their tasks, and clears the
claims whatever Prefect answers.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException, status

from qdash.api.schemas.admin import (
    AdminExecutionLockClaim,
    AdminExecutionLockItem,
    AdminExecutionLockListResponse,
    AdminOpenExecution,
    ForceReleaseExecutionLockResponse,
    ReconcileExecutionLockResponse,
)
from qdash.api.services.execution.reconciliation import LockReconciler, read_flow_run_states
from qdash.api.services.execution_reconciliation import OPEN_EXECUTION_STATUSES, is_uuid
from qdash.api.services.orchestration import default_flow_run_controller
from qdash.common.utils.datetime import now
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution_lock import ExecutionLockDocument
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution_finalizer import OPEN_TASK_STATUSES

if TYPE_CHECKING:
    from qdash.api.services.orchestration import FlowRunController
    from qdash.repository.execution_history import MongoExecutionHistoryRepository
    from qdash.repository.execution_lock import MongoExecutionLockRepository

logger = logging.getLogger(__name__)

PREFECT_CANCEL_TIMEOUT_SECONDS = 5.0
_CANCELLABLE_STATES = frozenset({"SCHEDULED", "PENDING", "RUNNING", "PAUSED"})
_FLOW_CLAIM_PREFIX = "flow:"


def _aware(moment: datetime | None) -> datetime | None:
    """MongoDB returns naive datetimes that are UTC; return them as UTC."""
    if moment is None or moment.tzinfo is not None:
        return moment
    return moment.replace(tzinfo=UTC)


def _flow_run_id_of(execution: ExecutionHistoryDocument) -> str | None:
    flow_run_id = (execution.note or {}).get("flow_run_id")
    return flow_run_id if isinstance(flow_run_id, str) and flow_run_id else None


def _lock_owner_ids(lock: ExecutionLockDocument) -> set[str]:
    owners = {claim.execution_id for claim in lock.claims if claim.execution_id is not None}
    if lock.execution_id is not None:
        owners.add(lock.execution_id)
    return owners


def _open_execution_query(project_id: str, **match: str) -> dict[str, Any]:
    return {"project_id": project_id, "status": {"$in": list(OPEN_EXECUTION_STATUSES)}, **match}


@dataclass
class _ReleaseTargets:
    """What a force release closes, cancels, and releases."""

    executions: list[ExecutionHistoryDocument]
    flow_run_ids: list[str]
    release_owner_ids: set[str] = field(default_factory=set)


class AdminExecutionLockService:
    """Inspect and recover execution locks across every project (admin only)."""

    def __init__(
        self,
        history_repo: MongoExecutionHistoryRepository,
        lock_repo: MongoExecutionLockRepository,
        flow_runs: FlowRunController | None = None,
    ) -> None:
        self._history_repo = history_repo
        self._lock_repo = lock_repo
        self._flow_runs = flow_runs

    def list_locks(self) -> AdminExecutionLockListResponse:
        """List projects whose lock is held or still carries claims, by project ID."""
        docs = ExecutionLockDocument.find(
            {"$or": [{"locked": True}, {"claims.0": {"$exists": True}}]}
        ).run()
        docs = sorted(docs, key=lambda doc: doc.project_id)
        project_ids = [doc.project_id for doc in docs]
        if not project_ids:
            return AdminExecutionLockListResponse(locks=[], total=0)

        names = {
            project.project_id: project.name
            for project in ProjectDocument.find({"project_id": {"$in": project_ids}}).run()
        }
        open_by_project: dict[str, list[AdminOpenExecution]] = {}
        open_docs = ExecutionHistoryDocument.find(
            {
                "project_id": {"$in": project_ids},
                "status": {"$in": list(OPEN_EXECUTION_STATUSES)},
            }
        ).run()
        for execution in open_docs:
            open_by_project.setdefault(str(execution.project_id), []).append(
                AdminOpenExecution(
                    execution_id=execution.execution_id,
                    name=execution.name,
                    chip_id=execution.chip_id,
                    status=execution.status,
                    start_at=execution.start_at,
                    flow_run_id=_flow_run_id_of(execution),
                )
            )

        locks = [
            AdminExecutionLockItem(
                project_id=doc.project_id,
                project_name=names.get(doc.project_id),
                locked=doc.locked,
                execution_id=doc.execution_id,
                updated_at=_aware(doc.system_info.updated_at),
                claims=[
                    AdminExecutionLockClaim(
                        execution_id=claim.execution_id,
                        chip_id=claim.chip_id,
                        resources=list(claim.resources),
                        exclusive=claim.exclusive,
                        claimed_at=_aware(claim.claimed_at),
                    )
                    for claim in doc.claims
                ],
                open_executions=sorted(
                    open_by_project.get(doc.project_id, []),
                    key=lambda item: (item.start_at is None, item.start_at, item.execution_id),
                ),
            )
            for doc in docs
        ]
        return AdminExecutionLockListResponse(locks=locks, total=len(locks))

    def reconcile(self, project_id: str) -> ReconcileExecutionLockResponse:
        """Release the project's claims whose runs Prefect reports as ended."""
        self._require_lock(project_id)
        LockReconciler(self._history_repo, self._lock_repo, self._flow_runs).reconcile(
            project_id, include_running=True
        )
        doc = self._require_lock(project_id)
        return ReconcileExecutionLockResponse(
            project_id=project_id,
            locked=doc.locked,
            remaining_claim_count=len(doc.claims),
        )

    def force_release(
        self, project_id: str, execution_id: str | None, admin_username: str
    ) -> ForceReleaseExecutionLockResponse:
        """Cancel, fail, and release a claim owner, or the whole project when omitted."""
        lock = self._require_lock(project_id)
        targets = (
            self._project_targets(project_id, lock)
            if execution_id is None
            else self._owner_targets(project_id, lock, execution_id)
        )

        warnings: list[str] = []
        cancelled = self._cancel_flow_runs(targets.flow_run_ids, warnings)
        closed = self._close_executions(
            project_id,
            targets.executions,
            f"Execution lock force-released by admin ({admin_username})",
        )

        if execution_id is None:
            ExecutionLockDocument.unlock(project_id, execution_id=None)
        else:
            self._release_owners(project_id, targets.release_owner_ids | set(closed))

        released = self._is_released(project_id, execution_id, targets.release_owner_ids)
        logger.warning(
            "Admin %s force-released the execution lock of project %s "
            "(execution_id=%s, cancelled_flow_run_ids=%s, closed_execution_ids=%s, warnings=%s)",
            admin_username,
            project_id,
            execution_id,
            cancelled,
            closed,
            warnings,
        )
        return ForceReleaseExecutionLockResponse(
            project_id=project_id,
            released=released,
            cancelled_flow_run_ids=cancelled,
            closed_execution_ids=closed,
            warnings=warnings,
        )

    def _require_lock(self, project_id: str) -> ExecutionLockDocument:
        doc = ExecutionLockDocument.find_one({"project_id": project_id}).run()
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No execution lock exists for project {project_id}",
            )
        return doc

    def _project_targets(self, project_id: str, lock: ExecutionLockDocument) -> _ReleaseTargets:
        executions = ExecutionHistoryDocument.find(_open_execution_query(project_id)).run()
        return _ReleaseTargets(
            executions=executions,
            flow_run_ids=self._flow_run_ids(project_id, executions, sorted(_lock_owner_ids(lock))),
        )

    def _owner_targets(
        self, project_id: str, lock: ExecutionLockDocument, execution_id: str
    ) -> _ReleaseTargets:
        owner_ids = _lock_owner_ids(lock)
        if execution_id.startswith(_FLOW_CLAIM_PREFIX):
            flow_run_id: str | None = execution_id[len(_FLOW_CLAIM_PREFIX) :] or None
        else:
            owner = ExecutionHistoryDocument.find_one(
                {"project_id": project_id, "execution_id": execution_id}
            ).run()
            flow_run_id = _flow_run_id_of(owner) if owner is not None else None

        release_ids = {execution_id}
        if flow_run_id is not None:
            release_ids.add(f"{_FLOW_CLAIM_PREFIX}{flow_run_id}")
            siblings = ExecutionHistoryDocument.find(
                {"project_id": project_id, "note.flow_run_id": flow_run_id}
            ).run()
            # Closed siblings may still hold claims their own closing hooks never released.
            release_ids.update(sibling.execution_id for sibling in siblings)
            executions = [
                sibling for sibling in siblings if sibling.status in OPEN_EXECUTION_STATUSES
            ]
        else:
            executions = ExecutionHistoryDocument.find(
                _open_execution_query(project_id, execution_id=execution_id)
            ).run()

        if execution_id not in owner_ids and not executions:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"Execution {execution_id} holds no claim and has no open execution "
                    f"in project {project_id}"
                ),
            )
        return _ReleaseTargets(
            executions=executions,
            flow_run_ids=self._flow_run_ids(project_id, executions, [execution_id]),
            release_owner_ids=release_ids,
        )

    @staticmethod
    def _flow_run_ids(
        project_id: str, executions: list[ExecutionHistoryDocument], owners: list[str]
    ) -> list[str]:
        """Flow runs of the open executions and of every claim owner, whatever its status.

        A closed pipeline step keeps its claim while later steps of its flow run still run,
        so an owner's flow run is cancelled even when its own execution is closed.
        """
        candidates = [_flow_run_id_of(execution) for execution in executions]
        recorded: list[str] = []
        for owner in owners:
            if owner.startswith(_FLOW_CLAIM_PREFIX):
                candidates.append(owner[len(_FLOW_CLAIM_PREFIX) :])
            else:
                recorded.append(owner)
        if recorded:
            candidates.extend(
                _flow_run_id_of(doc)
                for doc in ExecutionHistoryDocument.find(
                    {"project_id": project_id, "execution_id": {"$in": recorded}}
                ).run()
            )
        return sorted({value for value in candidates if value is not None and is_uuid(value)})

    def _cancel_flow_runs(self, flow_run_ids: list[str], warnings: list[str]) -> list[str]:
        """Move still-active flow runs to Cancelling; record why one could not be cancelled."""
        if not flow_run_ids:
            return []
        controller = self._flow_runs or default_flow_run_controller()
        try:
            states = read_flow_run_states(flow_run_ids, controller)
        except Exception as error:
            logger.warning("Failed to read flow runs %s", flow_run_ids, exc_info=True)
            warnings.append(
                f"Prefect could not be reached ({type(error).__name__}: {error}); flow runs "
                f"{', '.join(flow_run_ids)} were not cancelled. Check that they are not "
                "still running."
            )
            return []

        cancelled: list[str] = []
        for flow_run_id in flow_run_ids:
            if flow_run_id not in states:
                warnings.append(f"Prefect has no flow run {flow_run_id}; nothing to cancel")
                continue
            if states[flow_run_id] not in _CANCELLABLE_STATES:
                continue
            try:
                controller.request_cancellation_blocking(
                    UUID(flow_run_id), timeout=PREFECT_CANCEL_TIMEOUT_SECONDS
                )
            except Exception as error:
                logger.warning("Failed to cancel flow run %s", flow_run_id, exc_info=True)
                warnings.append(
                    f"Could not cancel Prefect flow run {flow_run_id} "
                    f"({type(error).__name__}: {error}). Check that it is not still running."
                )
                continue
            cancelled.append(flow_run_id)
        return cancelled

    @staticmethod
    def _close_executions(
        project_id: str, executions: list[ExecutionHistoryDocument], message: str
    ) -> list[str]:
        end_time = now()
        closed: list[str] = []
        for execution in executions:
            result = (
                ExecutionHistoryDocument.find(
                    _open_execution_query(project_id, execution_id=execution.execution_id)
                )
                .update_many({"$set": {"status": "failed", "end_at": end_time, "message": message}})
                .run()
            )
            if result and result.modified_count:
                closed.append(execution.execution_id)
        if closed:
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": {"$in": closed},
                    "status": {"$in": list(OPEN_TASK_STATUSES)},
                }
            ).update_many(
                {"$set": {"status": "failed", "end_at": end_time, "message": message}}
            ).run()
        return sorted(closed)

    @staticmethod
    def _release_owners(project_id: str, owner_ids: set[str]) -> None:
        collection = ExecutionLockDocument.get_collection()
        owners = sorted(owner_ids)
        pulled = collection.update_one(
            {"project_id": project_id},
            {"$pull": {"claims": {"execution_id": {"$in": owners}}}},
        )
        no_claims = {"$or": [{"claims": {"$exists": False}}, {"claims": {"$size": 0}}]}
        if pulled.modified_count:
            # The top-level owner only mirrors the latest claim once claims exist.
            collection.update_one(
                {"project_id": project_id, **no_claims},
                {"$set": {"locked": False, "execution_id": None}},
            )
            return
        # A legacy project-wide lock carries no claims; release it only for its own owner.
        collection.update_one(
            {"project_id": project_id, **no_claims, "execution_id": {"$in": [None, *owners]}},
            {"$set": {"locked": False, "execution_id": None}},
        )

    @staticmethod
    def _is_released(project_id: str, execution_id: str | None, owner_ids: set[str]) -> bool:
        doc = ExecutionLockDocument.find_one({"project_id": project_id}).run()
        if doc is None:
            return True
        if execution_id is None:
            return not doc.locked and not doc.claims
        if any(claim.execution_id in owner_ids for claim in doc.claims):
            return False
        return not (doc.locked and not doc.claims and doc.execution_id in owner_ids)
