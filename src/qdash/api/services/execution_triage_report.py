"""What a finished execution diagnosis keeps of the Agent's answer, and the tasks it cites.

The opening asks for a ``## Triage Summary`` table followed by ``## Detailed Findings``. The
report kept is everything from the first of those headings on, so the explanation is never
dropped; the Agent's working notes before it are left in the chat. The evidence tasks are the
execution's task results the structured report's findings cite (when the Agent submitted one
with ``qdash_submit_triage_report``), then those the summary cites by ID, then the flagged ones, so
the UI can link each one and preview its figures.

Models sometimes put invisible Unicode format characters (category ``Cf``, such as U+200C) in a
link destination, which turns a root-relative ``/task-results/...`` into a broken relative URL.
The kept report drops them from link destinations (see ``markdown_link_destinations``); code and
prose are stored as written.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from qdash.api.services.markdown_link_destinations import sanitize_link_destinations
from qdash.api.services.triage_structured_report import finding_task_ids
from qdash.datamodel.execution_triage import ExecutionTriageEvidenceTask
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.datamodel.triage_report import TriageFinding
    from qdash.repository.execution_triage import ExecutionTriageRecord

REPORT_LIMIT = 16_000
MAX_EVIDENCE_TASKS = 12
_REPORT_HEADING = re.compile(
    r"^#{1,6}\s*(?:triage summary|detailed findings)\b", re.IGNORECASE | re.MULTILINE
)


def execution_triage_summary(answer: str) -> str:
    """The answer's report, from its Triage Summary or Detailed Findings on, else the answer.

    Link destinations lose any invisible format characters; code and prose are kept as written.
    """
    match = _REPORT_HEADING.search(answer)
    report = sanitize_link_destinations((answer[match.start() :] if match else answer).strip())
    if len(report) > REPORT_LIMIT:
        report = report[:REPORT_LIMIT].rstrip() + "\n\n[... clipped]"
    return report


def _first_citation(task_id: str, text: str) -> int | None:
    # Bounded by anything but an ID character, so one ID never matches inside a longer one.
    match = re.search(rf"(?<![\w-]){re.escape(task_id)}(?![\w-])", text)
    return match.start() if match else None


def evidence_tasks(
    doc: ExecutionTriageRecord,
    summary: str | None,
    findings: Sequence[TriageFinding] = (),
) -> list[ExecutionTriageEvidenceTask]:
    """The execution's task results the findings cite, then those the report cites, then the
    flagged ones.

    The findings' task IDs come first, in finding order (each finding's primary task, then its
    other evidence); the report's follow in citation order. Only task results of the
    diagnosed execution are kept, each once, at most ``MAX_EVIDENCE_TASKS``.
    """
    results = MongoTaskResultHistoryRepository().find(
        {
            "project_id": doc.project_id,
            "chip_id": doc.chip_id,
            "execution_id": doc.execution_id,
        }
    )
    by_id = {result.task_id: result for result in results}
    text = summary or ""
    cited = sorted(
        (position, task_id)
        for task_id in by_id
        if (position := _first_citation(task_id, text)) is not None
    )
    ordered = [task_id for task_id in finding_task_ids(findings) if task_id in by_id]
    ordered += [task_id for _, task_id in cited if task_id not in ordered]
    ordered += [
        task_id for task_id in doc.flagged_task_ids if task_id in by_id and task_id not in ordered
    ]
    return [
        ExecutionTriageEvidenceTask(
            task_id=task_id,
            task_name=by_id[task_id].name,
            qid=by_id[task_id].qid,
            status=by_id[task_id].status,
            figure_path=list(by_id[task_id].figure_path),
        )
        for task_id in ordered[:MAX_EVIDENCE_TASKS]
    ]


__all__ = [
    "MAX_EVIDENCE_TASKS",
    "REPORT_LIMIT",
    "evidence_tasks",
    "execution_triage_summary",
]
