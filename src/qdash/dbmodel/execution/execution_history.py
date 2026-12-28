# dbmodel/execution/execution_history.py
from datetime import timedelta
from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.config.path_resolver import to_portable_calib_data_path
from qdash.datamodel.execution import ExecutionModel
from qdash.datamodel.field_types import ElapsedSeconds, TimezoneAwareDatetime
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.lookups import user_id_for_username
from qdash.dbmodel.odm import Document


class ExecutionHistoryDocument(Document):
    """Document for storing execution history metadata.

    Attributes
    ----------
        project_id (str): The owning project identifier.
        execution_id (str): The execution ID. e.g. "0".
        status (str): The status of the execution. e.g. "completed".
        note (str): The note. e.g. "This is a note".
        tags (list[str]): The tags. e.g. ["tag1", "tag2"].
        message (str): The message. e.g. "This is a message".
        start_at (datetime): The time when the execution started.
        end_at (datetime): The time when the execution ended.
        elapsed_time (float): The elapsed time in seconds.
        system_info (SystemInfoModel): The system information.

    Note
    ----
        Task results are stored in task_result_history collection.
        Calibration data is stored in qubit/coupling collections.

    """

    project_id: str | None = Field(None, description="Owning project identifier")
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    name: Annotated[str, Field(description="The name of the execution")]
    execution_id: Annotated[str, Field(description="The execution ID")]
    calib_data_path: Annotated[str, Field(description="The path to the calibration data")]
    note: Annotated[dict[str, Any], Field(description="The note")]
    status: Annotated[str, Field(description="The status of the execution")]
    tags: Annotated[list[str], Field(description="The tags")]
    chip_id: Annotated[str, Field(description="The chip ID")]
    start_at: TimezoneAwareDatetime = Field(None, description="The time when the execution started")
    end_at: TimezoneAwareDatetime = Field(None, description="The time when the execution ended")
    elapsed_time: ElapsedSeconds = Field(None, description="The elapsed time in seconds")
    message: Annotated[str, Field(description="The message")]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]
    backend: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Backend the execution ran on; None for executions recorded before it was stored"
            ),
        ),
    ]

    class Settings:
        """Settings for the document."""

        name = "execution_history"
        indexes: ClassVar = [
            IndexModel([("project_id", ASCENDING), ("execution_id", ASCENDING)], unique=True),
            IndexModel(
                [("project_id", ASCENDING), ("chip_id", ASCENDING), ("start_at", DESCENDING)]
            ),
            IndexModel([("project_id", ASCENDING), ("start_at", DESCENDING)]),
            # Resolve an execution from its Prefect flow run. Partial, not sparse: a compound
            # sparse index still holds every row with a project_id.
            IndexModel(
                [("project_id", ASCENDING), ("note.flow_run_id", ASCENDING)],
                partialFilterExpression={"note.flow_run_id": {"$type": "string"}},
            ),
            # The step executions of a calibration run, which the worker stamps in the note.
            IndexModel(
                [("project_id", ASCENDING), ("note.calibration_run_id", ASCENDING)],
                sparse=True,
            ),
            IndexModel(
                [("project_id", ASCENDING), ("username", ASCENDING), ("start_at", DESCENDING)]
            ),
            IndexModel(
                [("project_id", ASCENDING), ("user_id", ASCENDING), ("start_at", DESCENDING)]
            ),
        ]

    @classmethod
    def from_execution_model(cls, execution_model: ExecutionModel) -> "ExecutionHistoryDocument":
        return cls(
            project_id=execution_model.project_id,
            user_id=user_id_for_username(execution_model.username),
            username=execution_model.username,
            name=execution_model.name,
            execution_id=execution_model.execution_id,
            calib_data_path=to_portable_calib_data_path(execution_model.calib_data_path),
            note=execution_model.note,
            status=execution_model.status,
            tags=execution_model.tags,
            chip_id=execution_model.chip_id,
            start_at=execution_model.start_at,
            end_at=execution_model.end_at,
            elapsed_time=execution_model.elapsed_time,
            message=execution_model.message,
            system_info=execution_model.system_info.model_dump(),
            backend=execution_model.backend,
        )

    @classmethod
    def upsert_document(cls, execution_model: ExecutionModel) -> "ExecutionHistoryDocument":
        doc = cls.find_one(
            {
                "project_id": execution_model.project_id,
                "execution_id": execution_model.execution_id,
            }
        ).run()
        if doc is None:
            doc = cls.from_execution_model(execution_model)
            doc.save()
            return doc

        doc.project_id = execution_model.project_id
        doc.user_id = user_id_for_username(execution_model.username)
        doc.username = execution_model.username
        doc.name = execution_model.name
        doc.calib_data_path = to_portable_calib_data_path(execution_model.calib_data_path)
        doc.note = execution_model.note
        doc.status = execution_model.status
        doc.tags = execution_model.tags
        doc.chip_id = execution_model.chip_id
        doc.start_at = execution_model.start_at
        doc.end_at = execution_model.end_at
        doc.elapsed_time = (
            execution_model.elapsed_time.total_seconds()
            if execution_model.elapsed_time is not None
            and execution_model.elapsed_time != timedelta(0)
            else None
        )
        doc.message = execution_model.message
        doc.system_info = execution_model.system_info
        if execution_model.backend is not None:
            doc.backend = execution_model.backend
        doc.save()
        return doc

    model_config = ConfigDict(
        from_attributes=True,
    )
