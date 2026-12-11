"""MongoDB implementation of ExecutionRepository.

This module provides the MongoExecutionRepository class that handles execution
state persistence to MongoDB with optimistic locking support.

Used by workflow components for managing calibration execution state.
"""

import logging
import os
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from pymongo import MongoClient, ReturnDocument
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.execution import (
    TERMINAL_EXECUTION_STATUSES,
    ExecutionModel,
    ExecutionStatusModel,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.tag import TagDocument

logger = logging.getLogger(__name__)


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

        Parameters
        ----------
        host : str | None
            MongoDB host (defaults to MONGO_HOST env var or 'mongo' for Docker)
        port : int | None
            MongoDB port (defaults to 27017 inside Docker, otherwise MONGO_PORT
            env var or 27017)
        username : str | None
            MongoDB username (defaults to env var)
        password : str | None
            MongoDB password (defaults to env var)
        database : str | None
            Database name (defaults to MONGO_DB_NAME env var or 'qdash')

        """
        self._host = host or os.getenv("MONGO_HOST", "mongo")
        # MONGO_PORT is for host-side port mapping. Inside the Docker network,
        # MongoDB always listens on 27017.
        self._port = port or (
            27017 if self._host == "mongo" else int(os.getenv("MONGO_PORT", "27017"))
        )
        self._username = username or os.getenv("MONGO_INITDB_ROOT_USERNAME")
        self._password = password or os.getenv("MONGO_INITDB_ROOT_PASSWORD")
        self._database: str = (
            database
            if database is not None and database != ""
            else os.getenv("MONGO_DB_NAME") or "qdash"
        )

    def _get_client(self) -> MongoClient[Any]:
        """Get MongoDB client.

        Returns
        -------
        MongoClient
            Connected MongoDB client

        """
        return MongoClient(
            self._host,
            port=self._port,
            username=self._username,
            password=self._password,
        )

    def _get_collection(self, client: MongoClient[Any]) -> Collection[Any]:
        """Get the execution history collection.

        Parameters
        ----------
        client : MongoClient
            MongoDB client

        Returns
        -------
        Collection
            The execution history collection

        """
        return client[self._database][ExecutionHistoryDocument.Settings.name]

    def save(self, execution: ExecutionModel) -> None:
        """Save execution state to the database.

        Parameters
        ----------
        execution : ExecutionModel
            The execution model to save

        """
        ExecutionHistoryDocument.upsert_document(execution)
        self._register_tags(execution)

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
            ExecutionHistoryDocument.from_execution_model(execution).insert()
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
            TagDocument.insert_tags(execution.tags, execution.username, execution.project_id)

    def find_by_id(self, execution_id: str) -> ExecutionModel | None:
        """Find execution by ID.

        Parameters
        ----------
        execution_id : str
            The execution identifier

        Returns
        -------
        ExecutionModel | None
            The execution model if found, None otherwise

        """
        doc = ExecutionHistoryDocument.find_one({"execution_id": execution_id}).run()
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
            client = self._get_client()
            collection = self._get_collection(client)
            doc = collection.find_one_and_update(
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
    ) -> ExecutionModel:
        """Update execution with optimistic locking.

        This method reads the current state, applies the update function,
        and saves with version checking to handle concurrent modifications.

        Parameters
        ----------
        execution_id : str
            The execution identifier
        update_func : callable
            Function that takes ExecutionModel and modifies it in place
        initial_model : ExecutionModel | None
            Initial model to use if document doesn't exist

        Returns
        -------
        ExecutionModel
            The updated execution model

        """
        try:
            client = self._get_client()
            collection = self._get_collection(client)

            # Ensure document exists with initial structure
            if initial_model:
                self._ensure_document_exists(collection, execution_id, initial_model)

            # Get latest document and apply updates with retry
            while True:
                try:
                    # Get current state
                    doc = collection.find_one({"execution_id": execution_id})
                    model = self._model_for_update(doc, execution_id, initial_model)

                    # Execute update function
                    update_func(model)

                    # Update system_info timestamp
                    model.system_info = model.system_info.model_copy()
                    model.system_info.updated_at = SystemInfoModel().updated_at

                    # Prepare update operations
                    update_ops = self._build_update_ops(model)

                    # Try to update with optimistic locking
                    result = collection.find_one_and_update(
                        {
                            "execution_id": execution_id,
                            "$or": [
                                {"_version": {"$exists": False}},
                                {"_version": doc.get("_version", 0) if doc else 0},
                            ],
                        },
                        {
                            **update_ops,
                            "$inc": {"_version": 1},
                        },
                        return_document=ReturnDocument.AFTER,
                    )

                    if result is not None:
                        # Update successful
                        return self._doc_to_model(result)

                    # If update failed, retry with latest document
                    logger.info("Retrying update due to concurrent modification")
                    continue

                except Exception:
                    logger.exception("Error during update retry")
                    raise

        except Exception:
            logger.exception("DB transaction failed")
            raise

    def _ensure_document_exists(
        self, collection: Collection[Any], execution_id: str, initial_model: ExecutionModel
    ) -> None:
        """Ensure document exists in collection.

        Parameters
        ----------
        collection
            MongoDB collection
        execution_id : str
            Execution ID
        initial_model : ExecutionModel
            Initial model for setOnInsert

        """
        collection.update_one(
            {"execution_id": execution_id},
            {
                "$setOnInsert": {
                    "project_id": initial_model.project_id,
                    "username": initial_model.username,
                    "name": initial_model.name,
                    "execution_id": execution_id,
                    "calib_data_path": initial_model.calib_data_path,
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
                "calib_data_path": update_data["calib_data_path"],
                "note": update_data["note"],
                "status": update_data["status"],
                "tags": update_data["tags"],
                "chip_id": update_data["chip_id"],
                "start_at": model.start_at,
                "end_at": model.end_at,
                "elapsed_time": elapsed_seconds,
                "message": update_data["message"],
                "system_info": update_data["system_info"],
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

        Parameters
        ----------
        doc : dict
            MongoDB document

        Returns
        -------
        ExecutionModel
            Converted model

        """
        return ExecutionModel(
            project_id=doc.get("project_id"),
            username=doc.get("username", "admin"),
            name=doc.get("name", ""),
            execution_id=doc.get("execution_id", ""),
            calib_data_path=doc.get("calib_data_path", ""),
            note=doc.get("note", {}),
            status=doc.get("status", ExecutionStatusModel.SCHEDULED),
            tags=doc.get("tags", []),
            chip_id=doc.get("chip_id", ""),
            start_at=doc.get("start_at") or None,
            end_at=doc.get("end_at") or None,
            elapsed_time=doc.get("elapsed_time") or None,
            message=doc.get("message", ""),
            system_info=doc.get("system_info", {}),
        )
