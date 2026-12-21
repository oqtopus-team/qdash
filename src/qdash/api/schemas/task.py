"""Schema definitions for task router."""

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from qdash.api.schemas.flow import CALIBRATION_SESSION_FIELD, IDEMPOTENCY_KEY_FIELD
from qdash.datamodel.evaluation import EvaluationExampleModel
from qdash.datamodel.field_types import ElapsedTime
from qdash.datamodel.task import TaskResultInputParameter, TaskResultOutputParameter
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.datamodel.task_settings import (
    LEGACY_UPDATE_CALIBRATION_PARAMETERS,
    LEGACY_UPDATE_CALIBRATION_PARAMETERS_DEPRECATION,
    UPDATE_CALIBRATION_PARAMETERS,
    resolve_update_calibration_parameters_alias,
)
from qdash.plugin_sdk import TaskWarning

logger = logging.getLogger(__name__)


class InputParameterModel(BaseModel):
    """Input parameter class."""

    unit: str = ""
    value_type: str = "float"
    value: tuple[int | float, ...] | int | float | None = None
    description: str = ""


class TaskResponse(BaseModel):
    """Response model for a task."""

    name: str
    description: str
    backend: str | None = None
    task_type: str
    input_parameters: dict[str, InputParameterModel]
    output_parameters: dict[str, InputParameterModel]


class ListTaskResponse(BaseModel):
    """Response model for a list of tasks."""

    tasks: list[TaskResponse]


class QuickRunTaskRequest(BaseModel):
    """Request to execute one task directly from the task catalog."""

    chip_id: str
    qid: str
    backend_name: str | None = None
    source_task_id: str | None = Field(
        default=None,
        description="Source result for provenance only; execution uses current task definitions",
    )
    input_parameter_overrides: dict[str, Any] = Field(default_factory=dict)
    run_parameter_overrides: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Run parameter values keyed by name. A bare value takes the task's declared "
            "type. A parameter that declares a generated range also takes "
            '{"value": [...], "value_type": ...} with np.linspace, np.logspace, '
            "np.arange, range, or list to run the sweep in another form."
        ),
    )
    reconfigure: bool = False
    update_calibration_parameters: bool = Field(
        default=False,
        description=(
            "Replace the current calibration values with the task's validated outputs. "
            "When false, the run still saves its task history, figures and raw data."
        ),
    )
    update_params: bool = False
    calibration_session_id: str | None = Field(
        default=None, min_length=1, max_length=200, description=CALIBRATION_SESSION_FIELD
    )
    idempotency_key: str | None = Field(
        default=None, min_length=1, max_length=128, description=IDEMPOTENCY_KEY_FIELD
    )
    persist_output_parameters: bool | None = Field(
        default=None,
        deprecated=True,
        exclude=True,
        description=(
            "Deprecated alias of update_calibration_parameters; it will be removed. "
            "A value that differs from update_calibration_parameters is rejected."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_writeback(cls, data: Any) -> Any:
        """Map the deprecated alias onto ``update_calibration_parameters``."""
        if not isinstance(data, dict) or LEGACY_UPDATE_CALIBRATION_PARAMETERS not in data:
            return data
        data = dict(data)
        legacy = data.pop(LEGACY_UPDATE_CALIBRATION_PARAMETERS)
        if legacy is None:
            return data
        resolved = resolve_update_calibration_parameters_alias(
            data.get(UPDATE_CALIBRATION_PARAMETERS), legacy
        )
        logger.warning(LEGACY_UPDATE_CALIBRATION_PARAMETERS_DEPRECATION)
        data[UPDATE_CALIBRATION_PARAMETERS] = resolved
        return data


class KnowledgeFigureResponse(BaseModel):
    """A figure of the knowledge, inlined so the UI can show it without another request."""

    alt: str = ""
    path: str
    base64_data: str = ""
    mime_type: str = ""


class KnowledgeExampleResponse(BaseModel):
    """An expert-labeled example plot of the task."""

    id: str
    title: str
    date: str = ""
    chip: str = ""
    qid: str = ""
    outcome: str
    fit_quality: str = ""
    verdict: str = ""
    source: str = ""
    status: str = Field(
        default="", description="The task's status code the example demonstrates, e.g. SUCCESS"
    )
    suggested_range: str = Field(
        default="", description="The corrective range the example's status calls for"
    )
    parameters: str = Field(
        default="", description="JSON of the values read from the example's plot"
    )
    figures: list[KnowledgeFigureResponse] = []
    diagnosis: str = ""
    label: str = Field(
        default="", description="The demonstration label: outcome, fit quality, verdict, diagnosis"
    )


class NextActionResponse(BaseModel):
    """One autonomous-plan step, keyed by the evaluation status that triggers it."""

    action: str = Field(description="continue, retry, run_task, or request_human")
    task: str | None = Field(default=None, description="The task to run next, for run_task")
    overrides: dict[str, float] = Field(default_factory=dict)
    suggested_range_parameter: str | None = Field(
        default=None,
        description="Input set from the midpoint of the evaluation's suggested range, for retry",
    )
    note: str = ""


class TaskReferenceResponse(BaseModel):
    """The task's reference for the evaluation model, in QCalEval's shape.

    The background goes before every question; the other fields fill the
    family-specific parts of the question templates.
    """

    background: str = Field(
        default="", description="What the experiment does and what a successful result looks like"
    )
    guidance: list[str] = Field(
        default_factory=list, description="Points the significance question asks to explain"
    )
    parameters: dict[str, str] = Field(
        default_factory=dict, description="Extraction schema: parameter name -> JSON type"
    )
    statuses: dict[str, str] = Field(
        default_factory=dict,
        description="Decision criteria: status code -> criterion, SUCCESS first",
    )
    range_format: str | None = Field(
        default=None, description="How a suggested corrective range is written"
    )


class TaskKnowledgeResponse(BaseModel):
    """Task knowledge: the background, its figures, labeled examples, and the rendered prompt."""

    name: str
    category: str = Field(default="", description="calibtasks package, e.g. one_qubit_coarse")
    background: str = ""
    figures: list[KnowledgeFigureResponse] = []
    examples: list[KnowledgeExampleResponse] = []
    prompt_text: str = Field(
        description="The background as Markdown, headed by the experiment name"
    )
    next_actions: dict[str, NextActionResponse] = Field(
        default_factory=dict,
        description=(
            "Autonomous-plan step per evaluation status code, from task.md's frontmatter. "
            "A status without an entry stops the plan for human review."
        ),
    )
    reference: TaskReferenceResponse = Field(
        default_factory=TaskReferenceResponse,
        description="The background and question-template parts for the evaluation model",
    )


class EvaluationPromptQuestion(BaseModel):
    """One question's prompt, as the evaluation model would receive it."""

    key: str = Field(description="The question key, e.g. fit_reliability")
    prompt: str = Field(description="The user turn; [figure] marks where an image goes")


class EvaluationPromptPreviewResponse(BaseModel):
    """The prompts an evaluation of a task would send, built without a figure or a model call."""

    task_name: str
    with_examples: bool = Field(
        default=False, description="Whether the task's labeled examples were laid out"
    )
    model: str | None = Field(
        default=None, description="provider/modelId of the model that would judge, when configured"
    )
    questions: list[EvaluationPromptQuestion] = Field(default_factory=list)
    knowledge_chars: int | None = Field(
        default=None, description="Length of the reference the prompts were built from"
    )
    knowledge_sha256: str | None = Field(
        default=None, description="SHA-256 of that reference, to tell two versions apart"
    )
    examples: list[EvaluationExampleModel] = Field(
        default_factory=list, description="The labeled examples fetched for the preview"
    )
    examples_used: int = Field(default=0, description="How many of them the prompts show")

    @classmethod
    def from_runtime(cls, payload: Mapping[str, object]) -> "EvaluationPromptPreviewResponse":
        """Build the response from the runtime's preview body.

        The body is unvalidated JSON from another process, so each field is read only when
        it has the expected type and falls back to its default otherwise.
        """
        knowledge = payload.get("knowledge")
        if not isinstance(knowledge, Mapping):
            knowledge = {}
        questions = payload.get("questions")
        examples = payload.get("examples")
        model = payload.get("model")
        chars = knowledge.get("chars")
        sha256 = knowledge.get("sha256")
        examples_used = payload.get("examples_used")
        return cls(
            task_name=str(payload.get("task_name") or ""),
            with_examples=payload.get("with_examples") is True,
            model=model if isinstance(model, str) else None,
            questions=[
                EvaluationPromptQuestion(
                    key=str(q.get("key") or ""), prompt=str(q.get("prompt") or "")
                )
                for q in (questions if isinstance(questions, list) else [])
                if isinstance(q, Mapping)
            ],
            knowledge_chars=chars if isinstance(chars, int) else None,
            knowledge_sha256=sha256 if isinstance(sha256, str) else None,
            examples=[
                EvaluationExampleModel.model_validate(e)
                for e in (examples if isinstance(examples, list) else [])
                if isinstance(e, Mapping)
            ],
            examples_used=examples_used if isinstance(examples_used, int) else 0,
        )


class TaskKnowledgeSummaryResponse(BaseModel):
    """Summary response for list endpoint (no heavy fields)."""

    name: str
    category: str = ""
    summary: str
    example_count: int = 0
    figure_count: int = 0


class ListTaskKnowledgeResponse(BaseModel):
    """Response model for listing all task knowledge entries."""

    items: list[TaskKnowledgeSummaryResponse]
    categories: dict[str, str] = {}  # slug -> display name


class ReExecutionEntry(BaseModel):
    """A child task result created by re-execution."""

    task_id: str
    task_name: str
    qid: str
    status: str
    start_at: datetime | None = None


class TaskResultResponse(BaseModel):
    """Response model for task result by task_id.

    Attributes
    ----------
        task_id (str): The task ID.
        task_name (str): The name of the task.
        qid (str): The qubit or coupling ID.
        status (str): The task status.
        execution_id (str): The execution ID.
        user_id (str | None): Internal ID of the user who executed the task.
        username (str): Username snapshot of the user who executed the task.
        figure_path (list[str]): List of figure paths.
        json_figure_path (list[str]): List of JSON figure paths.
        raw_data_path (list[str]): List of raw data artifact paths.
        input_parameters (dict): Input parameters.
        output_parameters (dict): Output parameters.
        start_at (datetime | None): Start time.
        end_at (datetime | None): End time.
        elapsed_time (timedelta | None): Elapsed time.
        source_task_id (str | None): Parent task ID this was re-executed from.
        re_executions (list[ReExecutionEntry]): Child task results from re-executions.

    """

    task_id: str
    task_name: str
    qid: str
    chip_id: str = ""
    status: str
    execution_id: str
    flow_name: str = ""
    user_id: str | None = None
    username: str = ""
    figure_path: list[str]
    json_figure_path: list[str]
    raw_data_path: list[str]
    input_parameters: dict[str, TaskResultInputParameter]
    output_parameters: dict[str, TaskResultOutputParameter]
    output_parameter_names: list[str] = Field(default_factory=list)
    run_parameters: dict[str, Any] = {}
    invocation: TaskInvocation | None = Field(
        default=None,
        description="Planned step and call this result executed; null for older results.",
    )
    note: dict[str, Any] = {}
    tags: list[str] = []
    message: str = ""
    stack_trace: str = ""
    warnings: list[TaskWarning] = Field(
        default_factory=list,
        description="Borderline quality warnings the task reported; empty for clean or older results.",
    )
    source_task_id: str | None = None
    re_executions: list[ReExecutionEntry] = []
    reanalyzable: bool = Field(
        default=False,
        description=(
            "Whether the backend this result was measured on can re-analyze it "
            "(previews under /reanalysis)"
        ),
    )
    start_at: datetime | None = None
    end_at: datetime | None = None
    elapsed_time: ElapsedTime = None

    model_config = ConfigDict(from_attributes=True)
