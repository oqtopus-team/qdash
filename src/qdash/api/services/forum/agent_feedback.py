"""The Forum thread QDash opens for each piece of product feedback an agent reports.

An agent that hits a QDash bug, a missing capability, or a confusing tool reports it through
``POST /forum/agent-feedback``, and QDash opens one root thread in the reporter's project,
under the system ``qdash`` author.

While that thread is unresolved, further reports with the same fingerprint are added to it: its
occurrence count goes up, and each of the first ``MAX_CONTEXT_REPLIES`` leaves a short reply. Once
it is resolved or deleted, the next report opens a new thread.

Each member decides for their own agents, per project, whether a report is taken
(``agent_feedback_mode`` of their membership): ``off`` refuses it, ``ask`` takes it only when the
client states that the user approved it, and ``auto`` takes it without. ``QDASH_MCP_FEEDBACK=0``
turns feedback off for everyone.

The report is the agent's text, so before it is stored:

- credentials written inside it are replaced by ``[redacted]``, the request's own token
  included;
- the body is escaped like an intervention thread's (:mod:`agent_threads`), and a zero-width space
  follows each ``@``, so a mention stays text for Markdown, the Forum, and the mention parser
  that reads a thread again when it is edited. The title is plain text everywhere it is shown,
  so it only loses its mentions.

Plugin hooks such as Slack hear about a new thread as about any other, and never about a report
added to one. In-app notifications, which fan out from mentions, are never sent. The thread and
the replies keep their reporter's ``user_id``, so the reporter can withdraw them; nobody can edit
their text (:meth:`ForumService.update_post`).

The rate limits cover every report and are reserved before it is written, in one atomic update of
the user's quota (:mod:`qdash.repository.agent_feedback_quota`), so concurrent reports cannot
exceed them.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import unicodedata
from datetime import timedelta
from typing import TYPE_CHECKING

from qdash.api.lib.errors import NotFoundError, PermissionDeniedError, RateLimitedError
from qdash.api.schemas.forum import AgentFeedbackPolicyResponse, AgentFeedbackResponse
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
from qdash.api.services.forum.normalization import normalize_forum_status
from qdash.api.services.forum.notifications import ForumNotifier
from qdash.api.services.forum.numbering import next_thread_number
from qdash.api.services.forum.responses import as_utc
from qdash.api.services.triage_tool_trace import (
    BARE_VALUE,
    QUOTED_VALUE,
    REDACTED,
    VALUE_SEPARATOR,
    WORD_START,
    sanitize,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_feedback import DEFAULT_AGENT_FEEDBACK_MODE
from qdash.repository.agent_feedback_quota import MongoAgentFeedbackQuotaRepository
from qdash.repository.forum import (
    AgentFeedbackRecord,
    ForumPostRecord,
    MongoForumPostRepository,
)
from qdash.repository.forum_taxonomy import MongoForumCategoryRepository, MongoForumLabelRepository
from qdash.repository.project_membership import MongoProjectMembershipRepository

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from fastapi import BackgroundTasks

    from qdash.api.schemas.forum import AgentFeedbackCreate, AgentFeedbackSessionContext
    from qdash.datamodel.agent_feedback import AgentFeedbackMode

logger = logging.getLogger(__name__)

# The deployment's switch, which the MCP servers read too: 0 or false (any case) is off.
FEEDBACK_ENV = "QDASH_MCP_FEEDBACK"
# Default label keys applied when the project still has a live label with that key.
FEEDBACK_LABELS = ("agent", "software")
# Reports one user's agents may make in one project, per sliding window.
RATE_LIMITS = ((10, timedelta(hours=1)), (30, timedelta(days=1)))
# Characters of the objective and of the problem that take part in the fingerprint: reports of
# one problem agree on how they start more often than on how they end.
FINGERPRINT_STEM_CHARS = 100
ATTRIBUTION = (
    "> QDash opened this thread for product feedback a user's agent reported. The text below is "
    "the agent's words."
)
REPLY_ATTRIBUTION = (
    "> QDash added this reply for another report of this thread's problem, number {occurrence}. The "
    "text below is the reporting agent's words."
)
SHORTENED = "(Shortened to fit a Forum post.)"
# Repeated reports that leave a reply in the thread; later ones only count.
MAX_CONTEXT_REPLIES = 5
# Characters such a reply keeps of the problem and of the suggestion.
MAX_REPLY_TEXT_CHARS = 500
# Reporters, versions, clients, and tools a thread remembers, each.
MAX_MERGED_VALUES = 20
# Tries to open a thread while others report the same problem.
_MAX_OPEN_ATTEMPTS = 20
# How a session context names a tool the MCP server does not offer.
REFUSED_TOOL = "(refused)"
_CALL_SOURCES = {"mcp": "MCP", "code_mode": "Code Mode"}
_TRUNCATED = {True: "yes", False: "no", None: "unknown"}

# pi-qdash redacts a report the same way before its user reviews it
# (packages/pi-qdash/extensions/lib/forum/feedback-redaction.ts); the shared cases in
# packages/pi-qdash/tests/fixtures/feedback-redaction-cases.json keep the two in step.
# A PEM block, up to the end of the text when it was cut before its END line.
_PEM_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]+-----.*?(?:-----END [A-Z0-9 ]+-----|\Z)", re.DOTALL)
# ``API key:`` and ``api_keys=`` in any spelling. Under a quoted name, as in JSON, one value
# follows; ``sanitize`` already replaced an array. Otherwise every value of a list on the line
# goes, each with a label of its own if it has one: a comma continues the list, and after the
# plural also "and", "or", or "&". The list stops before the next credential's name, a semicolon,
# a line break, or a space alone. A word right after a comma goes too, as it may be a key.
_VALUE = rf"(?:{QUOTED_VALUE}|{BARE_VALUE})"
_NEXT_CREDENTIAL = (
    r"""["']?[A-Za-z0-9_-]*(?:api[ \t_-]*keys?|token|secret|password|passwd|access[_-]?key"""
    rf"""|private[_-]?key|credential|authorization|cookie){VALUE_SEPARATOR}"""
)
_ITEM = rf"""(?!{_NEXT_CREDENTIAL})(?:["']?[A-Za-z0-9_-]+["']?[ \t]*[:=][ \t]*)?{_VALUE}"""
_COMMA = r"[ \t]*,[ \t]*(?:(?:and|or|&)[ \t]+)?"
_CONJUNCTION = r"[ \t]+(?:and|or)[ \t]+|[ \t]*&[ \t]*"
_API_KEY = rf"{WORD_START}[A-Za-z0-9_]*api[ \t_-]*key"
_API_KEYS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"""({_API_KEY}s?\\*["']\s*[:=]\s*){_VALUE}""",
        rf"({_API_KEY}\s*[:=]\s*){_ITEM}(?:{_COMMA}{_ITEM})*",
        rf"({_API_KEY}s\s*[:=]\s*){_ITEM}(?:(?:{_COMMA}|{_CONJUNCTION}){_ITEM})*",
    )
)
# QDash keys and JSON Web Tokens; ``sanitize`` replaces the tokens of other vendors. QDash's own
# tools are named ``qdash_...`` too, in lower case without digits, so a QDash key must hold a digit
# or an upper-case letter.
_BARE_TOKEN = re.compile(
    r"(?:"
    r"qdash_(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{16,}"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"
    r")"
)
_ZERO_WIDTH_SPACE = "\u200b"


def feedback_enabled() -> bool:
    """Whether the deployment takes agent feedback at all."""
    return os.getenv(FEEDBACK_ENV, "").strip().lower() not in {"0", "false"}


def redact_feedback(text: str, secrets: Iterable[str] = ()) -> str:
    """*text* with credentials written inside it, and each of *secrets*, redacted."""
    text = _PEM_BLOCK.sub(REDACTED, text)
    text = str(sanitize(text, secrets))
    for pattern in _API_KEYS:
        text = pattern.sub(rf"\g<1>{REDACTED}", text)
    return _BARE_TOKEN.sub(REDACTED, text)


def without_mentions(text: str) -> str:
    """*text* in which no ``@name`` is a mention; it still reads the same.

    A backslash alone does not stop ``NotificationService.extract_mentions``.
    """
    return text.replace("@", f"@{_ZERO_WIDTH_SPACE}")


def _stem(text: str) -> str:
    words = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", text).casefold())
    return words.strip()[:FINGERPRINT_STEM_CHARS].rstrip()


def feedback_fingerprint(
    *, category: str, related_tools: Iterable[str], objective: str, problem: str
) -> str:
    """A 16-character hash that reports of the same problem share.

    Case, punctuation, whitespace, and the order of the tools do not change it.
    """
    tools = sorted({tool.strip().lower() for tool in related_tools})
    parts = (category.strip().lower(), ",".join(tools), _stem(objective), _stem(problem))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


class AgentFeedbackForumService:
    """Record agent feedback as Forum threads."""

    def __init__(self) -> None:
        """Read and write the project's Forum; without in-app notifications."""
        self._posts = MongoForumPostRepository()
        self._categories = MongoForumCategoryRepository()
        self._labels = MongoForumLabelRepository()
        self._memberships = MongoProjectMembershipRepository()
        self._quota = MongoAgentFeedbackQuotaRepository()
        self._notifier = ForumNotifier(None)

    def policy(self, project_id: str, user_id: str) -> AgentFeedbackPolicyResponse:
        """The user's mode in the project, and the one in effect."""
        user_mode = (
            self._memberships.agent_feedback_mode(project_id, user_id)
            or DEFAULT_AGENT_FEEDBACK_MODE
        )
        enabled = feedback_enabled()
        return AgentFeedbackPolicyResponse(
            mode=user_mode if enabled else "off", user_mode=user_mode, deployment_enabled=enabled
        )

    def effective_mode(self, project_id: str, user_id: str) -> AgentFeedbackMode:
        """The mode in effect for the user's agents in the project."""
        return self.policy(project_id, user_id).mode

    def update_policy(
        self, project_id: str, user_id: str, mode: AgentFeedbackMode
    ) -> AgentFeedbackPolicyResponse:
        """Set the user's own mode in the project, which their membership stores."""
        if not self._memberships.set_agent_feedback_mode(project_id, user_id, mode):
            raise NotFoundError(
                "You have no membership in this project to store the agent feedback mode on"
            )
        return self.policy(project_id, user_id)

    def create(
        self,
        *,
        project_id: str,
        user_id: str,
        username: str,
        request: AgentFeedbackCreate,
        secrets: Sequence[str] = (),
        background_tasks: BackgroundTasks | None = None,
    ) -> AgentFeedbackResponse:
        """Record one report in a new thread, or in the one already open for its problem.

        *secrets* are values it must never store.
        """
        mode = self.effective_mode(project_id, user_id)
        if mode == "off":
            raise PermissionDeniedError("Agent feedback is turned off for you in this project")
        if mode == "ask" and not request.approved_by_user:
            raise PermissionDeniedError(
                "Agent feedback needs your approval of each report in this project"
            )
        reservation = self._quota.reserve(project_id, user_id, limits=RATE_LIMITS, at=now())
        if reservation is None:
            raise RateLimitedError(
                "Agent feedback limit reached: 10 reports per hour and 30 per day in this project"
            )
        try:
            post, feedback, deduplicated = self._record(
                project_id=project_id,
                user_id=user_id,
                username=username,
                report=_redacted(request, secrets),
            )
        except Exception:
            self._quota.release(project_id, user_id, reservation)
            raise
        if not deduplicated:
            self._notifier.post_created(
                doc=post,
                root_doc=None,
                actor_username=AGENT_THREAD_AUTHOR,
                background_tasks=background_tasks,
            )
        return AgentFeedbackResponse(
            post_id=str(post.id),
            category=feedback.category,
            fingerprint=feedback.fingerprint,
            occurrence_count=feedback.occurrence_count,
            status=normalize_forum_status(post.status),
            created_at=as_utc(post.system_info.created_at),
            deduplicated=deduplicated,
        )

    def _record(
        self, *, project_id: str, user_id: str, username: str, report: AgentFeedbackCreate
    ) -> tuple[ForumPostRecord, AgentFeedbackRecord, bool]:
        """The thread that holds *report*, its feedback, and whether it was open already."""
        timestamp = now()
        feedback = AgentFeedbackRecord(
            category=report.category,
            fingerprint=feedback_fingerprint(
                category=report.category,
                related_tools=report.related_tools,
                objective=report.objective,
                problem=report.problem,
            ),
            first_reported_at=timestamp,
            last_reported_at=timestamp,
            reported_by_usernames=[username],
            mcp_versions=[report.mcp_version] if report.mcp_version is not None else [],
            client_names=[report.client_name] if report.client_name is not None else [],
            related_tools=report.related_tools,
        )
        post: ForumPostRecord | None = None
        for _ in range(_MAX_OPEN_ATTEMPTS):
            thread = self._posts.add_agent_feedback_occurrence(
                project_id, feedback, max_values=MAX_MERGED_VALUES
            )
            if thread is not None and thread.agent_feedback is not None:
                self._add_context_reply(
                    thread, thread.agent_feedback.occurrence_count, user_id, username, report
                )
                return thread, thread.agent_feedback, True
            if post is None:
                post = self._new_thread(project_id, user_id, username, report, feedback)
            if self._posts.insert_agent_feedback_thread(post):
                return post, feedback, False
        raise RuntimeError("Failed to open an agent feedback thread")

    def _add_context_reply(
        self,
        thread: ForumPostRecord,
        occurrence: int,
        user_id: str,
        username: str,
        report: AgentFeedbackCreate,
    ) -> None:
        """Add what *report* says to *thread*, unless enough earlier reports did.

        The occurrence is unique to the report, so concurrent ones cannot exceed the cap. The
        report is counted by now: a reply that cannot be written does not fail it. A thread
        deleted meanwhile archived its replies before this one existed, so they are archived again.
        """
        if occurrence - 1 > MAX_CONTEXT_REPLIES:
            return
        reply = ForumPostRecord(
            project_id=thread.project_id,
            number=thread.number,
            category=thread.category,
            user_id=user_id,
            username=AGENT_THREAD_AUTHOR,
            content=feedback_reply_content(report, username, occurrence),
            labels=list(thread.labels),
            status=thread.status,
            chip_id=thread.chip_id,
            target_type=thread.target_type,
            target_id=thread.target_id,
            cooldown_id=thread.cooldown_id,
            assignee_username=thread.assignee_username,
            parent_id=str(thread.id),
        )
        try:
            self._posts.insert(reply)
            if self._posts.find_live_thread(thread.project_id, str(thread.id)) is None:
                self._posts.archive_live_replies(thread.project_id, str(thread.id))
        except Exception:
            logger.exception("Failed to add a reply to agent feedback thread %s", thread.id)

    def _new_thread(
        self,
        project_id: str,
        user_id: str,
        username: str,
        report: AgentFeedbackCreate,
        feedback: AgentFeedbackRecord,
    ) -> ForumPostRecord:
        return ForumPostRecord(
            project_id=project_id,
            number=next_thread_number(project_id),
            category=active_category(project_id, (), categories=self._categories),
            user_id=user_id,
            username=AGENT_THREAD_AUTHOR,
            title=feedback_title(report),
            content=feedback_content(report, username),
            labels=live_labels(project_id, FEEDBACK_LABELS, labels=self._labels),
            status="open",
            agent_feedback=feedback,
        )


def _redacted(request: AgentFeedbackCreate, secrets: Sequence[str]) -> AgentFeedbackCreate:
    """*request* with every text redacted; a blank optional text becomes None."""

    def clean(text: str | None) -> str | None:
        return redact_feedback(text, secrets).strip() or None if text is not None else None

    return request.model_copy(
        update={
            "objective": redact_feedback(request.objective, secrets),
            "problem": redact_feedback(request.problem, secrets),
            "suggestion": clean(request.suggestion),
            "related_tools": list(
                dict.fromkeys(redact_feedback(tool, secrets) for tool in request.related_tools)
            ),
            "client_name": clean(request.client_name),
            "mcp_version": clean(request.mcp_version),
            "environment": clean(request.environment),
            "session_context": _redacted_context(request.session_context, secrets),
        }
    )


def _redacted_context(
    context: AgentFeedbackSessionContext | None, secrets: Sequence[str]
) -> AgentFeedbackSessionContext | None:
    """*context* without a credential in its only text, the tool names a caller may choose.

    No tool's name holds one, so a name that does is recorded as refused, and no part of it.
    """
    if context is None:
        return None
    calls = [
        call
        if redact_feedback(call.tool, secrets) == call.tool
        else call.model_copy(update={"tool": REFUSED_TOOL})
        for call in context.recent_calls
    ]
    return context.model_copy(update={"recent_calls": calls})


def feedback_title(report: AgentFeedbackCreate) -> str:
    """A plain-text title naming the category and the objective."""
    objective = " ".join(without_mentions(report.objective).split())
    return bounded(f"[MCP Feedback][{report.category}] {objective}", MAX_TITLE_CHARS)


def feedback_content(report: AgentFeedbackCreate, username: str) -> str:
    """The thread body as Markdown of at most ``MAX_CONTENT_CHARS``; agent text is escaped."""
    sections = [("Objective", report.objective), ("Problem", report.problem)]
    if report.suggestion is not None:
        sections.append(("Suggestion", report.suggestion))
    return _content(ATTRIBUTION, sections, _execution_context(report, username))


def feedback_reply_content(report: AgentFeedbackCreate, username: str, occurrence: int) -> str:
    """The reply a repeated *report* leaves: what it adds to the thread, cut short, and its context."""
    sections = [("Problem", bounded(report.problem, MAX_REPLY_TEXT_CHARS))]
    if report.suggestion is not None:
        sections.append(("Suggestion", bounded(report.suggestion, MAX_REPLY_TEXT_CHARS)))
    return _content(
        REPLY_ATTRIBUTION.format(occurrence=occurrence),
        sections,
        _execution_context(report, username),
    )


def _cell(value: str | None) -> str:
    return escape_inline(without_mentions(value or ""))


def _execution_context(report: AgentFeedbackCreate, username: str) -> list[str]:
    """The Markdown lines on who reported from where, and on the session's latest tool calls."""
    lines = [
        "| Field | Value |",
        "| --- | --- |",
        f"| Category | {_cell(report.category)} |",
        f"| Related tools | {', '.join(_cell(tool) for tool in report.related_tools) or '-'} |",
        f"| Client | {_cell(report.client_name)} |",
        f"| MCP version | {_cell(report.mcp_version)} |",
        f"| Environment | {_cell(report.environment)} |",
        f"| Reported by | {_cell(username)} |",
    ]
    if report.session_context is None:
        return lines
    lines += [
        "",
        "Tool calls of the session before the report, oldest first:",
        "",
        "| Tool | Source | Outcome | Duration | Response | Truncated | Retries |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for call in report.session_context.recent_calls:
        outcome = f"{call.outcome} ({call.error_code})" if call.error_code else call.outcome
        lines.append(
            f"| {_cell(call.tool)} | {_CALL_SOURCES[call.source]} | {_cell(outcome)} "
            f"| {call.duration_ms} ms | {call.response_bytes} B "
            f"| {_TRUNCATED[call.truncated]} | {call.retry_count} |"
        )
    return lines


def _content(attribution: str, sections: list[tuple[str, str]], context: list[str]) -> str:
    """A post of *sections* and the *context*, of at most ``MAX_CONTENT_CHARS``.

    The context is always kept. When the rest does not fit, the sections share the remaining
    room and are marked as shortened.
    """
    texts = [without_mentions(text) for _, text in sections]

    def assemble(blocks: list[str]) -> str:
        lines = [attribution]
        for (heading, _), block in zip(sections, blocks, strict=True):
            lines += ["", f"### {heading}", "", block]
        return "\n".join([*lines, "", "### Execution Context", "", *context]) + "\n"

    full = [escape_block(text) for text in texts]
    if len(assemble(full)) <= MAX_CONTENT_CHARS:
        return assemble(full)

    note = f"\n\n{SHORTENED}"
    room = MAX_CONTENT_CHARS - len(assemble([note] * len(texts)))
    shares = share_budget([len(block) for block in full], room)
    return assemble(
        [
            block if len(block) <= share else f"{fit_block(text, share) or ''}{note}".strip()
            for block, text, share in zip(full, texts, shares, strict=True)
        ]
    )
