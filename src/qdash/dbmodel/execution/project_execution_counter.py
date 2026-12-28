"""Project-wide daily execution counters, independent of chip identity."""

from typing import ClassVar

from pydantic import Field
from pymongo import ASCENDING, IndexModel

from qdash.dbmodel.odm import Document


class ProjectExecutionCounterDocument(Document):
    """Allocate execution IDs in the same namespace as execution history."""

    project_id: str
    date: str
    index: int
    username: str
    user_id: str | None = None
    chip_ids: list[str] = Field(default_factory=list)

    class Settings:
        name = "project_execution_counter"
        indexes: ClassVar = [
            IndexModel([("project_id", ASCENDING), ("date", ASCENDING)], unique=True)
        ]
