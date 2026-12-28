"""The Forum thread QDash opens for each piece of product feedback an agent reports.

An agent that hits a QDash bug, a missing capability, or a confusing tool reports it through
``POST /forum/agent-feedback``, and QDash opens one root thread in the reporter's project,
under the system ``qdash`` author.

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

Plugin hooks such as Slack hear about the thread as about any other. In-app notifications,
which fan out from mentions, are never sent. The thread keeps the reporter's ``user_id``, so the
reporter can withdraw the report; nobody can edit its text (:meth:`ForumService.update_post`).

The rate limits are reserved before the thread is written, in one atomic update of the user's
quota (:mod:`qdash.repository.agent_feedback_quota`), so concurrent reports cannot exceed them.
"""

from __future__ import annotations

import hashlib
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

    from qdash.api.schemas.forum import AgentFeedbackCreate
    from qdash.datamodel.agent_feedback import AgentFeedbackMode

# The deployment's switch, which the MCP servers read too: 0 or false (any case) is off.
FEEDBACK_ENV = "QDASH_MCP_FEEDBACK"
# Default label keys applied when the project still has a live label with that key.
FEEDBACK_LABELS = ("agent", "software")
# Threads one user's agents may open in one project, per sliding window.
RATE_LIMITS = ((10, timedelta(hours=1)), (30, timedelta(days=1)))
# Characters of the objective and of the problem that take part in the fingerprint: reports of
# one problem agree on how they start more often than on how they end.
FINGERPRINT_STEM_CHARS = 100
ATTRIBUTION = (
    "> QDash opened this thread for product feedback a user's agent reported. The text below is "
    "the agent's words."
)
SHORTENED = "(Shortened to fit a Forum post.)"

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
# Tokens recognizable without a name before them. QDash's own tools are named ``qdash_...``
# too, in lower case without digits, so a QDash key must hold a digit or an upper-case letter.
_BARE_TOKEN = re.compile(
    rf"{WORD_START}(?:"
    r"qdash_(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[a-z]-[A-Za-z0-9-]{10,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"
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
        """Open the thread of one report; *secrets* are values it must never store."""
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
            post, feedback = self._open_thread(
                project_id=project_id,
                user_id=user_id,
                username=username,
                report=_redacted(request, secrets),
            )
        except Exception:
            self._quota.release(project_id, user_id, reservation)
            raise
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
            created_at=post.system_info.created_at,
        )

    def _open_thread(
        self, *, project_id: str, user_id: str, username: str, report: AgentFeedbackCreate
    ) -> tuple[ForumPostRecord, AgentFeedbackRecord]:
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
        post = ForumPostRecord(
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
        self._posts.insert(post)
        return post, feedback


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
        }
    )


def feedback_title(report: AgentFeedbackCreate) -> str:
    """A plain-text title naming the category and the objective."""
    objective = " ".join(without_mentions(report.objective).split())
    return bounded(f"[MCP Feedback][{report.category}] {objective}", MAX_TITLE_CHARS)


def feedback_content(report: AgentFeedbackCreate, username: str) -> str:
    """The thread body as Markdown of at most ``MAX_CONTENT_CHARS``; agent text is escaped.

    The execution context is always kept. When the rest does not fit, the objective, the
    problem, and the suggestion share the remaining room and are marked as shortened.
    """

    def cell(value: str | None) -> str:
        return escape_inline(without_mentions(value or ""))

    context = [
        "| Field | Value |",
        "| --- | --- |",
        f"| Category | {cell(report.category)} |",
        f"| Related tools | {', '.join(cell(tool) for tool in report.related_tools) or '-'} |",
        f"| Client | {cell(report.client_name)} |",
        f"| MCP version | {cell(report.mcp_version)} |",
        f"| Environment | {cell(report.environment)} |",
        f"| Reported by | {cell(username)} |",
    ]
    sections = [("Objective", report.objective), ("Problem", report.problem)]
    if report.suggestion is not None:
        sections.append(("Suggestion", report.suggestion))
    texts = [without_mentions(text) for _, text in sections]

    def assemble(blocks: list[str]) -> str:
        lines = [ATTRIBUTION]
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
