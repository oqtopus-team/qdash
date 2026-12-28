"""The Forum thread QDash opens for each agent intervention.

When an agent asks for an expert (an intervention, from ``create_intervention`` or an
authorized ``request_human`` action), QDash opens one root thread in the project's Forum so
the question can be discussed and labelled with the team's other threads. The thread only
mirrors the request: answering, resuming, and stopping stay on the intervention page, and a
reply in the thread changes nothing.

Exactly one thread per intervention:

- The intervention record carries ``forum_thread`` from the moment it is accepted, in the
  same write that records it (or pauses the session), so a crash before the thread exists
  leaves a pending attempt. The API's sweeper retries due attempts with a capped backoff and
  no limit on attempts.
- An attempt takes a lease on the record, so two API workers do not build the same thread.
  The lease claims an attempt number, and an attempt records its outcome only while that
  number is still the record's claim: an attempt whose lease expired cannot overwrite the
  outcome of a newer one.
- The thread carries the intervention id in ``agent_intervention_id``, which a unique index
  keeps to one thread. A crash after the insert, or a racing attempt whose lease expired,
  finds that thread and records it instead of inserting another.
- A recorded link is final: archiving or deleting the thread never opens a new one.

A failed attempt is recorded on the intervention and never changes the session or the
intervention's status.

The content is written by QDash for the agent, under the system ``qdash`` author, and says
so. The agent's own text is backslash-escaped so Markdown renders no links, images, HTML,
headings, or code from it. The Forum renderer still highlights ``@name`` words in the
rendered text; that is only styling, and opening the thread sends no mention notifications.
Links point only to QDash pages and to task results and executions found in the
intervention's project now. The whole body fits the Forum's content limit
(``MAX_CONTENT_CHARS``), so the thread stays editable; text that does not fit is shortened,
and the intervention page keeps the full record.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from qdash.api.services.agent.intervention.labels import reason_label
from qdash.api.services.agent.intervention.records import interventions
from qdash.api.services.forum import (
    next_thread_number,
    normalize_forum_target,
)
from qdash.api.services.forum.agent_threads import (
    AGENT_THREAD_AUTHOR,
    MAX_CONTENT_CHARS,
    MAX_TITLE_CHARS,
    active_category,
    bounded,
    escape_block,
    escape_inline,
    fit_block,
    live_labels,
    share_budget,
)
from qdash.common.utils.datetime import ensure_timezone, now
from qdash.datamodel.agent_session import (
    AgentForumThreadStatus,
    model_label,
)
from qdash.repository.execution_history import MongoExecutionHistoryRepository
from qdash.repository.forum import ForumPostRecord, MongoForumPostRepository
from qdash.repository.forum_taxonomy import MongoForumCategoryRepository, MongoForumLabelRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.repository.agent_intervention import (
        AgentInterventionRecord,
        MongoAgentInterventionRepository,
    )

logger = logging.getLogger(__name__)

# ``_existing_thread`` is a static method a test replaces, so the post repository it reads
# through is the module's, not the service's.
_posts = MongoForumPostRepository()

# Default label keys applied when the project still has a live label with that key.
AGENT_THREAD_LABELS = ("agent", "calibration", "question")
MAX_ATTEMPTS_SHOWN = 10

# How long one attempt may hold the thread before another attempt may start.
THREAD_LEASE = timedelta(seconds=120)


def thread_backoff(attempts: int) -> timedelta:
    """The wait before the next attempt, doubling from 30 s up to 30 min."""
    return timedelta(seconds=min(30 * 2 ** max(attempts - 1, 0), 1800))


def error_summary(exc: BaseException) -> str:
    """A failed attempt's error as its type only.

    The exception text is never kept: it may quote database details, and this summary is
    stored, returned by the API, and shown in the UI.
    """
    return type(exc).__name__


@dataclass(frozen=True)
class _Evidence:
    """References of an intervention that were found in its project."""

    tasks: set[str]
    # Execution id -> the chip its page lives under.
    executions: dict[str, str]
    # The latest cited task result, shown as the thread's "about" result.
    about_task_id: str | None


def _path(*parts: str) -> str:
    return "/" + "/".join(quote(part, safe="") for part in parts)


def _project_query(project_id: str) -> str:
    return f"?project={quote(project_id, safe='')}"


def _iso(value: datetime | None) -> str:
    aware = ensure_timezone(value)
    return aware.isoformat(timespec="seconds") if aware is not None else "-"


class AgentInterventionForumService:
    """Open and record the Forum thread of each agent intervention."""

    # ------------------------------------------------------------------ delivery

    def ensure_thread(self, intervention_id: str) -> None:
        """Make one attempt at a due thread, recording its outcome. Never raises."""
        try:
            self._ensure(intervention_id)
        except Exception:
            logger.exception(
                "Agent intervention %s: Forum thread bookkeeping failed", intervention_id
            )

    def __init__(
        self,
        *,
        category_repository: MongoForumCategoryRepository | None = None,
        label_repository: MongoForumLabelRepository | None = None,
        execution_repository: MongoExecutionHistoryRepository | None = None,
        task_result_repository: MongoTaskResultHistoryRepository | None = None,
        intervention_repository: MongoAgentInterventionRepository | None = None,
    ) -> None:
        """Read the project's Forum taxonomy and cited evidence through these repositories."""
        self._interventions = intervention_repository or interventions
        self._categories = category_repository or MongoForumCategoryRepository()
        self._label_repository = label_repository or MongoForumLabelRepository()
        self._executions = execution_repository or MongoExecutionHistoryRepository()
        self._task_results = task_result_repository or MongoTaskResultHistoryRepository()

    def _ensure(self, intervention_id: str) -> None:
        timestamp = now()
        # The claim fences this attempt's outcome: see ``_finish``.
        attempts = self._interventions.lease_forum_thread(
            intervention_id, at=timestamp, lease_until=timestamp + THREAD_LEASE
        )
        if attempts is None:
            return
        doc = self._interventions.find(intervention_id)
        if doc is None or doc.forum_thread is None:
            return
        state = doc.forum_thread
        if state.post_id is not None and state.post_id != "":
            # A crash after the link was stored but before the attempt was finished.
            self._finish(
                intervention_id, attempts, {"status": AgentForumThreadStatus.CREATED.value}
            )
            return
        try:
            post = self._existing_thread(doc) or self._insert_thread(doc)
        except Exception as exc:
            self._finish(
                intervention_id,
                attempts,
                {
                    "status": AgentForumThreadStatus.PENDING.value,
                    "last_error": error_summary(exc),
                    "next_attempt_at": now() + thread_backoff(attempts),
                },
            )
            logger.warning(
                "Agent intervention %s: Forum thread attempt %d failed: %s",
                intervention_id,
                attempts,
                error_summary(exc),
            )
            return
        self._finish(
            intervention_id,
            attempts,
            {
                "status": AgentForumThreadStatus.CREATED.value,
                "post_id": str(post.id),
                "number": post.number,
                "created_at": post.system_info.created_at,
                "last_error": "",
                "next_attempt_at": None,
            },
        )

    def _finish(self, intervention_id: str, attempts: int, fields: dict[str, Any]) -> None:
        """Record an attempt's outcome while its claim, attempt number *attempts*, stands.

        ``fields`` are named as in ``forum_thread`` (``status``, not ``forum_thread.status``).

        A newer attempt claims the record only after this attempt's lease expired; it
        increments ``attempts``, and from then on this attempt's outcome is dropped, so it
        cannot replace a newer result or release a newer lease. A thread this attempt
        inserted is not lost: the next attempt finds it by its intervention id.
        """
        if not self._interventions.finish_forum_thread(intervention_id, attempts, fields):
            logger.warning(
                "Agent intervention %s: Forum thread attempt %d lost its lease; "
                "its outcome was not recorded",
                intervention_id,
                attempts,
            )

    @staticmethod
    def _existing_thread(doc: AgentInterventionRecord) -> ForumPostRecord | None:
        """The thread an earlier attempt inserted, archived or not."""
        return _posts.find_agent_thread(doc.project_id, doc.intervention_id)

    def _insert_thread(self, doc: AgentInterventionRecord) -> ForumPostRecord:
        chip_id, target_type, target_id = normalize_forum_target(
            chip_id=doc.chip_id,
            target_type=self._target_type(doc.qids[0]) if len(doc.qids) == 1 else None,
            target_id=doc.qids[0] if len(doc.qids) == 1 else None,
        )
        category = self._category(doc.project_id, target_type)
        evidence = self._evidence(doc)
        post = ForumPostRecord(
            project_id=doc.project_id,
            number=next_thread_number(doc.project_id),
            category=category,
            user_id=None,
            username=AGENT_THREAD_AUTHOR,
            title=self.title(doc),
            content=self.content(doc, evidence),
            labels=self._labels(doc.project_id),
            status="open",
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            task_id=evidence.about_task_id,
            agent_intervention_id=doc.intervention_id,
            agent_session_id=doc.session_id,
        )
        # When another attempt inserted the thread first, that one is recorded.
        return _posts.insert_agent_thread(post)

    # ------------------------------------------------------------------ sweep

    def sweep(self, *, limit: int = 20) -> int:
        """Attempt every due thread; used by the API's background sweeper."""
        docs = self._interventions.list_due_forum_threads(at=now(), limit=limit)
        for doc in docs:
            self.ensure_thread(doc.intervention_id)
        return len(docs)

    # ------------------------------------------------------------------ project rules

    @staticmethod
    def _target_type(qid: str) -> str:
        # The Forum's own rule for a task result's target (ForumService.create_post).
        return "coupling" if "-" in qid else "qubit"

    def _category(self, project_id: str, target_type: str | None) -> str:
        """An active category of the project: the target's, then a fallback, then the first.

        Categories are the project's to edit, so none is created or unarchived here, except
        the defaults of a project that has no category at all, as the Forum itself does.
        """
        preferred = [target_type] if target_type is not None and target_type != "" else []
        return active_category(project_id, preferred, categories=self._categories)

    def _labels(self, project_id: str) -> list[str]:
        """The agent labels that are live in the project; a deleted one is left off."""
        return live_labels(project_id, AGENT_THREAD_LABELS, labels=self._label_repository)

    # ------------------------------------------------------------------ content

    def _evidence(self, doc: AgentInterventionRecord) -> _Evidence:
        """The intervention's task results and executions that exist in its project now."""
        task_ids = [a.task_id for a in doc.attempts if a.task_id is not None and a.task_id != ""]
        execution_ids = [
            a.execution_id
            for a in doc.attempts
            if a.execution_id is not None and a.execution_id != ""
        ]
        tasks = (
            {
                task.task_id
                for task in self._task_results.list_by_task_ids(
                    project_id=doc.project_id, task_ids=task_ids
                )
            }
            if task_ids
            else set()
        )
        executions = (
            {
                execution.execution_id: execution.chip_id
                for execution in self._executions.list_by_ids(
                    project_id=doc.project_id, execution_ids=execution_ids
                )
            }
            if execution_ids
            else {}
        )
        about = next((t for t in reversed(task_ids) if t in tasks), None)
        return _Evidence(tasks=tasks, executions=executions, about_task_id=about)

    @staticmethod
    def title(doc: AgentInterventionRecord) -> str:
        """A plain-text title naming the agent, the chip and targets, and the question."""
        targets = ", ".join(doc.qids[:4]) + (" ..." if len(doc.qids) > 4 else "")
        scope = " ".join(part for part in (doc.chip_id, targets) if part)
        question = " ".join(doc.question.split())
        return bounded(f"Agent question ({scope}): {question}", MAX_TITLE_CHARS)

    @staticmethod
    def content(doc: AgentInterventionRecord, evidence: _Evidence) -> str:
        """The thread body as Markdown of at most ``MAX_CONTENT_CHARS``; agent text is escaped.

        The attribution, with the intervention link, and the details, with the session
        links, are always kept. When the rest does not fit, the question, the summary, and
        the evidence share the remaining room: the question and summary are shortened, and
        evidence entries are dropped whole from the end, each with a pointer to the
        intervention page.
        """
        project = _project_query(doc.project_id)
        intervention_link = (
            _path("agent-sessions", doc.session_id, "interventions", doc.intervention_id) + project
        )
        intervention_page = f"[intervention page]({intervention_link})"
        session_link = _path("agent-sessions", doc.session_id) + project
        graph_link = _path("execution", doc.chip_id, "sessions", doc.session_id) + project
        reason = reason_label(doc.reason.value)
        origin = (
            "a `request_human` action"
            if doc.action_id is not None and doc.action_id != ""
            else "an intervention the agent recorded"
        )
        attribution = (
            f"> QDash opened this thread for a calibration agent's request for an expert "
            f"({origin}). The question and summary below are the agent's words. The "
            f"{intervention_page} shows the request's current status and is where to answer, "
            f"resume, or stop the session: replies here do not change the session."
        )
        details = [
            f"- **Reason:** {escape_inline(reason)}",
            f"- **Chip:** {escape_inline(doc.chip_id)}",
            f"- **Targets:** {escape_inline(', '.join(doc.qids)) if doc.qids else '-'}",
        ]
        if doc.task_name is not None and doc.task_name != "":
            details.append(f"- **Task:** {escape_inline(doc.task_name)}")
        if doc.node_id is not None and doc.node_id != "":
            details.append(f"- **Plan node:** {escape_inline(doc.node_id)}")
        details += [
            (
                f"- **Session:** [{escape_inline(doc.session_id)}]({session_link}) "
                f"([graph]({graph_link})), run by {escape_inline(doc.created_by)}"
            ),
            f"- **Agent model:** {escape_inline(model_label(doc.model) or 'not reported')}",
            f"- **Recorded:** {_iso(doc.created_at)}",
        ]
        if doc.action_id is not None and doc.action_id != "":
            details.append(f"- **Action:** {escape_inline(doc.action_id)} (see the session audit)")

        entries = AgentInterventionForumService._evidence_entries(doc, evidence, project)
        shortened = f"(Shortened. The full text is on the {intervention_page}.)"

        def more(hidden: int) -> str:
            noun = "attempt is" if hidden == 1 else "attempts are"
            return f"{hidden} more {noun} on the {intervention_page}."

        def assemble(question: str, summary: str, evidence_lines: list[str]) -> str:
            lines = [attribution, "", "### Question", "", question, "", "### Summary", ""]
            lines += [summary, "", "### Details", "", *details, "", "### Evidence", ""]
            lines += evidence_lines
            return "\n".join(lines).strip() + "\n"

        def evidence_lines(kept: list[str]) -> list[str]:
            hidden = len(doc.attempts) - len(kept)
            return [*kept, *([""] if kept and hidden else []), *([more(hidden)] if hidden else [])]

        def evidence_within(budget: int | None) -> list[str]:
            """Whole entries, in order, while they and the "more" line fit *budget*."""
            if not doc.attempts:
                return ["The agent cited no task results or executions."]
            kept: list[str] = []
            for entry in entries:
                candidate: list[str] = [*kept, entry]
                if budget is not None and len("\n".join(evidence_lines(candidate))) > budget:
                    break
                kept = candidate
            return evidence_lines(kept)

        question_full, summary_full = escape_block(doc.question), escape_block(doc.summary)
        evidence_full = evidence_within(None)
        full = assemble(question_full, summary_full, evidence_full)
        if len(full) <= MAX_CONTENT_CHARS:
            return full

        # Room left after the fixed parts, with the "shortened" notes and the "more" line
        # reserved, so every part's pointer to the intervention page always fits. Each note
        # follows its text after a blank line ("\n\n"), and so does the "more" line after
        # the kept entries. Nonempty evidence also adds one line break after the heading,
        # which ``fixed`` does not count because ``assemble`` strips the trailing blank line.
        fixed = len(assemble("", "", []))
        more_line = len(more(len(doc.attempts))) + 2
        reserve = 2 * (len(shortened) + 2) + more_line + 1
        question_share, summary_share, evidence_share = share_budget(
            [len(question_full), len(summary_full), len("\n".join(evidence_full))],
            MAX_CONTENT_CHARS - fixed - reserve,
        )

        def fitted(full_text: str, value: str, share: int) -> str:
            if len(full_text) <= share:
                return full_text
            prefix = fit_block(value, share)
            return f"{prefix}\n\n{shortened}" if prefix is not None else shortened

        content = assemble(
            fitted(question_full, doc.question, question_share),
            fitted(summary_full, doc.summary, summary_share),
            evidence_within(evidence_share + more_line),
        )
        if len(content) <= MAX_CONTENT_CHARS:
            return content
        # Only reachable with pathological identifiers in the details: keep the links.
        return (
            "\n".join(
                [
                    attribution,
                    "",
                    (
                        f"The request did not fit in a Forum post; see the {intervention_page} and "
                        f"the [session]({session_link})."
                    ),
                ]
            )
            + "\n"
        )[:MAX_CONTENT_CHARS]

    @staticmethod
    def _evidence_entries(
        doc: AgentInterventionRecord, evidence: _Evidence, project: str
    ) -> list[str]:
        """One Markdown list entry per cited attempt (up to ``MAX_ATTEMPTS_SHOWN``)."""
        entries: list[str] = []
        for index, attempt in enumerate(doc.attempts[:MAX_ATTEMPTS_SHOWN], start=1):
            what = " on ".join(part for part in (attempt.task_name, attempt.qid) if part)
            reported = ", ".join(
                f"{label} {escape_inline(value, 64)}"
                for label, value in (
                    ("transition", attempt.transition),
                    ("status", attempt.status),
                )
                if value
            )
            entry = f"{index}. {escape_inline(what) if what else 'Attempt'}"
            if reported:
                entry += f" (reported {reported})"
            links: list[str] = []
            if attempt.task_id is not None and attempt.task_id != "":
                links.append(
                    f"[task result]({_path('task-results', attempt.task_id)}{project})"
                    if attempt.task_id in evidence.tasks
                    else f"task result {escape_inline(attempt.task_id)} (not found)"
                )
            if attempt.execution_id is not None and attempt.execution_id != "":
                chip = evidence.executions.get(attempt.execution_id)
                links.append(
                    f"[execution]({_path('execution', chip, attempt.execution_id)}{project})"
                    if chip is not None and chip != ""
                    else f"execution {escape_inline(attempt.execution_id)} (not found)"
                )
            if attempt.evaluation_id is not None and attempt.evaluation_id != "":
                links.append(f"evaluation {escape_inline(attempt.evaluation_id)}")
            if links:
                entry += ": " + ", ".join(links)
            if attempt.reason:
                entry += f"\n   - Agent's note: {escape_inline(attempt.reason, 500)}"
            entries.append(entry)
        return entries
