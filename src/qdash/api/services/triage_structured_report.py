"""The structured report a triage's Agent submitted, as a triage accepts and keeps it.

An Agent that calls ``qdash_submit_triage_report`` hands over one finding per flagged qubit or
coupling (see :mod:`qdash.datamodel.triage_report`). The tool validates the report already;
:func:`accepted_triage_report` is the one backend acceptance rule, used by the turn's tool
trace and again by the services whatever runner produced the report. It redacts credentials
first, then checks every write rule (:func:`validate_triage_report`), including that a read-only
triage, which ran no retry, cannot report ``resolved_by_retry``. A refused or missing report
leaves the triage with its prose summary alone.

Prose the Agent wrote is always kept as written, whatever its headings, since it may hold
observations the report does not. Only when its answer is blank does :func:`findings_markdown`
render the report as the ``## Triage Summary`` table and ``## Detailed Findings`` sections
legacy readers expect, so ``summary`` is never left empty.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

from qdash.api.services.triage_tool_trace import sanitize
from qdash.datamodel.triage_report import (
    TriageActionKind,
    TriageReport,
    TriageReportRejectedError,
    validate_triage_report,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.datamodel.triage_report import TriageFinding, TriageProposedAction

logger = logging.getLogger("uvicorn.app")

# A task ID linked in the rendered summary; anything else is shown as code, never as a link.
# \Z, not $: a $ would also match before a trailing newline, linking "cr-46\n".
_LINKABLE_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*\Z")
# Longest refusal reason logged; a validation error can list many fields.
_REASON_CHARS = 500


def accepted_triage_report(
    value: Any,
    *,
    secrets: Iterable[str] = (),
    read_only: bool,
    label: str,
) -> TriageReport | None:
    """The submitted report as the triage keeps it, or None to keep the prose summary alone.

    Credentials in it (``secrets``, secret-named keys, and credentials written inside text)
    are redacted before it is checked. ``read_only`` is a triage that runs no retry. ``label``
    names the triage in the warning logged for a refused report. Pass a report on with
    ``submitted_triage_report``, so a later check measures what was submitted.
    """
    if value is None:
        return None
    try:
        submitted = validate_triage_report(sanitize(value, secrets), read_only=read_only)
    except TriageReportRejectedError as err:
        logger.warning("%s: refused a submitted triage report: %s", label, str(err)[:_REASON_CHARS])
        return None
    # Built from the fields the submission set, so submitted_triage_report gives back exactly
    # what was checked here, and checking it again never measures filled-in defaults.
    return TriageReport.model_validate(submitted.model_dump(mode="json", exclude_unset=True))


def finding_task_ids(findings: Sequence[TriageFinding]) -> list[str]:
    """The task results the findings cite, each once.

    Per finding: its primary task result, the other evidence, then the result its proposed
    action would reanalyze.
    """
    ordered: list[str] = []
    for finding in findings:
        action_task = finding.proposed_action.task_id if finding.proposed_action else None
        for task_id in (finding.primary_task_id, *finding.evidence_task_ids, action_task):
            if task_id is not None and task_id != "" and task_id not in ordered:
                ordered.append(task_id)
    return ordered


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _task_link(task_id: str) -> str:
    if _LINKABLE_TASK_ID.match(task_id):
        return f"[{task_id}](/task-results/{task_id})"
    return f"`{_cell(task_id)}`"


def _subject_heading(finding: TriageFinding) -> str:
    kind = finding.subject.kind
    return f"{kind[:1].upper()}{kind[1:]} {finding.subject.id}"


def _blank(value: str | None) -> bool:
    return value is None or value.strip() == ""


def _action_target(finding: TriageFinding, action: TriageProposedAction) -> str | None:
    """What a proposed action acts on: the task result it reanalyzes, or the task it runs."""
    if action.kind == TriageActionKind.REANALYZE_RESULT:
        task_id = action.task_id if not _blank(action.task_id) else finding.primary_task_id
        return None if task_id is None or _blank(task_id) else _task_link(task_id)
    if not _blank(action.task_name):
        return f"`{action.task_name}`"
    # A kind this version does not know: name whatever it carries.
    if action.kind != TriageActionKind.RUN_TASK and action.task_id is not None:
        return None if _blank(action.task_id) else _task_link(action.task_id)
    return None


def findings_markdown(report: TriageReport) -> str:
    """The report as a ``## Triage Summary`` table followed by ``## Detailed Findings``.

    The first column stays ``Qubit``, as in a summary the Agent writes, and holds a coupling's
    ID too.
    """
    lines = [
        "## Triage Summary",
        "",
        "| Qubit | Cause | Status | Confidence | Evidence | Next step |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for finding in report.findings:
        evidence = _cell(finding.summary)
        if finding.primary_task_id is not None and finding.primary_task_id != "":
            evidence = f"{evidence} ({_task_link(finding.primary_task_id)})"
        lines.append(
            f"| {_cell(finding.subject.id)} | {_cell(finding.cause)} | {_cell(finding.status)} "
            f"| {_cell(finding.confidence)} | {evidence} | {_cell(finding.next_step)} |"
        )
    if report.overall_summary is not None and report.overall_summary.strip() != "":
        lines += ["", report.overall_summary.strip()]
    if report.findings:
        lines += ["", "## Detailed Findings"]
    for finding in report.findings:
        lines += ["", f"### {_subject_heading(finding)}", ""]
        lines.append(f"- **Summary**: {finding.summary}")
        lines.append(f"- **Evidence**: {finding.evidence}")
        task_ids = finding_task_ids([finding])
        if task_ids:
            lines.append(f"- **Task results**: {', '.join(_task_link(t) for t in task_ids)}")
        if finding.evidence_gaps:
            lines.append(f"- **Evidence gaps**: {'; '.join(finding.evidence_gaps)}")
        action = finding.proposed_action
        if action is not None:
            target = _action_target(finding, action)
            on = f" {target}" if target is not None else ""
            lines.append(f"- **Proposed action**: `{action.kind}`{on}: {action.rationale}")
            if action.parameters:
                parameters = json.dumps(action.parameters, ensure_ascii=False, sort_keys=True)
                lines.append(f"- **Parameters**: `{parameters.replace('`', '')}`")
        lines.append(f"- **Next step**: {finding.next_step}")
    return "\n".join(lines)


__all__ = ["accepted_triage_report", "finding_task_ids", "findings_markdown"]
