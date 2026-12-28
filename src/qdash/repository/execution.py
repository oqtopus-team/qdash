"""MongoDB implementation of ExecutionRepository.

This module provides the MongoExecutionRepository class that handles execution
state persistence to MongoDB with optimistic locking support.

Used by workflow components for managing calibration execution state.
"""

import logging
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import timedelta
from typing import Any, Final

from pymongo import ReturnDocument
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    resolve_calib_data_path,
    to_portable_calib_data_path,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.execution import (
    TERMINAL_EXECUTION_STATUSES,
    ExecutionModel,
    ExecutionStatusModel,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.repository.lookups import user_id_for_username
from qdash.repository.tag import MongoTagRepository

logger = logging.getLogger(__name__)

DEFAULT_MAX_LOCK_RETRIES: Final = 10
"""How many times :meth:`MongoExecutionRepository.update_with_optimistic_lock` retries."""

_RETRY_BACKOFF_SECONDS: Final = 0.01
_MAX_RETRY_BACKOFF_SECONDS: Final = 0.2


class OptimisticLockError(RuntimeError):
    """An optimistic-lock update kept losing to concurrent writers and gave up."""


class MongoExecutionRepository:
    """MongoDB implementation of ExecutionRepository.

    This class handles:
    - Execution state persistence to MongoDB
    - Optimistic locking for concurrent updates
    - Merge operations for task results and calibration data

    """

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        database: str | None = None,
    ) -> None:
        """Initialize MongoExecutionRepository.

        Every operation uses the shared ODM connection that ``init_odm`` binds, so the
        repository never opens a client of its own. The connection parameters are accepted
        for backward compatibility and ignored.
        """
        del host, port, username, password, database

    @staticmethod
    def _collection() -> Collection[Any]:
        """The execution history collection of the shared ODM connection."""
        return ExecutionHistoryDocument.get_collection()

    @staticmethod
    def _scope(execution_id: str, project_id: str | None) -> dict[str, Any]:
        """Filter for one execution, within ``project_id`` when it is known."""
        query: dict[str, Any] = {"execution_id": execution_id}
        if project_id is not None and project_id != "":
            query["project_id"] = project_id
        return query

    def save(self, execution: ExecutionModel) -> None:
        """Save execution state to the database.

        Parameters
        ----------
        execution : ExecutionModel
            The execution model to save

        """
        self._upsert(execution)
        self._register_tags(execution)

    @staticmethod
    def _to_document(execution: ExecutionModel) -> ExecutionHistoryDocument:
        return ExecutionHistoryDocument.from_execution_model(
            execution, user_id=user_id_for_username(execution.username)
        )

    def _upsert(self, execution: ExecutionModel) -> None:
        """Insert the execution, or write it over the stored one."""
        doc = ExecutionHistoryDocument.find_one(
            {
                "project_id": execution.project_id,
                "execution_id": execution.execution_id,
            }
        ).run()
        if doc is None:
            doc = self._to_document(execution)
            doc.save()
            return

        doc.project_id = execution.project_id
        doc.user_id = user_id_for_username(execution.username)
        doc.username = execution.username
        doc.name = execution.name
        doc.calib_data_path = to_portable_calib_data_path(execution.calib_data_path)
        doc.note = execution.note
        doc.status = execution.status
        doc.tags = execution.tags
        doc.chip_id = execution.chip_id
        doc.start_at = execution.start_at
        doc.end_at = execution.end_at
        doc.elapsed_time = (
            execution.elapsed_time.total_seconds()
            if execution.elapsed_time is not None and execution.elapsed_time != timedelta(0)
            else None
        )
        doc.message = execution.message
        doc.system_info = execution.system_info
        if execution.backend is not None:
            doc.backend = execution.backend
        doc.save()

    def save_finished(self, execution: ExecutionModel) -> bool:
        """Save a terminal ``execution`` and report whether this save ended it.

        One conditional update writes the execution only while its stored status is open, so
        concurrent saves, and the finalizer's own conditional updates, end it once. An absent
        execution is inserted, and the unique ``(project_id, execution_id)`` index lets only
        one of several concurrent inserts succeed; the others retry the conditional update.
        When it had already ended, the execution is saved unconditionally, as :meth:`save`
        does.

        Parameters
        ----------
        execution : ExecutionModel
            The execution model to save, with a completed, failed, or cancelled status

        Returns
        -------
        bool
            True when the stored execution was absent or still open before this save

        """
        if self._end_if_open(execution):
            return True
        try:
            self._to_document(execution).insert()
        except DuplicateKeyError:
            # It exists after all: created by another save since the update, or already ended.
            if self._end_if_open(execution):
                return True
            self.save(execution)
            return False
        self._register_tags(execution)
        return True

    def _end_if_open(self, execution: ExecutionModel) -> bool:
        """Write ``execution`` over the stored one only while that is open; report whether."""
        result = (
            ExecutionHistoryDocument.find(
                {
                    "project_id": execution.project_id,
                    "execution_id": execution.execution_id,
                    "status": {
                        "$nin": sorted(status.value for status in TERMINAL_EXECUTION_STATUSES)
                    },
                }
            )
            .update_many(self._build_update_ops(execution))
            .run()
        )
        if not result.matched_count:
            return False
        self._register_tags(execution)
        return True

    def _register_tags(self, execution: ExecutionModel) -> None:
        if execution.tags and execution.project_id is not None and execution.project_id != "":
            MongoTagRepository().insert_tags(
                execution.tags, execution.username, execution.project_id
            )

    def find_by_id(self, execution_id: str, project_id: str | None = None) -> ExecutionModel | None:
        """Find execution by ID.

        Parameters
        ----------
        execution_id : str
            The execution identifier
        project_id : str | None
            Project the execution belongs to; when given, only that project is searched

        Returns
        -------
        ExecutionModel | None
            The execution model if found, None otherwise

        """
        doc = ExecutionHistoryDocument.find_one(self._scope(execution_id, project_id)).run()
        if doc is None:
            return None
        return self._doc_to_model(doc.model_dump())

    def claim_scheduled_execution(self, *, project_id: str, flow_run_id: str) -> str | None:
        """Atomically claim a pre-created scheduled execution for a flow run.

        The API pre-creates an execution row with ``status="scheduled"`` and
        ``note.flow_run_id`` set when the user triggers an execution. When the
        flow process later starts, it claims that row instead of allocating a
        new execution_id.

        Parameters
        ----------
        project_id : str
            The project identifier
        flow_run_id : str
            The Prefect flow run ID stored in ``note.flow_run_id``

        Returns
        -------
        str | None
            The claimed execution_id, or None if no matching row was found

        """
        try:
            doc = self._collection().find_one_and_update(
                {
                    "project_id": project_id,
                    "note.flow_run_id": flow_run_id,
                    "status": "scheduled",
                    "note.claimed_at": {"$exists": False},
                },
                {"$set": {"note.claimed_at": now()}},
                return_document=ReturnDocument.AFTER,
            )
            if doc is None:
                return None
            return str(doc["execution_id"])
        except Exception as e:
            logger.warning("Failed to claim scheduled execution: %s", e)
            return None

    def update_with_optimistic_lock(
        self,
        execution_id: str,
        update_func: Callable[[ExecutionModel], None],
        initial_model: ExecutionModel | None = None,
        *,
        project_id: str | None = None,
        max_retries: int = DEFAULT_MAX_LOCK_RETRIES,
    ) -> ExecutionModel:
        """Update execution with optimistic locking.

        This method reads the current state, applies the update function,
        and saves with version checking to handle concurrent modifications.
        A lost race is retried with a short, bounded backoff.

        Parameters
        ----------
        execution_id : str
            The execution identifier
        update_func : callable
            Function that takes ExecutionModel and modifies it in place
        initial_model : ExecutionModel | None
            Initial model to use if document doesn't exist
        project_id : str | None
            Project the execution belongs to; defaults to ``initial_model.project_id``.
            When known, reads and writes are scoped to it.
        max_retries : int
            Retries after the first attempt before giving up

        Returns
        -------
        ExecutionModel
            The updated execution model

        Raises
        ------
        OptimisticLockError
            Every attempt lost to a concurrent modification.
        ValueError
            ``project_id`` and ``initial_model.project_id`` name different projects.

        """
        if initial_model is not None:
            if project_id is None:
                project_id = initial_model.project_id
            elif initial_model.project_id not in (None, project_id):
                msg = (
                    f"Execution {execution_id} is scoped to project {project_id!r}, but its "
                    f"initial model belongs to {initial_model.project_id!r}"
                )
                raise ValueError(msg)
        scope = self._scope(execution_id, project_id)
        collection = self._collection()

        if initial_model:
            self._ensure_document_exists(collection, scope, initial_model)

        for attempt in range(max_retries + 1):
            doc = collection.find_one(scope)
            model = self._model_for_update(doc, execution_id, initial_model)
            update_func(model)

            model.system_info = model.system_info.model_copy()
            model.system_info.updated_at = SystemInfoModel().updated_at

            result = collection.find_one_and_update(
                {
                    **scope,
                    "$or": [
                        {"_version": {"$exists": False}},
                        {"_version": doc.get("_version", 0) if doc else 0},
                    ],
                },
                {**self._build_update_ops(model), "$inc": {"_version": 1}},
                return_document=ReturnDocument.AFTER,
            )
            if result is not None:
                return self._doc_to_model(result)

            if attempt < max_retries:
                logger.info(
                    "Retrying update of execution %s after a concurrent modification (%s/%s)",
                    execution_id,
                    attempt + 1,
                    max_retries,
                )
                time.sleep(min(_RETRY_BACKOFF_SECONDS * 2**attempt, _MAX_RETRY_BACKOFF_SECONDS))

        msg = (
            f"Execution {execution_id} kept changing concurrently; gave up after "
            f"{max_retries + 1} attempts"
        )
        raise OptimisticLockError(msg)

    def _ensure_document_exists(
        self, collection: Collection[Any], scope: dict[str, Any], initial_model: ExecutionModel
    ) -> None:
        """Ensure document exists in collection.

        Parameters
        ----------
        collection
            MongoDB collection
        scope : dict[str, Any]
            Filter selecting the execution
        initial_model : ExecutionModel
            Initial model for setOnInsert

        """
        execution_id = scope["execution_id"]
        collection.update_one(
            scope,
            {
                "$setOnInsert": {
                    # A scoped update must insert into its scope, or later reads miss the row.
                    "project_id": scope.get("project_id", initial_model.project_id),
                    "username": initial_model.username,
                    "name": initial_model.name,
                    "execution_id": execution_id,
                    "calib_data_path": to_portable_calib_data_path(initial_model.calib_data_path),
                    "note": {},
                    "status": ExecutionStatusModel.SCHEDULED,
                    "tags": [],
                    "chip_id": "",
                    "start_at": None,
                    "end_at": None,
                    "elapsed_time": None,
                    "message": "",
                    "system_info": {},
                }
            },
            upsert=True,
        )

    def _build_update_ops(self, model: ExecutionModel) -> dict[str, Any]:
        """Build MongoDB update operations from model.

        Parameters
        ----------
        model : ExecutionModel
            The execution model

        Returns
        -------
        dict[str, Any]
            MongoDB update operations

        """
        update_data: dict[str, Any] = model.model_dump(mode="json")

        # Convert elapsed_time to seconds for MongoDB storage
        elapsed_time = model.elapsed_time
        elapsed_seconds = (
            elapsed_time.total_seconds()
            if elapsed_time is not None and elapsed_time != timedelta(0)
            else None
        )

        return {
            "$set": {
                "project_id": update_data["project_id"],
                "username": update_data["username"],
                "name": update_data["name"],
                "calib_data_path": to_portable_calib_data_path(model.calib_data_path),
                "note": update_data["note"],
                "status": update_data["status"],
                "tags": update_data["tags"],
                "chip_id": update_data["chip_id"],
                "start_at": model.start_at,
                "end_at": model.end_at,
                "elapsed_time": elapsed_seconds,
                "message": update_data["message"],
                "system_info": update_data["system_info"],
                # A model that does not know its backend never erases a stored one.
                **({"backend": model.backend} if model.backend is not None else {}),
            }
        }

    def _model_for_update(
        self,
        doc: dict[str, Any] | None,
        execution_id: str,
        initial_model: ExecutionModel | None,
    ) -> ExecutionModel:
        if doc is not None:
            return self._doc_to_model(doc)
        if initial_model:
            return initial_model
        raise ValueError(f"Execution {execution_id} not found")

    def _doc_to_model(self, doc: dict[str, Any]) -> ExecutionModel:
        """Convert MongoDB document to ExecutionModel.

        The stored ``calib_data_path`` is relative to the calibration data root; the model
        carries the directory this process reads and writes.

        Parameters
        ----------
        doc : dict
            MongoDB document

        Returns
        -------
        ExecutionModel
            Converted model

        """
        calib_data_path = doc.get("calib_data_path", "")
        if calib_data_path:
            # An execution stays readable when its directory cannot be looked up.
            with suppress(PathOutsideCalibData):
                calib_data_path = str(resolve_calib_data_path(calib_data_path))
        return ExecutionModel(
            project_id=doc.get("project_id"),
            username=doc.get("username", "admin"),
            name=doc.get("name", ""),
            execution_id=doc.get("execution_id", ""),
            calib_data_path=calib_data_path,
            note=doc.get("note", {}),
            status=doc.get("status", ExecutionStatusModel.SCHEDULED),
            tags=doc.get("tags", []),
            chip_id=doc.get("chip_id", ""),
            start_at=doc.get("start_at") or None,
            end_at=doc.get("end_at") or None,
            elapsed_time=doc.get("elapsed_time") or None,
            message=doc.get("message", ""),
            system_info=doc.get("system_info", {}),
            backend=doc.get("backend"),
        )
