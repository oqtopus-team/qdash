"""What one evaluation of a result says, and whether it can ground an update."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypedDict

from qdash.api.services.agent.agent_parameter_update.authority import (
    PENDING_EVALUATION_STATUSES,
    RELIABLE_FIT,
    SUCCESS_DIAGNOSIS,
    iso,
    utc,
)

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.repository.evaluation import TaskEvaluationRecord

EvaluationProblemKind = Literal["wait", "unusable", "insufficient"]


class EvaluationFacts(TypedDict):
    """The evaluator-reported facts of one evaluation, as frozen into commit evidence."""

    evaluation_id: str
    status: str
    diagnosis_present: bool
    fit_reliability: str | None
    calibration_status: str | None
    fallback_model: bool
    evaluator_model: str | None
    reviewer_disagreed: bool
    completed_at: str | None
    provenance: Literal["evaluator_reported"]


def _answer(section: object, key: str) -> object:
    return section.get(key) if isinstance(section, dict) else None


def evaluation_facts(evaluation: TaskEvaluationRecord) -> EvaluationFacts:
    output = evaluation.output
    diagnosis = output.diagnosis if output is not None else None
    usable = diagnosis if isinstance(diagnosis, dict) and diagnosis else None
    fit_assessment = (
        _answer(usable.get("fit_reliability"), "assessment") if usable is not None else None
    )
    calibration_status = (
        _answer(usable.get("calibration_diagnosis"), "status") if usable is not None else None
    )
    return {
        "evaluation_id": evaluation.evaluation_id,
        "status": str(evaluation.status),
        "diagnosis_present": usable is not None,
        "fit_reliability": str(fit_assessment).strip().lower()[:64] if fit_assessment else None,
        "calibration_status": (
            str(calibration_status).strip().upper()[:64] if calibration_status else None
        ),
        "fallback_model": bool(output.fallback) if output is not None else False,
        # provider/modelId that judged the plot, as the evaluator reported it.
        "evaluator_model": (output.model or None) if output is not None else None,
        "reviewer_disagreed": any(verdict.agree is False for verdict in evaluation.verdicts),
        "completed_at": iso(evaluation.completed_at),
        "provenance": "evaluator_reported",
    }


@dataclass(frozen=True)
class EvaluationProblem:
    """Why an evaluation cannot ground an update.

    ``kind`` is ``wait`` (still running), ``unusable`` (failed, interrupted, cancelled,
    without a diagnosis, negative, or disputed), or ``insufficient`` (completed, but without
    both positive answers an update needs). ``unusable`` and ``insufficient`` both stop the
    session until a person answers; they differ only in the refusal a commit reports.
    """

    kind: EvaluationProblemKind
    detail: str
    at: datetime | None


def evaluation_problem(facts: EvaluationFacts) -> EvaluationProblem | None:
    """Classify one evaluation's facts; None when it supports an update."""
    label = f"Evaluation {facts['evaluation_id']}"
    at = utc(facts["completed_at"])
    status_value = facts["status"]
    if status_value in PENDING_EVALUATION_STATUSES:
        return EvaluationProblem("wait", f"{label} of this result is still {status_value}", at)
    if facts["reviewer_disagreed"]:
        return EvaluationProblem("unusable", f"A reviewer disagreed with {label.lower()}", at)
    if status_value != "completed":
        return EvaluationProblem("unusable", f"{label} ended {status_value}", at)
    if not facts["diagnosis_present"]:
        return EvaluationProblem("unusable", f"{label} completed without a diagnosis", at)
    fit = facts["fit_reliability"]
    diagnosis = facts["calibration_status"]
    if fit is not None and fit != RELIABLE_FIT:
        return EvaluationProblem("unusable", f"{label} judged the fit {fit}", at)
    if diagnosis is not None and diagnosis != SUCCESS_DIAGNOSIS:
        return EvaluationProblem("unusable", f"{label} reported {diagnosis}", at)
    if fit is None or diagnosis is None:
        missing = " and ".join(
            name
            for name, value in (("fit_reliability", fit), ("calibration_diagnosis", diagnosis))
            if value is None
        )
        return EvaluationProblem(
            "insufficient", f"{label} has no {missing} answer, so it does not support an update", at
        )
    return None


def evaluation_recorded_at(evaluation: TaskEvaluationRecord) -> datetime | None:
    """The latest time anything about ``evaluation`` changed, or None when unprovable.

    A settled evaluation records ``completed_at`` when its status and diagnosis are written,
    and every reviewer verdict records ``updated_at``. The time is unprovable, and None, when
    a settled evaluation has no ``completed_at`` or when any extant reviewer verdict (current,
    per reviewer, or history) has no ``updated_at``: that verdict may have been written after
    every known time, so no answer can be shown to come after it. An absent verdict is fine.
    """
    completed = utc(evaluation.completed_at)
    if completed is None and str(evaluation.status) not in PENDING_EVALUATION_STATUSES:
        return None
    verdicts = [
        *evaluation.verdicts,
        *evaluation.verdict_history,
        *([evaluation.verdict] if evaluation.verdict is not None else []),
    ]
    verdict_stamps = [utc(item.updated_at) for item in verdicts]
    if any(stamp is None for stamp in verdict_stamps):
        return None
    stamps = [
        stamp
        for stamp in (
            completed,
            utc(evaluation.started_at),
            utc(evaluation.requested_at),
            *verdict_stamps,
        )
        if stamp is not None
    ]
    return max(stamps) if stamps else None
