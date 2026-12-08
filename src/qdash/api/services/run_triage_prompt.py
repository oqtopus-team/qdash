"""The opening message of a post-run triage chat.

Built from the gate's flags and the run's record only, never from a client: the model sees
which task results QDash flagged, per qubit in the order they ran, the order in which to
handle them, and what the mode lets it do. It carries identifiers, never credentials.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import HTTPException

from qdash.datamodel.run_triage import RunTriageMode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.api.services.run_triage_gate import TriageGateResult
    from qdash.datamodel.run_triage import RunTriageConfig
    from qdash.dbmodel.run import RunDocument

logger = logging.getLogger(__name__)

# Qubits listed in full; the rest are named so the model can look them up.
MAX_LISTED_QIDS = 24

TRIAGE_CHAT_MESSAGE = "Triage the flagged tasks of run {run}"
EXECUTION_TRIAGE_CHAT_MESSAGE = "Diagnose the flagged tasks of execution {execution}"

# Catalog provider names the agent runtime knows by another id (models-config.ts).
_PROVIDER_ALIASES = {"bedrock": "amazon-bedrock"}


@dataclass(frozen=True)
class ExecutionTriageSubject:
    """What an execution diagnosis opening names of the execution and its scope."""

    execution_id: str
    execution_name: str
    chip_id: str
    status: str
    qid: str | None = None
    task_id: str | None = None


_PRIORITY = """\
## How to triage

Handle each qubit's cascade from its first flag; a later failure is often caused by an \
earlier borderline result of the same qubit. In this order:

1. **Gather the Execution Tree**: start with `qdash_build_execution_triage_context` for each \
execution listed above (pass `qid` to focus on one qubit). One call returns each flagged \
qubit's upstream tasks, its MUX siblings with their statuses and the resonator candidates no \
mapped sibling claimed, the downstream tasks that were skipped or failed, its provenance \
history on this run's chip only, the cooldown wiring, and figure handles for the flagged task \
and its upstream MUX tasks.
2. **Code bugs** (`TASK_FAILED_CODE_EXCEPTION`, marked do-not-retry): read the error and \
the source it points to, and report the bug. Never retry it.
3. **Visual check**: fetch the figure handles of each flagged result and of its upstream MUX \
task (`qdash_build_qcal_evidence` or `qdash_get_task_figures`) and evaluate them with \
`qcal_evaluate` using `use_examples: false` before spending hardware time.{evaluation_model} \
Fetch each figure once: to evaluate a figure already in the conversation, pass its `task_id` \
(and `figure_index`, for example `0` for the marked plot) to `qcal_evaluate` instead of calling \
`qdash_get_task_figures` again.{task_guidance}
4. **A qubit without a response** (a failed resonator-qubit mapping or spectroscopy while \
its MUX siblings respond): separate the causes in this order before calling it `DEAD`.
   1. Resonator punch-out: does the upstream resonator spectroscopy figure show a \
resonator of this qubit shifting with power? A punch-out means a live qubit couples to it; look \
for the cause in steps 2 to 4. A clear vertical bare resonator with no punch-out, while the MUX \
siblings punch out, is direct evidence of a dead or uncoupled qubit. No resonator signal, or no \
punch-out for any resonator of the MUX, means the readout basis or the shared readout chain is \
missing, not the qubit.
   2. Mapping crosstalk or control line: is a resonator candidate that punched out left \
unclaimed, or does a sibling respond on it only when driven? That points to drive crosstalk, a swapped or broken \
control line, or a wiring anomaly, not a dead qubit.
   3. Chip-scoped provenance history: did this qubit respond on this chip before, near the \
unclaimed candidate? Never use another chip's history of the same qid.
   4. Multiplexed or single pair: when the mapping read candidates together, compare a \
single-pair measurement of the qubit and the unclaimed candidate (propose it when retries are \
not allowed). A response in the single pair only is a multiplexing effect.
   5. Only then classify it. `NEEDS_HUMAN` takes precedence over `DEAD` when no resonator is \
visible for this qubit, the whole MUX has no resonator signal or punch-out (a missing readout \
basis or a shared readout failure), an unclaimed resonator for it punches out, or the evidence \
points to wiring or conflicts. Otherwise, with a resonator visible for it and the MUX siblings \
punching out, `DEAD` needs no punch-out on that resonator, plus either: a clear vertical bare \
resonator and no mapping response on that column, unless available chip-scoped history shows \
an earlier live response (this path applies even when that resonator stays an unclaimed \
candidate, provenance is disabled, or no single-pair check ran); or no unclaimed candidate, no \
earlier response on this chip, and no single-pair response. Use `RECOVERED`, `REANALYZED`, or \
`CODE_BUG` where they fit.
5. **Offline reanalysis**: when the figure shows a real feature the fit missed, call \
`qdash_reanalyze_qubit_spectroscopy` or `qdash_reanalyze_resonator_spectroscopy` with the \
result's task ID (use `frequencyMin`/`frequencyMax` to exclude an edge or a spur). This \
costs no hardware time.
6. {retry}
7. **Classify** every flagged qubit as exactly one of `RECOVERED`, `REANALYZED`, `DEAD`, \
`CODE_BUG`, or `NEEDS_HUMAN`."""

_TASK_GUIDANCE_POINTER = (
    " For a flagged task listed under **Task-specific evaluation guidance**, follow its guidance."
)

_RETRY_TRIAGE_ONLY = (
    "**No retries**: this triage is read-only. Do not run tasks, pipelines, or flows on "
    "hardware; propose the retry you would run instead."
)

_RETRY_AUTO_RECOVER = (
    "**Bounded retry**: only for qubits listed as recoverable, only through agent session "
    "`{agent_session}`, at most {per_qubit} per qubit and {total} in total. Retry only after "
    "the evidence supports a changed setting, and never retry a code bug."
)

_RETRY_NO_SESSION = (
    "**No retries**: no qubit of this run is recoverable by a retry, so no agent session "
    "was opened. Propose what a person should check instead."
)

_SUMMARY = """\
## Finish with a Triage Summary

End your answer with a `## Triage Summary` section holding one markdown table with the \
columns `Qubit | Classification | Evidence | Next step`, one row per flagged qubit, and \
nothing after the table. Keep each cell to one short sentence; cite task IDs, not figures."""


_PROVENANCE_OFF = """\
## Provenance is off for this diagnosis

This diagnosis is compared with one that reads provenance, so it must not read any:

- Pass `includeProvenance: false` to `qdash_build_execution_triage_context`; its provenance \
part then reports `not_applicable`.
- Do not call provenance, parameter-history, or lineage tools: no `qdash_query` action \
`provenance_history`, `provenance_changes`, `provenance_lineage`, \
`provenance_activity_lineage`, `provenance_impact`, `provenance_stats`, `qubit_history`, or `coupling_history`, and no \
`qdash_get_provenance_stats`.
- Diagnose solely from this execution's task results, its Execution Tree, the cooldown wiring, \
and the figures. Skip the chip-scoped provenance history step below, and under **History** \
in the report write that provenance was not consulted for this diagnosis."""


_PROVENANCE_ON = """\
## Follow the input lineage of each failed task

Provenance is on, so each flagged qubit's `provenance.input_lineage` traces the exact input \
parameters each flagged task consumed back to the upstream producer `task_id`s that generated \
them, including producers of earlier executions (`same_execution: false`), with each \
producer's status:

- Start from those inputs: a value that drifted, or a producer that failed or ran in an \
earlier execution, is the first suspect for the failure.
- Inspect a suspect producer through its `task_id` (`qdash_query` action `task_result`, its \
figures, or `provenance_activity_lineage` to go further upstream), and link it as \
`[<task_name> (<task_id>)](/task-results/<task_id>)`.
- Do not dig into unrelated past executions outside the input lineage.
- An entry with status `not_applicable` has no recorded provenance (for example a task run \
before provenance was recorded); report it as missing and do not fill it in."""


_SHORTEST_PATH = """\
## Take the shortest path

When `qdash_build_execution_triage_context` and `qcal_evaluate` on this execution's figures \
already give enough evidence for a qubit's classification, conclude from them. Do not make \
extra tool calls to inspect older executions or past task results for that qubit."""

_EXECUTION_REPORT = """\
## Finish with a diagnosis report

End your answer with these two sections, in this order, and nothing after them:

1. `## Triage Summary`: one markdown table with the columns \
`Qubit | Classification | Evidence | Next step`, one row per flagged qubit. Keep each cell to \
one short sentence and cite task IDs.
2. `## Detailed Findings`: one `### Qubit <qid>` subsection per flagged qubit that explains:
   - **What failed and why**: the flagged task and the key upstream tasks, each cited by its \
full task ID.
   - **What the figures show**: for example a resonator punch-out or only a vertical bare \
resonator, mapping scores or crosstalk, and how the qubit compares with its MUX siblings.
   - **History**: the qubit's provenance history on this chip.
   - **Why this classification**: the evidence that rules out the other classifications.
   - **Next steps**: the concrete checks or retries you propose.

Cite every task result by its full task ID so the report can link it.

### Links in the report

The report is shown in QDash, which opens these relative Markdown links:

- A task result: `[<task_name> (<task_id>)](/task-results/<task_id>)`, or \
`[<task_id>](/task-results/<task_id>)` in a table cell.
- An execution: `[<execution_id>](/execution/{chip_id}/<execution_id>)`.
- Task knowledge (`task.md`): whenever a finding or classification relies on a rule, \
criterion, failure mode, or labeled example of a task's knowledge, link it: \
`/knowledge/<TaskName>#<heading-slug>` for a section, where the slug is the heading in \
lowercase with spaces as hyphens and punctuation dropped (`## Failure Modes` is \
`#failure-modes`); `/knowledge/<TaskName>#example-<example_id>` for a labeled example; \
`/knowledge/<TaskName>` when no section applies.

Write each link without spaces inside its parentheses: \
`[label](/task-results/<task_id>)`, never `[label]( /task-results/<task_id>)`.

Use only task IDs, execution IDs, task names, headings, and example IDs you read in a tool \
result or the task knowledge; never invent one, and leave a link out rather than guess it."""


def triage_chat_message(run: RunDocument) -> str:
    """The short message the chat shows as the user's; the opening carries the detail."""
    return TRIAGE_CHAT_MESSAGE.format(run=run.run_name or run.run_id)


def build_triage_opening(
    *,
    run: RunDocument,
    gate: TriageGateResult,
    config: RunTriageConfig,
    agent_session_id: str | None,
    language_instruction: str,
    task_guidance: Mapping[str, str] | None = None,
) -> str:
    """The first message of the triage chat, from the gate's result and the run's record.

    ``task_guidance`` maps task names to their ``TaskDocumentation.evaluation_guidance``;
    unset, it is read from the task catalog of the default backend.
    """
    sections: list[str] = [
        "# Post-run triage",
        "",
        language_instruction,
        "",
        "## Run",
        "",
        f"- Run: `{run.run_id}` ({run.run_name or 'unnamed'})",
        f"- Chip: `{run.chip_id}`",
        f"- Calibration session: `{run.calibration_session_id or 'none'}`",
        f"- Flow run end: {_end_of(run)}",
        f"- Mode: `{config.mode.value}`",
        f"- Flagged: {gate.flagged_count} task results on {len(gate.flagged_qids)} qubits",
        f"- Executions with flags: {_executions_of(gate)}",
        "",
    ]
    sections += flagged_sections(gate, recoverable=set(gate.recoverable_qids))
    guidance = task_guidance_section(gate, task_guidance)
    sections += guidance

    if config.mode == RunTriageMode.AUTO_RECOVER and agent_session_id is not None:
        retry = _RETRY_AUTO_RECOVER.format(
            agent_session=agent_session_id,
            per_qubit=_times(config.max_retries_per_qubit),
            total=_times(config.max_total_retries),
        )
    elif config.mode == RunTriageMode.AUTO_RECOVER:
        retry = _RETRY_NO_SESSION
    else:
        retry = _RETRY_TRIAGE_ONLY
    sections += [
        _PRIORITY.format(
            retry=retry, evaluation_model="", task_guidance=_guidance_pointer(guidance)
        ),
        "",
        _SUMMARY,
    ]
    return "\n".join(sections)


def flagged_sections(gate: TriageGateResult, *, recoverable: set[str]) -> list[str]:
    """The gate's flags as markdown, one section per qubit in the order its tasks ran."""
    sections = ["## Flagged tasks, per qubit in the order they ran", ""]
    for cascade in gate.cascades[:MAX_LISTED_QIDS]:
        marker = "recoverable" if cascade.qid in recoverable else "do not retry"
        sections.append(f"### Qubit `{cascade.qid}` ({marker})")
        sections.append("")
        for index, flag in enumerate(cascade.flags, start=1):
            suffix = " [do_not_retry]" if flag.do_not_retry else ""
            reason = (
                f"{flag.reason.value} ({flag.warning_code})"
                if flag.warning_code is not None
                else flag.reason.value
            )
            execution = f", execution `{flag.execution_id}`" if flag.execution_id else ""
            sections.append(
                f"{index}. `{reason}` {flag.task_name} "
                f"(task ID `{flag.task_id}`{execution}): {flag.detail}{suffix}"
            )
        sections.append("")
    hidden = gate.cascades[MAX_LISTED_QIDS:]
    if hidden:
        names = ", ".join(f"`{cascade.qid}`" for cascade in hidden)
        sections += [f"Also flagged (look them up by run): {names}.", ""]
    return sections


def task_guidance_section(
    gate: TriageGateResult, task_guidance: Mapping[str, str] | None = None
) -> list[str]:
    """The evaluation guidance of the flagged tasks, in the order the tasks are first flagged.

    Tasks without guidance are left out, and nothing is rendered when none has any.
    ``task_guidance`` defaults to the task catalog's ``evaluation_guidance`` values.
    """
    guidance = catalog_evaluation_guidance() if task_guidance is None else task_guidance
    lines: list[str] = []
    seen: set[str] = set()
    for flag in gate.flags:
        if flag.task_name in seen:
            continue
        seen.add(flag.task_name)
        text = " ".join(guidance.get(flag.task_name, "").split())
        if text:
            lines.append(f"- `{flag.task_name}`: {text}")
    if not lines:
        return []
    return ["## Task-specific evaluation guidance", "", *lines, ""]


def catalog_evaluation_guidance() -> dict[str, str]:
    """``TaskDocumentation.evaluation_guidance`` of each default-backend task that has one.

    The catalog is read statically, so no task module is imported. A catalog that cannot
    be read yields no guidance rather than blocking the triage.
    """
    from qdash.api.services.task_file_service import TaskFileService
    from qdash.common.config.backend import get_default_backend

    try:
        tasks = TaskFileService().list_task_info(get_default_backend()).tasks
    except (HTTPException, OSError, ValueError, KeyError) as exc:
        logger.warning("Task evaluation guidance unavailable: %s", exc)
        return {}
    return {
        task.name: task.documentation.evaluation_guidance
        for task in tasks
        if task.documentation is not None and task.documentation.evaluation_guidance
    }


def _guidance_pointer(guidance: list[str]) -> str:
    return _TASK_GUIDANCE_POINTER if guidance else ""


def execution_triage_chat_message(execution_name: str, execution_id: str) -> str:
    """The short message an execution diagnosis chat shows as the user's."""
    return EXECUTION_TRIAGE_CHAT_MESSAGE.format(execution=execution_name or execution_id)


def build_execution_triage_opening(
    *,
    execution: ExecutionTriageSubject,
    gate: TriageGateResult,
    language_instruction: str,
    evaluation_model: str | None = None,
    include_provenance: bool = True,
    task_guidance: Mapping[str, str] | None = None,
) -> str:
    """The first message of a read-only diagnosis of one execution, from the gate's result.

    Always ``triage_only``: the Agent may read, evaluate, and reanalyze offline, and proposes
    the retries it would run instead of running them. ``evaluation_model`` (a configured
    ``provider/name``) is the model the visual check passes to ``qcal_evaluate``; unset, the
    tool falls back to its own default. ``include_provenance`` False has the Agent diagnose
    from the execution alone, reading no chip-scoped parameter history or lineage.
    ``task_guidance`` maps task names to their evaluation guidance, as in
    ``build_triage_opening``.
    """
    scope = []
    if execution.qid is not None:
        scope.append(f"- Scope: qubit `{execution.qid}` only")
    if execution.task_id is not None:
        scope.append(f"- Scope: task result `{execution.task_id}` only")
    sections: list[str] = [
        "# Execution diagnosis",
        "",
        language_instruction,
        "",
        "## Execution",
        "",
        f"- Execution: `{execution.execution_id}` ({execution.execution_name or 'unnamed'})",
        f"- Chip: `{execution.chip_id}`",
        f"- Execution status: {execution.status}",
        *scope,
        f"- Mode: `{RunTriageMode.TRIAGE_ONLY.value}`",
        f"- Provenance: {'on' if include_provenance else 'off'}",
        f"- Flagged: {gate.flagged_count} task results on {len(gate.flagged_qids)} qubits",
        "",
    ]
    sections += flagged_sections(gate, recoverable=set(gate.recoverable_qids))
    guidance = task_guidance_section(gate, task_guidance)
    sections += guidance
    sections += [_PROVENANCE_ON if include_provenance else _PROVENANCE_OFF, ""]
    sections += [
        _PRIORITY.format(
            retry=_RETRY_TRIAGE_ONLY,
            evaluation_model=_evaluation_model_line(evaluation_model),
            task_guidance=_guidance_pointer(guidance),
        ),
        "",
        _SHORTEST_PATH,
        "",
        _EXECUTION_REPORT.format(chip_id=execution.chip_id),
    ]
    return "\n".join(sections)


def _evaluation_model_line(evaluation_model: str | None) -> str:
    """The visual check's instruction to judge with ``evaluation_model``, if one was chosen.

    The runtime names Bedrock models ``amazon-bedrock/<id>`` while the catalog says
    ``bedrock``, so the alias is translated the way the runtime's evaluation runner does.
    """
    if evaluation_model is None or evaluation_model == "":
        return ""
    provider, sep, name = evaluation_model.partition("/")
    spec = f"{_PROVIDER_ALIASES.get(provider, provider)}{sep}{name}"
    return f' Pass model: "{spec}" to qcal_evaluate.'


def _executions_of(gate: TriageGateResult) -> str:
    """The step executions that ran a flagged task, in the order their flags appear."""
    seen: list[str] = []
    for flag in gate.flags:
        if flag.execution_id and flag.execution_id not in seen:
            seen.append(flag.execution_id)
    return ", ".join(f"`{execution_id}`" for execution_id in seen) or "not recorded"


def _end_of(run: RunDocument) -> str:
    return run.flow_end_state.value if run.flow_end_state is not None else "not recorded"


def _times(count: int) -> str:
    return "1 retry" if count == 1 else f"{count} retries"


__all__ = [
    "ExecutionTriageSubject",
    "build_execution_triage_opening",
    "build_triage_opening",
    "catalog_evaluation_guidance",
    "execution_triage_chat_message",
    "flagged_sections",
    "task_guidance_section",
    "triage_chat_message",
]
