"""Persistence model for read-only Agent diagnoses of executions."""

from typing import ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.datamodel.execution_triage import ExecutionTriageModel
from qdash.dbmodel.odm import Document

EXECUTION_TRIAGE_COLLECTION = "execution_triage"
# One active diagnosis per project and scope (see ``execution_triage_scope_key``).
EXECUTION_TRIAGE_ACTIVE_INDEX = "execution_triage_active_scope_unique"


class ExecutionTriageDocument(ExecutionTriageModel, Document):
    """One diagnosis of an execution; see :class:`ExecutionTriageModel` for the fields.

    ``active_key`` is the scope key while the diagnosis is pending or running and None once it
    settled. A unique partial index over it lets exactly one diagnosis of a scope be active,
    however many requests race to start one.
    """

    # Document assigns model_config without a ClassVar annotation, so ty reads it as
    # an instance attribute once a BaseModel subclass precedes Document in the bases.
    model_config = ConfigDict(from_attributes=True)  # ty: ignore[incompatible-attribute-override]

    active_key: str | None = Field(
        default=None, description="The scope this diagnosis holds while it is active"
    )

    class Settings:
        """Mongo collection metadata."""

        name = EXECUTION_TRIAGE_COLLECTION
        indexes: ClassVar = [
            IndexModel([("evaluation_id", ASCENDING)], unique=True),
            IndexModel(
                [("project_id", ASCENDING), ("active_key", ASCENDING)],
                name=EXECUTION_TRIAGE_ACTIVE_INDEX,
                unique=True,
                partialFilterExpression={"active_key": {"$type": "string"}},
            ),
            # The diagnoses of one execution, newest first.
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("execution_id", ASCENDING),
                    ("requested_at", DESCENDING),
                ]
            ),
            # The AI Evaluations list: every diagnosis of the project, newest first.
            IndexModel([("project_id", ASCENDING), ("requested_at", DESCENDING)]),
        ]
