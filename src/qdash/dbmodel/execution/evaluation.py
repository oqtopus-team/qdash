"""Document model for one calibration evaluation of one task result."""

from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.evaluation import (
    EvaluationInputModel,
    EvaluationOutputModel,
    EvaluationPlannerModel,
    EvaluationStatus,
    EvaluationVerdictModel,
    EvaluatorModel,
)
from qdash.dbmodel.odm import Document


class EvaluationDocument(Document):
    """A snapshot of one `qcal_evaluate` call and the human verdict on it.

    Input and output are stored as the runtime reported them, so the record
    stands on its own after the extension, model or task knowledge changes.
    """

    evaluation_id: Annotated[str, Field(description="Evaluation identifier (ev_<hex>)")]
    run_id: Annotated[str, Field(description="Run this evaluation belongs to")]
    project_id: Annotated[str, Field(description="Owning project identifier")]
    chip_id: Annotated[str, Field(description="Chip of the task result")]
    task_id: Annotated[str, Field(description="Task result that was evaluated")]
    task_name: Annotated[str, Field(description="Calibration task name")]
    qid: Annotated[str, Field(description="Qubit or coupling id of the task result")]
    execution_id: Annotated[
        str, Field(default="", description="Execution the task result came from")
    ]
    status: Annotated[EvaluationStatus, Field(default="pending")]
    requested_at: Annotated[datetime, Field(default_factory=now)]
    started_at: Annotated[datetime | None, Field(default=None)]
    completed_at: Annotated[datetime | None, Field(default=None)]
    error: Annotated[
        str | None, Field(default=None, description="Why the evaluation failed, when it did")
    ]
    input: Annotated[EvaluationInputModel | None, Field(default=None)]
    output: Annotated[EvaluationOutputModel | None, Field(default=None)]
    evaluator: Annotated[EvaluatorModel | None, Field(default=None)]
    planner: Annotated[
        EvaluationPlannerModel | None,
        Field(default=None, description="The planner turn, when the run used planner mode"),
    ]
    verdict: Annotated[EvaluationVerdictModel | None, Field(default=None)]
    verdicts: Annotated[
        list[EvaluationVerdictModel],
        Field(default_factory=list, description="Current verdict of each reviewer"),
    ]
    verdict_history: Annotated[
        list[EvaluationVerdictModel],
        Field(default_factory=list, description="Immutable verdict changes, oldest first"),
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "evaluation"
        indexes: ClassVar = [
            IndexModel(
                [("evaluation_id", ASCENDING)], unique=True, name="evaluation_id_unique_idx"
            ),
            IndexModel([("run_id", ASCENDING), ("qid", ASCENDING)], name="evaluation_run_qid_idx"),
            IndexModel(
                [("project_id", ASCENDING), ("task_id", ASCENDING), ("requested_at", DESCENDING)],
                name="evaluation_task_requested_idx",
            ),
        ]
