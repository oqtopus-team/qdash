"""Conversions from runtime evaluation records and stored documents to API models."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from qdash.agent.config import load_agent_config
from qdash.api.schemas.evaluation import EvaluationItem, EvaluationRunSummary
from qdash.datamodel.evaluation import (
    EvaluationCallModel,
    EvaluationExampleModel,
    EvaluationFigureModel,
    EvaluationInputModel,
    EvaluationOutputModel,
    EvaluationPlannerModel,
    EvaluatorModel,
)

if TYPE_CHECKING:
    from qdash.api.services.evaluation.models import EvaluationRecord
    from qdash.dbmodel.evaluation import EvaluationDocument
    from qdash.dbmodel.evaluation_run import EvaluationRunDocument

logger = logging.getLogger(__name__)

TaskFigures = dict[str, tuple[list[str], list[str]]]
"""Figure and JSON figure paths of task results, keyed by task ID."""


def _success(doc: EvaluationDocument) -> bool:
    diagnosis = doc.output.diagnosis if doc.output else None
    return isinstance(diagnosis, dict) and diagnosis.get("success") is True


def to_item(doc: EvaluationDocument, figures: TaskFigures | None = None) -> EvaluationItem:
    """The API view of one evaluation, with the figures of its task result."""
    figure_path, json_figure_path = (figures or {}).get(doc.task_id, ([], []))
    return EvaluationItem(
        evaluation_id=doc.evaluation_id,
        run_id=doc.run_id,
        task_id=doc.task_id,
        task_name=doc.task_name,
        qid=doc.qid,
        execution_id=doc.execution_id,
        figure_path=figure_path,
        json_figure_path=json_figure_path,
        status=doc.status,
        requested_at=doc.requested_at,
        started_at=doc.started_at,
        completed_at=doc.completed_at,
        error=doc.error,
        input=doc.input,
        output=doc.output,
        evaluator=doc.evaluator,
        planner=doc.planner,
        verdict=doc.verdict,
        verdicts=doc.verdicts,
        verdict_history=doc.verdict_history,
    )


def run_summary(
    run: EvaluationRunDocument, evaluations: list[EvaluationDocument]
) -> EvaluationRunSummary:
    """The run with counts derived from its evaluations."""
    completed = [doc for doc in evaluations if doc.status == "completed"]
    models = sorted({doc.output.model or "" for doc in completed if doc.output} - {""})
    evaluators_by_identity = {
        (
            doc.evaluator.name,
            doc.evaluator.version,
            doc.evaluator.source,
            doc.evaluator.commit,
        ): doc.evaluator
        for doc in completed
        if doc.evaluator
    }
    evaluators = list(evaluators_by_identity.values())
    return EvaluationRunSummary(
        run_id=run.run_id,
        chip_id=run.chip_id,
        task_name=run.task_name,
        entity_type=run.entity_type,
        date=run.date,
        question=run.question,
        knowledge_draft_id=run.knowledge_draft_id,
        knowledge_draft_name=run.knowledge_draft_name,
        trigger=run.trigger,
        mode=run.mode,
        with_examples=run.with_examples,
        planner_model=run.planner_model,
        evaluation_model=run.evaluation_model,
        requested_by=run.requested_by,
        requested_at=run.requested_at,
        completed_at=run.completed_at,
        status=run.status,
        total=run.total,
        completed_count=run.completed_count,
        failed_count=run.failed_count,
        interrupted_count=sum(1 for doc in evaluations if doc.status == "interrupted"),
        cancelled_count=sum(1 for doc in evaluations if doc.status == "cancelled"),
        pending_count=sum(1 for doc in evaluations if doc.status in {"pending", "running"}),
        parsed_count=sum(1 for doc in completed if doc.output and doc.output.parsed),
        complete_count=sum(1 for doc in completed if doc.output and doc.output.complete),
        elapsed_ms=(
            int((run.completed_at - run.requested_at).total_seconds() * 1000)
            if run.completed_at
            else None
        ),
        duration_ms_total=sum(doc.output.duration_ms for doc in completed if doc.output),
        success_count=sum(1 for doc in completed if _success(doc)),
        agree_count=sum(1 for doc in evaluations if doc.verdict and doc.verdict.agree is True),
        disagree_count=sum(1 for doc in evaluations if doc.verdict and doc.verdict.agree is False),
        reference_used_count=sum(1 for doc in completed if doc.input and doc.input.reference_used),
        examples_used_count=sum(
            1 for doc in completed if doc.input and doc.input.examples_used > 0
        ),
        model=models[0] if len(models) == 1 else None,
        models=models,
        evaluator=evaluators[0] if len(evaluators) == 1 else None,
        evaluators=evaluators,
    )


def input_from_record(
    record: EvaluationRecord,
    question: str | None,
    *,
    reference_requested: bool = True,
    examples_requested: bool = False,
) -> EvaluationInputModel:
    """What the evaluator was given: context, prompts, knowledge, figures and examples."""
    knowledge = record.get("knowledge") or {}
    evaluation = record.get("evaluation") or {}
    examples = [
        EvaluationExampleModel(
            id=str(example.get("id") or ""),
            title=str(example.get("title") or ""),
            outcome=str(example.get("outcome") or ""),
            status=str(example.get("status") or ""),
            figures=figures_from(example.get("figures")),
        )
        for example in record.get("examples") or []
        if isinstance(example, dict)
    ]
    return EvaluationInputModel(
        context=str(record.get("context") or ""),
        prompt=evaluation.get("prompt"),
        system_prompt=evaluation.get("system_prompt"),
        question=question,
        knowledge_chars=knowledge.get("chars"),
        knowledge_sha256=knowledge.get("sha256"),
        reference_requested=reference_requested,
        reference_used=bool(knowledge.get("sha256")),
        examples_requested=examples_requested,
        examples_used=len(examples),
        figures=figures_from(record.get("figures")),
        examples=examples,
    )


def figures_from(value: object) -> list[EvaluationFigureModel]:
    """The figure metadata of a record, without the image bytes."""
    if not isinstance(value, list):
        return []
    return [
        EvaluationFigureModel(
            sha256=str(figure.get("sha256", "")),
            mime_type=str(figure.get("mime_type", "")),
            bytes=int(figure.get("bytes", 0)),
            path=figure.get("path") or None,
        )
        for figure in value
        if isinstance(figure, dict)
    ]


def context_window(model: object) -> int | None:
    """The configured context window (`num_ctx`) of the `provider/name` that judged."""
    if not isinstance(model, str) or not model:
        return None
    try:
        config = load_agent_config()
    except Exception:
        logger.warning("agent config unavailable; context window of %s unknown", model)
        return None
    for candidate in [*config.evaluation_models, *config.chat_models, config.model]:
        if f"{candidate.provider}/{candidate.name}" == model:
            return candidate.num_ctx
    return None


def output_from_record(record: EvaluationRecord) -> EvaluationOutputModel:
    """What the evaluator returned: diagnosis, answers, calls, timing and usage."""
    evaluation = record.get("evaluation") or {}
    diagnosis = evaluation.get("diagnosis")
    parsed = isinstance(diagnosis, dict)
    return EvaluationOutputModel(
        model=evaluation.get("model"),
        fallback=evaluation.get("fallback") is True,
        diagnosis=diagnosis if parsed else None,
        raw=evaluation.get("raw"),
        answers=answers_from(evaluation.get("answers")),
        questions=[key for key in evaluation.get("questions") or [] if isinstance(key, str)],
        parsed=parsed,
        attempts=evaluation.get("attempts")
        if isinstance(evaluation.get("attempts"), int)
        else None,
        structured=evaluation.get("structured")
        if isinstance(evaluation.get("structured"), bool)
        else None,
        stop_reason=evaluation.get("stop_reason")
        if isinstance(evaluation.get("stop_reason"), str)
        else None,
        calls=calls_from(evaluation.get("calls")),
        duration_ms=int(evaluation.get("duration_ms") or 0),
        usage=evaluation.get("usage") if isinstance(evaluation.get("usage"), dict) else None,
        # Kept with the record: a later change to the config does not rewrite it.
        context_window=context_window(evaluation.get("model")),
    )


def answers_from(value: object) -> dict[str, str] | None:
    """The non-blank answers per question key, or None when there are none."""
    if not isinstance(value, dict):
        return None
    answers: dict[str, str] = {
        str(key): text for key, text in value.items() if isinstance(text, str) and text.strip()
    }
    return answers or None


def calls_from(value: object) -> list[EvaluationCallModel]:
    """The model calls the evaluator made, skipping entries without a stop reason."""
    calls: list[EvaluationCallModel] = []
    for call in value if isinstance(value, list) else []:
        if not isinstance(call, dict) or not isinstance(call.get("stop_reason"), str):
            continue
        calls.append(
            EvaluationCallModel(
                question=call.get("question") if isinstance(call.get("question"), str) else None,
                duration_ms=int(call.get("duration_ms") or 0),
                stop_reason=call["stop_reason"],
                structured=call.get("structured") is True,
                input_tokens=(
                    call.get("input_tokens") if isinstance(call.get("input_tokens"), int) else None
                ),
                output_tokens=(
                    call.get("output_tokens")
                    if isinstance(call.get("output_tokens"), int)
                    else None
                ),
                missing_keys=[
                    key for key in call.get("missing_keys") or [] if isinstance(key, str)
                ],
            )
        )
    return calls


def planner_from_record(record: EvaluationRecord) -> EvaluationPlannerModel | None:
    """The planner that drove the evaluation, when the record names one."""
    planner = record.get("planner")
    if not isinstance(planner, dict) or not planner.get("model"):
        return None
    return EvaluationPlannerModel(
        model=str(planner["model"]),
        answer=str(planner.get("answer") or ""),
        tool_calls=[str(name) for name in planner.get("tool_calls") or []],
        duration_ms=int(planner.get("duration_ms") or 0),
    )


def evaluator_from_record(record: EvaluationRecord) -> EvaluatorModel | None:
    """The evaluator package that judged, when the record names one."""
    evaluator = record.get("evaluator")
    if not isinstance(evaluator, dict) or not evaluator.get("name"):
        return None
    return EvaluatorModel(
        name=str(evaluator["name"]),
        version=str(evaluator.get("version") or "unknown"),
        source=str(evaluator.get("source") or "package"),
        commit=evaluator.get("commit"),
    )
