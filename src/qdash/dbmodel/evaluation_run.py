"""Document model for one bulk calibration evaluation run."""

from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.evaluation import (
    EvaluationMode,
    EvaluationRunStatus,
    EvaluationTrigger,
    EvaluatorModel,
)
from qdash.dbmodel.odm import Document


class EvaluationRunDocument(Document):
    """One request to evaluate the latest result of a task across a chip.

    The run is the unit of comparison: the same selection evaluated again
    after a change to the evaluation model, the extension or the task's
    reference yields a second run with the same shape.
    """

    run_id: Annotated[str, Field(description="Run identifier (evr_<hex>)")]
    project_id: Annotated[str, Field(description="Owning project identifier")]
    chip_id: Annotated[str, Field(description="Chip the task results belong to")]
    task_name: Annotated[str, Field(description="Calibration task that was evaluated")]
    entity_type: Annotated[str, Field(description='"qubit" or "coupling"')]
    date: Annotated[
        str | None,
        Field(
            default=None,
            description="YYYYMMDD when a historical day was evaluated; None for latest",
        ),
    ]
    question: Annotated[
        str | None,
        Field(default=None, description="Specific question asked on top of the standard diagnosis"),
    ]
    knowledge_draft_id: Annotated[
        str | None,
        Field(
            default=None,
            description="Uploaded knowledge draft evaluated against, instead of the shared one",
        ),
    ]
    knowledge_draft_name: Annotated[
        str | None, Field(default=None, description="File name of that draft's zip")
    ]
    trigger: Annotated[EvaluationTrigger, Field(default="bulk")]
    mode: Annotated[EvaluationMode, Field(default="direct")]
    with_examples: Annotated[
        bool, Field(default=False, description="Labeled examples were shown before each figure")
    ]
    planner_model: Annotated[
        str | None,
        Field(default=None, description="provider/modelId of the planner, in planner mode"),
    ]
    evaluation_model: Annotated[
        str | None,
        Field(
            default=None, description="Configured provider/modelId requested for every evaluation"
        ),
    ]
    requested_by: Annotated[str, Field(description="Username that requested the run")]
    requested_at: Annotated[datetime, Field(default_factory=now)]
    completed_at: Annotated[datetime | None, Field(default=None)]
    heartbeat_at: Annotated[
        datetime | None,
        Field(default=None, description="Last proof that an API worker owns this run"),
    ]
    status: Annotated[EvaluationRunStatus, Field(default="running")]
    total: Annotated[int, Field(default=0, description="Evaluations in the run")]
    completed_count: Annotated[int, Field(default=0)]
    failed_count: Annotated[int, Field(default=0)]
    model: Annotated[
        str | None, Field(default=None, description="provider/modelId of the first evaluation")
    ]
    evaluator: Annotated[
        EvaluatorModel | None,
        Field(default=None, description="Extension that produced the first evaluation"),
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "evaluation_run"
        indexes: ClassVar = [
            IndexModel([("run_id", ASCENDING)], unique=True, name="evaluation_run_id_unique_idx"),
            IndexModel(
                [("project_id", ASCENDING), ("chip_id", ASCENDING), ("requested_at", DESCENDING)],
                name="evaluation_run_chip_requested_idx",
            ),
            # Project-wide list order: newest first, run ID breaking ties between pages.
            IndexModel(
                [("project_id", ASCENDING), ("requested_at", DESCENDING), ("run_id", DESCENDING)],
                name="evaluation_run_project_requested_idx",
            ),
        ]
