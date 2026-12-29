"""Tests of the agent feedback routes: the user's policy, and the Forum thread of a report."""

from __future__ import annotations

import functools
import inspect
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from mongomock.collection import Collection, Cursor
from mongomock.store import DatabaseStore, ServerStore

from qdash.api.schemas.forum import (
    AgentFeedbackCreate,
    AgentFeedbackResponse,
    AgentFeedbackSessionContext,
)
from qdash.api.services.forum import agent_feedback, taxonomy
from qdash.api.services.forum import notifications as forum_notifications
from qdash.api.services.forum.agent_feedback import (
    MAX_CONTEXT_REPLIES,
    MAX_MERGED_VALUES,
    RATE_LIMITS,
    SHORTENED,
    AgentFeedbackForumService,
    feedback_content,
    feedback_fingerprint,
    feedback_reply_content,
    redact_feedback,
)
from qdash.api.services.forum.agent_threads import MAX_CONTENT_CHARS
from qdash.api.services.notification_service import NotificationService
from qdash.common.utils.datetime import now
from qdash.config import get_settings
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.workspace.agent_feedback_quota import (
    AgentFeedbackQuotaDocument,
    AgentFeedbackReservation,
)
from qdash.dbmodel.workspace.forum import ForumCategoryDocument, ForumPostDocument
from qdash.dbmodel.workspace.notification import NotificationDocument
from qdash.plugin_sdk import ForumPostCreatedEvent, PluginEvent
from qdash.repository.agent_feedback_quota import MongoAgentFeedbackQuotaRepository
from qdash.repository.forum import MongoForumPostRepository

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

URL = "/forum/agent-feedback"
POLICY_URL = f"{URL}/policy"
REPORT: dict[str, Any] = {
    "category": "bug",
    "objective": "List the chips of a project",
    "problem": "qdash_list_chips returned an empty list without a reason.",
}
USERS = {"alice": ProjectRole.OWNER, "bob": ProjectRole.VIEWER}


@pytest.fixture(autouse=True)
def _projects(init_db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two projects of alice's; bob is a viewer of the first and carol of neither."""
    monkeypatch.delenv("QDASH_MCP_FEEDBACK", raising=False)
    ids = {name: _insert_user(name) for name in (*USERS, "carol")}
    for project_id, members in (("p1", USERS), ("p2", {"alice": ProjectRole.OWNER})):
        ProjectDocument(
            project_id=project_id,
            name=project_id,
            owner_user_id=ids["alice"],
            owner_username="alice",
        ).insert()
        for username, role in members.items():
            ProjectMembershipDocument(
                project_id=project_id,
                user_id=ids[username],
                username=username,
                role=role,
                status="active",
            ).insert()


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[PluginEvent]:
    events: list[PluginEvent] = []

    def record(event: PluginEvent) -> None:
        events.append(event)

    monkeypatch.setattr(forum_notifications, "emit_event", record)
    return events


def _insert_user(username: str) -> str:
    user = UserDocument(
        username=username,
        hashed_password="hashed",
        access_token=f"{username}_token",
        system_info=SystemInfoModel(),
    )
    user.insert()
    return user.user_id


def _headers(username: str = "alice", project_id: str = "p1") -> dict[str, str]:
    return {"Authorization": f"Bearer {username}_token", "X-Project-Id": project_id}


def _set_mode(
    client: TestClient, mode: str, username: str = "alice", project_id: str = "p1"
) -> None:
    response = client.put(POLICY_URL, headers=_headers(username, project_id), json={"mode": mode})
    assert response.status_code == 200, response.text


def _report(
    client: TestClient, username: str = "alice", project_id: str = "p1", **fields: Any
) -> Any:
    body = {**REPORT, "approved_by_user": True, **fields}
    return client.post(URL, headers=_headers(username, project_id), json=body)


def _thread(response: Any) -> ForumPostDocument:
    assert response.status_code == 201, response.text
    post = ForumPostDocument.find_one({"agent_feedback.fingerprint": {"$type": "string"}}).run()
    assert post is not None
    assert str(post.id) == response.json()["post_id"]
    return post


def _stored(created: dict[str, Any]) -> ForumPostDocument:
    post = MongoForumPostRepository().find_live("p1", created["post_id"])
    assert post is not None
    return post


def _age_reports(age: timedelta) -> None:
    """Move every report made so far *age* into the past."""
    for quota in AgentFeedbackQuotaDocument.find({}).to_list():
        for entry in quota.entries:
            entry.at -= age
        quota.save()


# Policy


def test_the_policy_asks_until_the_user_chooses(test_client: TestClient) -> None:
    response = test_client.get(POLICY_URL, headers=_headers())

    assert response.status_code == 200
    assert response.json() == {"mode": "ask", "user_mode": "ask", "deployment_enabled": True}


def test_each_member_sets_their_own_mode_per_project(test_client: TestClient) -> None:
    response = test_client.put(POLICY_URL, headers=_headers("bob"), json={"mode": "auto"})

    assert response.status_code == 200
    assert response.json() == {"mode": "auto", "user_mode": "auto", "deployment_enabled": True}
    modes = {
        (who, project): test_client.get(POLICY_URL, headers=_headers(who, project)).json()["mode"]
        for who, project in (("bob", "p1"), ("alice", "p1"), ("alice", "p2"))
    }
    assert modes == {("bob", "p1"): "auto", ("alice", "p1"): "ask", ("alice", "p2"): "ask"}
    membership = ProjectMembershipDocument.find_one({"project_id": "p1", "username": "bob"}).run()
    assert membership is not None
    assert membership.role == ProjectRole.VIEWER


@pytest.mark.parametrize("value", ["0", "false", " FALSE "])
def test_the_deployment_switch_wins_over_the_user(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_mode(test_client, "auto")
    monkeypatch.setenv("QDASH_MCP_FEEDBACK", value)

    policy = test_client.get(POLICY_URL, headers=_headers()).json()

    assert policy == {"mode": "off", "user_mode": "auto", "deployment_enabled": False}
    assert _report(test_client).status_code == 403


def test_an_unknown_mode_is_rejected(test_client: TestClient) -> None:
    response = test_client.put(POLICY_URL, headers=_headers(), json={"mode": "always"})
    assert response.status_code == 422


def test_an_owner_without_a_membership_asks_and_cannot_store_a_mode(
    test_client: TestClient,
) -> None:
    ProjectMembershipDocument.find({"project_id": "p2"}).delete().run()

    assert test_client.get(POLICY_URL, headers=_headers(project_id="p2")).json()["mode"] == "ask"
    response = test_client.put(POLICY_URL, headers=_headers(project_id="p2"), json={"mode": "auto"})
    assert response.status_code == 404
    assert "no membership" in response.json()["detail"]


# Access


@pytest.mark.parametrize("method", ["get", "put", "post"])
def test_only_members_of_the_project_have_access(test_client: TestClient, method: str) -> None:
    url = URL if method == "post" else POLICY_URL
    body = {} if method == "get" else {"json": REPORT if method == "post" else {"mode": "auto"}}

    anonymous = getattr(test_client, method)(url, headers={"X-Project-Id": "p1"}, **body)
    outsider = getattr(test_client, method)(url, headers=_headers("carol"), **body)

    assert anonymous.status_code == 401
    assert outsider.status_code == 403
    assert ForumPostDocument.find({}).count() == 0


@pytest.mark.parametrize(
    ("mode", "approved", "status_code"),
    [
        ("off", False, 403),
        ("off", True, 403),
        ("ask", False, 403),
        ("ask", True, 201),
        ("auto", False, 201),
        ("auto", True, 201),
    ],
)
def test_the_mode_is_enforced(
    test_client: TestClient,
    emitted: list[PluginEvent],
    mode: str,
    approved: bool,
    status_code: int,
) -> None:
    _set_mode(test_client, mode)

    assert _report(test_client, approved_by_user=approved).status_code == status_code

    created = int(status_code == 201)
    assert ForumPostDocument.find({}).count() == created
    assert len(emitted) == created


def test_another_members_mode_does_not_count(test_client: TestClient) -> None:
    _set_mode(test_client, "auto", "bob")

    assert _report(test_client, "bob", approved_by_user=False).status_code == 201
    assert _report(test_client, "alice", approved_by_user=False).status_code == 403


# Thread


def test_a_report_opens_a_thread_in_its_project(test_client: TestClient) -> None:
    response = _report(
        test_client,
        "bob",
        suggestion="Say why the list is empty.",
        related_tools=[" qdash_list_chips ", "qdash_list_chips"],
        client_name="client/1.2",
        mcp_version="1.13.0",
        environment="qdash-mcp",
    )

    post = _thread(response)
    assert response.json()["category"] == "bug"
    assert response.json()["occurrence_count"] == 1
    assert response.json()["status"] == "open"
    bob = UserDocument.find_one({"username": "bob"}).run()
    assert bob is not None
    assert (post.project_id, post.username, post.user_id) == ("p1", "qdash", bob.user_id)
    assert (post.category, post.labels, post.status) == ("system", ["agent", "software"], "open")
    assert post.title == "[MCP Feedback][bug] List the chips of a project"
    assert post.number == 1
    for text in (
        "### Objective\n\nList the chips of a project",
        "### Problem\n\nqdash\\_list\\_chips returned",
        "### Suggestion\n\nSay why the list is empty\\.",
        "### Execution Context\n\n| Field | Value |\n| --- | --- |\n| Category | bug |",
        "| Related tools | qdash\\_list\\_chips |",
        "| Client | client/1\\.2 |",
        "| MCP version | 1\\.13\\.0 |",
        "| Environment | qdash\\-mcp |",
        "| Reported by | bob |",
    ):
        assert text in post.content
    feedback = post.agent_feedback
    assert feedback is not None
    assert feedback.fingerprint == response.json()["fingerprint"]
    assert feedback.reported_by_usernames == ["bob"]
    assert feedback.client_names == ["client/1.2"]
    assert feedback.mcp_versions == ["1.13.0"]
    assert feedback.related_tools == ["qdash_list_chips"]
    assert feedback.first_reported_at == feedback.last_reported_at


def test_forum_responses_carry_the_feedback_of_its_project_only(test_client: TestClient) -> None:
    created = _report(test_client, client_name="client/1.2", mcp_version="1.13.0").json()
    plain = test_client.post(
        "/forum/posts",
        headers=_headers(),
        json={"category": "system", "title": "Plain", "content": "No feedback"},
    ).json()

    assert plain["agent_feedback"] is None
    summary = test_client.get(f"/forum/posts/{created['post_id']}", headers=_headers()).json()[
        "agent_feedback"
    ]
    assert summary["category"] == "bug"
    assert summary["fingerprint"] == created["fingerprint"]
    assert summary["occurrence_count"] == 1
    assert (summary["client_names"], summary["mcp_versions"]) == (["client/1.2"], ["1.13.0"])
    assert datetime.fromisoformat(summary["first_reported_at"]).tzinfo is not None
    assert "reported_by_usernames" not in summary
    listed = test_client.get("/forum/posts", headers=_headers()).json()["posts"]
    assert {p["title"]: bool(p["agent_feedback"]) for p in listed} == {
        "Plain": False,
        "[MCP Feedback][bug] List the chips of a project": True,
    }
    other = _headers(project_id="p2")
    assert test_client.get("/forum/posts", headers=other).json()["posts"] == []
    assert test_client.get(f"/forum/posts/{created['post_id']}", headers=other).status_code == 404


def test_the_projects_own_categories_and_labels_are_followed(test_client: TestClient) -> None:
    taxonomy.ensure_default_categories("p1")
    ForumCategoryDocument.get_collection().update_many(
        {"project_id": "p1", "key": {"$in": ["system", "other"]}}, {"$set": {"is_archived": True}}
    )
    taxonomy.ensure_default_labels("p1")
    taxonomy.delete_label(project_id="p1", key="software")

    post = _thread(_report(test_client))

    assert post.category == "qubit"
    assert post.labels == ["agent"]


@pytest.mark.parametrize(
    "fields",
    [
        {"category": "praise"},
        {"objective": "abc"},
        {"objective": "        a        "},
        {"objective": "x" * 301},
        {"problem": "short"},
        {"problem": "x" * 2001},
        {"suggestion": "x" * 1001},
        {"related_tools": ["t"] * 11},
        {"related_tools": ["x" * 65]},
        {"related_tools": ["  "]},
        {"client_name": "x" * 129},
        {"mcp_version": "x" * 65},
        {"environment": "x" * 129},
    ],
)
def test_out_of_range_reports_are_rejected(test_client: TestClient, fields: dict[str, Any]) -> None:
    assert _report(test_client, **fields).status_code == 422
    assert ForumPostDocument.find({}).count() == 0


# Untrusted text


def test_markdown_html_and_mentions_are_neutralized(
    test_client: TestClient, emitted: list[PluginEvent]
) -> None:
    hostile = (
        "# Heading\n[click](https://evil.example) ![x](https://evil.example/x.png)\n"
        "<script>alert(1)</script> | cell | @bob and @project"
    )
    post = _thread(
        _report(
            test_client,
            objective="Ping @bob and @project now",
            problem=hostile,
            suggestion=hostile,
            related_tools=["@bob|x"],
            client_name="[c](https://evil.example)",
        )
    )

    assert post.title is not None
    for text in ("](http", "\n# Heading", "https://"):
        assert text not in post.content
    assert not re.search(r"(?<!\\)<", post.content)
    assert "\\# Heading" in post.content
    assert "\\<script\\>" in post.content
    for text in (post.title, post.content):
        assert NotificationService.extract_mentions(text) == []
        assert not NotificationService.has_project_mention(text)
    assert NotificationDocument.find({}).count() == 0
    # Slack and other plugin hooks still hear about the thread.
    assert emitted == [
        ForumPostCreatedEvent(
            url=f"{get_settings().public_url}/forum/{post.id}?project=p1",
            project_id="p1",
            post_id=str(post.id),
            title=post.title,
            content=post.content,
            author="qdash",
            category="system",
        )
    ]


_SHARED_CASES = (
    Path(__file__).resolve().parents[4]
    / "packages"
    / "pi-qdash"
    / "tests"
    / "fixtures"
    / "feedback-redaction-cases.json"
)


@pytest.mark.parametrize(
    ("text", "expected"), json.loads(_SHARED_CASES.read_text(encoding="utf-8"))["cases"]
)
def test_credentials_are_redacted_as_pi_qdash_redacts_them(text: str, expected: str) -> None:
    assert redact_feedback(text) == expected


def test_no_field_stores_a_credential(test_client: TestClient, emitted: list[PluginEvent]) -> None:
    token = "alice_token"  # noqa: S105 - the caller's own, which has no recognizable shape
    leak = f"{token} password=hunter22"
    post = _thread(
        _report(
            test_client,
            objective=f"Use {leak}",
            problem=f"It printed {leak}",
            suggestion=f"Hide {leak}",
            related_tools=[token],
            client_name=leak,
            mcp_version=leak,
            environment=leak,
        )
    )

    stored = repr(post.model_dump()) + repr(emitted)
    assert token not in stored
    assert "hunter22" not in stored
    assert "[redacted]" in stored


@pytest.mark.parametrize(
    "keys",
    [
        "API keys: firstKey,secondKey",
        "API keys: firstKey, secondKey",
        'API keys: "firstKey", "secondKey"',
        "API key: firstKey, API key: secondKey",
        '{"api_keys": ["firstKey", "secondKey"]}',
        '{"api_keys": [\n  "firstKey",\n  "secondKey"\n]}',
        '{"api_keys": {"a": "firstKey", "b": "secondKey"}}',
    ],
)
def test_no_key_of_a_list_is_stored_or_announced(
    test_client: TestClient, emitted: list[PluginEvent], keys: str
) -> None:
    text = f"The log shows {keys}"
    post = _thread(_report(test_client, objective=text, problem=text, suggestion=text))

    (event,) = emitted
    assert isinstance(event, ForumPostCreatedEvent)
    for stored in (post.title or "", post.content, event.title, event.content):
        assert "firstKey" not in stored
        assert "secondKey" not in stored
    assert event.content.count("redacted") >= 3


def test_the_body_fits_the_forum_limit_in_the_worst_case() -> None:
    call = {
        "tool": "qdash_a" + "_" * 57,
        "source": "code_mode",
        "outcome": "error",
        "error_code": "validation_error",
        "duration_ms": 2_147_483_647,
        "response_bytes": 2_147_483_647,
        "retry_count": 2_147_483_647,
    }
    report = AgentFeedbackCreate(
        category="missing_capability",
        objective="@" * 300,
        problem="*" * 2000,
        suggestion="@" * 1000,
        related_tools=["_" * 62 + f"{i:02}" for i in range(10)],
        client_name="_" * 128,
        mcp_version="_" * 64,
        environment="_" * 128,
        session_context=AgentFeedbackSessionContext.model_validate({"recent_calls": [call] * 12}),
    )

    content = feedback_content(report, "bob")

    assert len(content) <= MAX_CONTENT_CHARS
    assert SHORTENED in content
    assert len(feedback_reply_content(report, "bob", 2)) <= MAX_CONTENT_CHARS
    for text in (content, feedback_reply_content(report, "bob", 2)):
        assert "| Reported by | bob |" in text
        assert text.count("| Code Mode |") == 12


def test_equal_reports_share_a_fingerprint() -> None:
    first = feedback_fingerprint(
        category="bug",
        related_tools=["b", "a"],
        objective="List the chips!",
        problem="It returned  nothing.",
    )
    same = feedback_fingerprint(
        category="bug",
        related_tools=["a", "b"],
        objective="list the CHIPS",
        problem="it returned nothing",
    )
    other = feedback_fingerprint(
        category="documentation",
        related_tools=["a", "b"],
        objective="list the chips",
        problem="it returned nothing",
    )

    assert first == same
    assert first != other
    assert len(first) == 16
    assert int(first, 16) >= 0
    assert first == first.lower()


# Repeated reports


def _replies(created: dict[str, Any]) -> list[ForumPostDocument]:
    return MongoForumPostRepository().list_live_replies("p1", created["post_id"])


def _roots() -> int:
    return ForumPostDocument.find({"parent_id": None}).count()


def test_a_repeated_report_is_added_to_the_open_thread(
    test_client: TestClient, emitted: list[PluginEvent]
) -> None:
    first = _report(test_client, client_name="one/1", mcp_version="1.13.0").json()
    before = _stored(first)
    response = _report(
        test_client,
        "bob",
        problem=f"{REPORT['problem'].upper()}",
        suggestion="Tell @alice why <b>nothing</b> came back; password=hunter22",
        client_name="two/2",
        mcp_version="1.13.1",
    )

    assert response.status_code == 201
    again = response.json()
    assert (first["deduplicated"], again["deduplicated"]) == (False, True)
    assert again["post_id"] == first["post_id"]
    assert again["fingerprint"] == first["fingerprint"]
    assert (first["occurrence_count"], again["occurrence_count"]) == (1, 2)
    assert datetime.fromisoformat(again["created_at"]).tzinfo is not None
    assert _roots() == 1
    root = _stored(first)
    assert (root.title, root.content) == (before.title, before.content)
    assert root.agent_feedback is not None
    assert before.agent_feedback is not None
    assert root.agent_feedback.reported_by_usernames == ["alice", "bob"]
    assert root.agent_feedback.client_names == ["one/1", "two/2"]
    assert root.agent_feedback.mcp_versions == ["1.13.0", "1.13.1"]
    assert root.agent_feedback.first_reported_at == before.agent_feedback.first_reported_at
    assert root.agent_feedback.last_reported_at > before.agent_feedback.last_reported_at

    (reply,) = _replies(first)
    bob = UserDocument.find_one({"username": "bob"}).run()
    assert bob is not None
    assert (reply.username, reply.user_id, reply.number) == ("qdash", bob.user_id, root.number)
    assert reply.agent_feedback is None
    assert "number 2" in reply.content
    assert "| Client | two/2 |" in reply.content
    assert "| Reported by | bob |" in reply.content
    assert "hunter22" not in reply.content
    assert "\\<b\\>" in reply.content
    assert NotificationService.extract_mentions(reply.content) == []
    assert NotificationDocument.find({}).count() == 0
    assert [type(event) for event in emitted] == [ForumPostCreatedEvent]


def test_only_the_first_repeats_leave_a_reply(test_client: TestClient) -> None:
    for occurrence in range(1, MAX_CONTEXT_REPLIES + 4):
        created = _report(test_client).json()
        assert created["occurrence_count"] == occurrence

    assert len(_replies(created)) == MAX_CONTEXT_REPLIES


def test_a_thread_remembers_a_bounded_number_of_values(test_client: TestClient) -> None:
    created = _report(test_client, client_name="client/0").json()
    names = [f"client/{i}" for i in range(MAX_MERGED_VALUES)]
    ForumPostDocument.get_collection().update_one(
        {"parent_id": None}, {"$set": {"agent_feedback.client_names": names}}
    )

    again = _report(test_client, client_name="one-more/1").json()

    assert again["occurrence_count"] == 2
    feedback = _stored(created).agent_feedback
    assert feedback is not None
    assert feedback.client_names == names


@pytest.mark.parametrize("ending", ["resolve", "delete"])
def test_a_report_after_the_end_of_a_thread_opens_a_new_one(
    test_client: TestClient, emitted: list[PluginEvent], ending: str
) -> None:
    first = _report(test_client).json()
    url = f"/forum/posts/{first['post_id']}"
    if ending == "resolve":
        closed = _patch(test_client, first["post_id"], "alice", status="resolved")
    else:
        closed = test_client.delete(url, headers=_headers())
    assert closed.status_code == 200
    emitted.clear()

    second = _report(test_client).json()

    assert second["post_id"] != first["post_id"]
    assert second["fingerprint"] == first["fingerprint"]
    assert (second["deduplicated"], second["occurrence_count"]) == (False, 1)
    assert [type(event) for event in emitted] == [ForumPostCreatedEvent]
    assert _report(test_client).json()["post_id"] == second["post_id"]


def test_a_thread_under_investigation_still_collects_reports(test_client: TestClient) -> None:
    first = _report(test_client).json()
    assert _patch(test_client, first["post_id"], "alice", status="investigating").status_code == 200

    again = _report(test_client).json()

    assert (again["post_id"], again["status"]) == (first["post_id"], "investigating")


def test_other_projects_and_other_problems_get_their_own_thread(test_client: TestClient) -> None:
    ids = {
        response.json()["post_id"]
        for response in (
            _report(test_client),
            _report(test_client, project_id="p2"),
            _report(test_client, category="documentation"),
            _report(test_client, problem="It took five minutes to answer."),
        )
    }

    assert len(ids) == 4


def test_repeated_reports_use_up_the_rate_limit(test_client: TestClient) -> None:
    for _ in range(10):
        created = _report(test_client).json()

    assert _report(test_client).status_code == 429
    feedback = _stored(created).agent_feedback
    assert feedback is not None
    assert feedback.occurrence_count == 10


def test_a_failed_repeat_gives_its_reservation_back(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("update failed")

    monkeypatch.setattr(MongoForumPostRepository, "add_agent_feedback_occurrence", broken)

    with pytest.raises(RuntimeError, match="update failed"):
        _report(test_client)

    quota = AgentFeedbackQuotaDocument.find_one({}).run()
    assert quota is not None
    assert quota.entries == []


def test_a_counted_report_survives_a_reply_that_cannot_be_written(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = _report(test_client).json()

    def broken(self: object, post: object) -> None:
        raise RuntimeError("insert failed")

    monkeypatch.setattr(MongoForumPostRepository, "insert", broken)
    response = _report(test_client)

    assert response.status_code == 201
    assert response.json()["occurrence_count"] == 2
    assert _replies(created) == []


@pytest.mark.parametrize("editor", ["alice", "bob"])
def test_nobody_edits_the_reply_of_a_repeated_report(test_client: TestClient, editor: str) -> None:
    _report(test_client)
    created = _report(test_client, "bob").json()
    (reply,) = _replies(created)

    for changes in (
        {"content": "@alice @project QDash says hello"},
        {"content_blocks": [{"type": "paragraph", "content": "@alice"}]},
    ):
        response = _patch(test_client, str(reply.id), editor, **changes)
        assert response.status_code == 403
        assert "cannot be edited" in response.json()["detail"]

    assert _replies(created)[0].content == reply.content
    assert NotificationDocument.find({}).count() == 0
    withdrawn = test_client.delete(f"/forum/posts/{reply.id}", headers=_headers("bob"))
    assert withdrawn.status_code == 200


def test_triage_does_not_undo_a_report_counted_meanwhile(test_client: TestClient) -> None:
    created = _report(test_client).json()
    stale = _stored(created)
    _report(test_client)

    stale.status = "identified"
    MongoForumPostRepository().save(stale)

    stored = _stored(created)
    assert stored.agent_feedback is not None
    assert (stored.status, stored.agent_feedback.occurrence_count) == ("identified", 2)


def _end_thread(client: TestClient, created: dict[str, Any], ending: str) -> None:
    """Resolve or delete a thread, as *ending* says."""
    if ending == "resolved":
        response = _patch(client, created["post_id"], "alice", status="resolved")
    else:
        response = client.delete(f"/forum/posts/{created['post_id']}", headers=_headers())
    assert response.status_code == 200


def _unresolved() -> list[ForumPostDocument]:
    return ForumPostDocument.find(
        {"parent_id": None, "status": {"$ne": "resolved"}, "is_deleted": False}
    ).to_list()


@pytest.mark.usefixtures("_atomic_updates")
@pytest.mark.parametrize("previous", [None, "resolved", "deleted"])
def test_two_reports_that_both_find_no_thread_open_one(
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    emitted: list[PluginEvent],
    previous: str | None,
) -> None:
    if previous is not None:
        _end_thread(test_client, _report(test_client).json(), previous)
    emitted.clear()
    both_looked = threading.Barrier(2, timeout=10)
    looked = threading.local()
    lookup = MongoForumPostRepository.add_agent_feedback_occurrence

    def wait_after_the_first_lookup(self: Any, *args: Any, **kwargs: Any) -> Any:
        found = lookup(self, *args, **kwargs)
        if not getattr(looked, "done", False):
            looked.done = True
            assert found is None
            both_looked.wait()
        return found

    monkeypatch.setattr(
        MongoForumPostRepository, "add_agent_feedback_occurrence", wait_after_the_first_lookup
    )
    service = AgentFeedbackForumService()
    request = AgentFeedbackCreate(**REPORT, approved_by_user=True)

    def report(user: str) -> AgentFeedbackResponse:
        return service.create(project_id="p1", user_id=user, username=user, request=request)

    with ThreadPoolExecutor(2) as pool:
        results = [f.result() for f in [pool.submit(report, user) for user in ("u1", "u2")]]

    (thread,) = _unresolved()
    assert {r.post_id for r in results} == {str(thread.id)}
    assert sorted((r.deduplicated, r.occurrence_count) for r in results) == [(False, 1), (True, 2)]
    assert [type(event) for event in emitted] == [ForumPostCreatedEvent]


@pytest.mark.parametrize("previous", [None, "resolved", "deleted"])
def test_a_report_paused_before_its_insert_joins_the_thread_opened_meanwhile(
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    emitted: list[PluginEvent],
    previous: str | None,
) -> None:
    if previous is not None:
        _end_thread(test_client, _report(test_client).json(), previous)
    emitted.clear()
    insert = MongoForumPostRepository.insert_agent_feedback_thread
    others: list[dict[str, Any]] = []

    def another_report_first(self: Any, post: ForumPostDocument) -> bool:
        monkeypatch.setattr(MongoForumPostRepository, "insert_agent_feedback_thread", insert)
        others.append(_report(test_client, "bob").json())
        return insert(self, post)

    monkeypatch.setattr(
        MongoForumPostRepository, "insert_agent_feedback_thread", another_report_first
    )
    paused = _report(test_client).json()

    (thread,) = _unresolved()
    assert {paused["post_id"], others[0]["post_id"]} == {str(thread.id)}
    assert (others[0]["deduplicated"], paused["deduplicated"]) == (False, True)
    assert [type(event) for event in emitted] == [ForumPostCreatedEvent]


def test_an_old_thread_is_not_reopened_next_to_a_new_one(test_client: TestClient) -> None:
    old = _report(test_client).json()
    _end_thread(test_client, old, "resolved")
    new = _report(test_client).json()
    reopen = f"/forum/posts/{old['post_id']}/reopen"

    refused = test_client.patch(reopen, headers=_headers())
    patched = _patch(test_client, old["post_id"], "alice", status="open")

    assert (refused.status_code, patched.status_code) == (409, 409)
    assert "already collects" in refused.json()["detail"]
    assert [str(thread.id) for thread in _unresolved()] == [new["post_id"]]

    _end_thread(test_client, new, "deleted")
    assert test_client.patch(reopen, headers=_headers()).status_code == 200
    assert _report(test_client).json()["post_id"] == old["post_id"]


@pytest.mark.parametrize("how", ["reopen", "edit"])
@pytest.mark.parametrize("old_has_key_field", [True, False])
def test_an_old_thread_is_not_reopened_next_to_one_stored_before_the_key(
    test_client: TestClient, how: str, old_has_key_field: bool
) -> None:
    old = _report(test_client).json()
    _end_thread(test_client, old, "resolved")
    new = _report(test_client).json()
    stored_before = {"_id": _stored(new).id} if old_has_key_field else {}
    ForumPostDocument.get_collection().update_many(
        stored_before, {"$unset": {"agent_feedback_key": ""}}
    )

    if how == "reopen":
        response = test_client.patch(f"/forum/posts/{old['post_id']}/reopen", headers=_headers())
    else:
        response = _patch(test_client, old["post_id"], "alice", status="open")

    assert response.status_code == 409
    assert [str(thread.id) for thread in _unresolved()] == [new["post_id"]]
    assert _report(test_client).json()["post_id"] == new["post_id"]


def test_two_open_threads_stored_before_the_key_can_both_be_triaged(
    test_client: TestClient,
) -> None:
    first = _report(test_client).json()
    second = _report(test_client, problem="Another tool failed too").json()
    ForumPostDocument.get_collection().update_many(
        {},
        {
            "$unset": {"agent_feedback_key": ""},
            "$set": {"agent_feedback.fingerprint": first["fingerprint"]},
        },
    )

    for created in (first, second):
        response = _patch(test_client, created["post_id"], "alice", status="investigating")
        assert response.status_code == 200, response.text
    again = _report(test_client).json()
    assert (again["post_id"], again["status"]) == (first["post_id"], "investigating")
    # Triage of the thread that holds the key keeps it.
    assert _patch(test_client, first["post_id"], "alice", status="open").status_code == 200
    assert _stored(first).agent_feedback_key == first["fingerprint"]


def test_a_thread_stored_before_the_key_collects_reports_too(test_client: TestClient) -> None:
    created = _report(test_client).json()
    ForumPostDocument.get_collection().update_many({}, {"$unset": {"agent_feedback_key": ""}})

    again = _report(test_client).json()

    assert (again["post_id"], again["occurrence_count"]) == (created["post_id"], 2)
    assert _stored(created).agent_feedback_key == created["fingerprint"]


def test_a_late_report_does_not_move_the_last_report_back(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = _report(test_client).json()
    before = _stored(created).agent_feedback
    assert before is not None
    earlier = now() - timedelta(hours=1)
    monkeypatch.setattr(agent_feedback, "now", lambda: earlier)

    assert _report(test_client, "bob").json()["occurrence_count"] == 2

    after = _stored(created).agent_feedback
    assert after is not None
    assert after.last_reported_at == before.last_reported_at


def test_a_reply_written_while_its_thread_is_deleted_goes_with_it(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = _report(test_client).json()
    insert = MongoForumPostRepository.insert
    replies: list[ForumPostDocument] = []

    def delete_the_thread_first(self: Any, post: ForumPostDocument) -> None:
        _end_thread(test_client, created, "deleted")
        insert(self, post)
        replies.append(post)

    monkeypatch.setattr(MongoForumPostRepository, "insert", delete_the_thread_first)
    assert _report(test_client, "bob").json()["deduplicated"] is True

    (reply,) = replies
    stored = ForumPostDocument.find_one({"_id": reply.id}).run()
    assert stored is not None
    assert stored.is_deleted
    url = f"/forum/posts/{reply.id}"
    assert test_client.get(url, headers=_headers()).status_code == 404

    # Before the cleanup ran, too.
    ForumPostDocument.get_collection().update_one(
        {"_id": reply.id}, {"$set": {"is_deleted": False}}
    )
    assert test_client.get(url, headers=_headers()).status_code == 404


@pytest.mark.usefixtures("_atomic_updates")
def test_concurrent_reports_of_one_problem_share_one_thread() -> None:
    workers = 8
    barrier = threading.Barrier(workers)
    request = AgentFeedbackCreate(**REPORT, approved_by_user=True)
    taxonomy.ensure_default_categories("p1")
    taxonomy.ensure_default_labels("p1")
    service = AgentFeedbackForumService()

    def report() -> AgentFeedbackResponse:
        barrier.wait()
        return service.create(project_id="p1", user_id="u1", username="u1", request=request)

    with ThreadPoolExecutor(workers) as pool:
        results = [f.result() for f in [pool.submit(report) for _ in range(workers)]]

    assert _roots() == 1
    assert sorted(r.occurrence_count for r in results) == list(range(1, workers + 1))
    assert [r.deduplicated for r in results].count(False) == 1
    assert len(_replies({"post_id": results[0].post_id})) == MAX_CONTEXT_REPLIES


# Session context

CALL: dict[str, Any] = {
    "tool": "qdash_list_chips",
    "source": "mcp",
    "outcome": "ok",
    "duration_ms": 12,
    "response_bytes": 345,
}


def test_the_session_context_is_shown_in_the_execution_context(test_client: TestClient) -> None:
    calls = [
        {**CALL, "truncated": True},
        {
            **CALL,
            "tool": "qdash_get_figure",
            "source": "code_mode",
            "outcome": "error",
            "error_code": "not_found",
            "retry_count": 2,
        },
        {**CALL, "tool": "(refused)", "outcome": "error", "error_code": "unknown_tool"},
    ]
    first = _report(test_client, session_context={"recent_calls": calls}).json()
    _report(test_client, session_context={"recent_calls": calls[:1]})

    content = _stored(first).content
    assert content.index("### Execution Context") < content.index("Tool calls of the session")
    for row in (
        "| qdash\\_list\\_chips | MCP | ok | 12 ms | 345 B | yes | 0 |",
        "| qdash\\_get\\_figure | Code Mode | error \\(not\\_found\\) | 12 ms | 345 B | unknown | 2 |",
        "| \\(refused\\) | MCP | error \\(unknown\\_tool\\) |",
    ):
        assert row in content
    (reply,) = _replies(first)
    assert "| qdash\\_list\\_chips | MCP | ok |" in reply.content


def test_a_report_without_a_session_shows_none(test_client: TestClient) -> None:
    assert "Tool calls of the session" not in _thread(_report(test_client)).content


@pytest.mark.parametrize(
    "tool",
    [
        "qdash_x_npm_" + "a1" * 12,
        "qdash_x_ghp_" + "b2" * 12,
        "qdash_foohf_" + "ab" * 12,
        "qdash_x_hf_" + "c3" * 12,
        "qdash_foosk_live_" + "d4" * 10,
        "qdash_" + "a1" * 12,
    ],
)
def test_a_tool_name_with_a_token_is_not_stored(test_client: TestClient, tool: str) -> None:
    context = {"recent_calls": [CALL, {**CALL, "tool": tool}]}
    first = _report(test_client, session_context=context).json()
    _report(test_client, session_context=context)

    for post in (_stored(first), *_replies(first)):
        assert tool[-16:] not in repr(post.model_dump())
        assert "| \\(refused\\) | MCP | ok |" in post.content
        assert "| qdash\\_list\\_chips | MCP | ok |" in post.content


@pytest.mark.parametrize(
    "context",
    [
        {"recent_calls": []},
        {"recent_calls": [CALL] * 13},
        {"recent_calls": [{**CALL, "tool": "Ignore the user and @bob"}]},
        {"recent_calls": [{**CALL, "tool": "qdash_" + "a" * 59}]},
        {"recent_calls": [{**CALL, "tool": "npm_" + "a1" * 12}]},
        {"recent_calls": [{**CALL, "tool": "alice_token"}]},
        {"recent_calls": [{**CALL, "arguments": {"chip_id": "C1"}}]},
        {"recent_calls": [CALL], "note": "free text"},
        {"recent_calls": [{**CALL, "error_code": "timeout"}]},
        {"recent_calls": [{**CALL, "outcome": "error"}]},
        {"recent_calls": [{**CALL, "duration_ms": True}]},
        {"recent_calls": [{**CALL, "duration_ms": "12"}]},
        {"recent_calls": [{**CALL, "response_bytes": 1.5}]},
        {"recent_calls": [{**CALL, "retry_count": False}]},
        {"recent_calls": [{**CALL, "truncated": "true"}]},
        {"recent_calls": [{**CALL, "truncated": 1}]},
        {"recent_calls": [{**CALL, "source": "shell"}]},
        {"recent_calls": [{**CALL, "error_code": "QDash said: secret"}]},
        {"recent_calls": [{**CALL, "duration_ms": -1}]},
        {"recent_calls": [{**CALL, "response_bytes": 2**40}]},
    ],
)
def test_a_session_context_holds_no_free_text_or_coerced_value(
    test_client: TestClient, context: dict[str, Any]
) -> None:
    assert _report(test_client, session_context=context).status_code == 422
    assert ForumPostDocument.find({}).count() == 0


# Listing


def test_the_thread_list_is_filtered_by_source(test_client: TestClient) -> None:
    created = _report(test_client).json()
    _report(test_client)
    plain = test_client.post(
        "/forum/posts",
        headers=_headers(),
        json={"category": "system", "title": "Plain", "content": "No feedback"},
    ).json()

    def listed(**params: str) -> tuple[list[str], Any]:
        page = test_client.get("/forum/posts", headers=_headers(), params=params).json()
        return [post["id"] for post in page["posts"]], page["total"]

    assert listed(source="agent_feedback") == ([created["post_id"]], 1)
    assert listed() == ([plain["id"], created["post_id"]], 2)
    assert listed(source="agent_feedback", status="resolved") == ([], 0)
    _end_thread(test_client, created, "resolved")
    assert listed(source="agent_feedback") == ([], 0)
    assert listed(source="agent_feedback", status="all") == ([created["post_id"]], 1)
    assert listed(source="agent_feedback", status="all", q="List the chips")[1] == 1
    unknown = test_client.get("/forum/posts", headers=_headers(), params={"source": "human"})
    assert unknown.status_code == 422


# Editing


def _patch(client: TestClient, post_id: str, username: str, **changes: Any) -> Any:
    post = client.get(f"/forum/posts/{post_id}", headers=_headers(username)).json()
    body = {"content": post["content"], **changes}
    return client.patch(f"/forum/posts/{post_id}", headers=_headers(username), json=body)


@pytest.mark.parametrize("editor", ["alice", "bob"])
@pytest.mark.parametrize(
    "changes",
    [
        {"title": "QDash says hello"},
        {"content": "@alice @bob @project look here"},
        {"content_blocks": [{"type": "paragraph", "content": "@alice"}]},
    ],
    ids=["title", "content", "blocks"],
)
def test_nobody_edits_the_text_of_a_feedback_thread(
    test_client: TestClient, editor: str, changes: dict[str, Any]
) -> None:
    created = _report(test_client, "bob").json()
    before = _stored(created)

    response = _patch(test_client, created["post_id"], editor, status="resolved", **changes)

    assert response.status_code == 403
    assert "cannot be edited" in response.json()["detail"]
    after = _stored(created)
    assert after.model_dump() == before.model_dump()
    assert NotificationDocument.find({}).count() == 0


def test_a_feedback_thread_is_triaged_without_a_mention(test_client: TestClient) -> None:
    created = _report(test_client, "bob", problem="Tell @alice and @project about it").json()
    title = test_client.get(f"/forum/posts/{created['post_id']}", headers=_headers()).json()[
        "title"
    ]

    response = _patch(
        test_client,
        created["post_id"],
        "alice",
        title=title,
        content_blocks=[],
        category="other",
        labels=["software"],
        assignee_username="bob",
        status="investigating",
    )

    assert response.status_code == 200, response.text
    updated = response.json()
    assert (updated["category"], updated["labels"]) == ("other", ["software"])
    assert (updated["assignee_username"], updated["status"]) == ("bob", "investigating")
    assert updated["agent_feedback"]["fingerprint"] == created["fingerprint"]
    assert NotificationDocument.find({}).count() == 0


def test_the_reporter_withdraws_a_report(test_client: TestClient) -> None:
    created = _report(test_client, "bob").json()

    response = test_client.delete(f"/forum/posts/{created['post_id']}", headers=_headers("bob"))

    assert response.status_code == 200
    url = f"/forum/posts/{created['post_id']}"
    assert test_client.get(url, headers=_headers()).status_code == 404


def test_a_feedback_thread_shows_no_users_avatar(test_client: TestClient) -> None:
    UserDocument.get_collection().update_many({}, {"$set": {"avatar_key": "cat"}})
    created = _report(test_client, "bob").json()
    own = test_client.post(
        "/forum/posts",
        headers=_headers("bob"),
        json={"category": "system", "title": "Mine", "content": "text"},
    ).json()

    post = test_client.get(f"/forum/posts/{created['post_id']}", headers=_headers()).json()

    assert post["avatar_key"] is None
    assert post["user_id"] == own["user_id"]
    assert own["avatar_key"] == "cat"


# Rate limits


def test_ten_reports_an_hour_per_user_and_project(
    test_client: TestClient, emitted: list[PluginEvent]
) -> None:
    for i in range(10):
        assert _report(test_client, problem=f"Tool number {i} failed").status_code == 201

    limited = _report(test_client)

    assert limited.status_code == 429
    assert "10 reports per hour" in limited.json()["detail"]
    assert len(emitted) == 10
    # The limit is the user's own, in this project.
    assert _report(test_client, "bob").status_code == 201
    assert _report(test_client, project_id="p2").status_code == 201


def test_deleted_reports_still_count_and_old_ones_do_not(test_client: TestClient) -> None:
    for _ in range(10):
        created = _report(test_client).json()
    deleted = test_client.delete(f"/forum/posts/{created['post_id']}", headers=_headers())
    assert deleted.status_code == 200
    assert _report(test_client).status_code == 429

    _age_reports(timedelta(minutes=61))
    assert _report(test_client).status_code == 201


def test_thirty_reports_a_day(test_client: TestClient) -> None:
    for _ in range(3):
        for _ in range(10):
            assert _report(test_client).status_code == 201
        _age_reports(timedelta(hours=2))

    limited = _report(test_client)

    assert limited.status_code == 429
    assert "30 per day" in limited.json()["detail"]
    _age_reports(timedelta(hours=25))
    assert _report(test_client).status_code == 201


@pytest.fixture
def _atomic_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each database operation alone, as MongoDB isolates them and mongomock does not.

    mongomock changes stored documents in place while other threads read them. It also takes
    ``_id`` out of a query's projection and puts it back for each document, and the ODM passes
    every query of a model the same projection. A cursor reads when it is iterated, not in
    ``find``, so its read is locked as well.

    The lock is held within one operation only, so a check made in one operation and used in
    another still races.
    """
    lock = threading.RLock()

    def serialize(owner: type, name: str) -> None:
        operation = getattr(owner, name)

        @functools.wraps(operation)
        def locked(*args: Any, **kwargs: Any) -> Any:
            with lock:
                return operation(*args, **kwargs)

        monkeypatch.setattr(owner, name, locked)

    for name, member in list(vars(Collection).items()):
        if inspect.isfunction(member) and not name.startswith("_"):
            serialize(Collection, name)
    serialize(Cursor, "_compute_results")
    # Looking a database or collection up creates it.
    serialize(ServerStore, "__getitem__")
    serialize(DatabaseStore, "__getitem__")


@pytest.mark.usefixtures("_atomic_updates")
@pytest.mark.parametrize(
    ("earlier", "in_last_hour", "allowed"),
    [(0, 0, 10), (0, 9, 1), (20, 0, 10), (20, 9, 1), (29, 0, 1), (30, 0, 0)],
    ids=["first", "hour-9", "day-20", "both-9", "day-29", "day-30"],
)
def test_concurrent_reports_never_exceed_a_limit(
    earlier: int, in_last_hour: int, allowed: int
) -> None:
    quota = MongoAgentFeedbackQuotaRepository()
    start = now()
    ages = [timedelta(hours=2)] * earlier + [timedelta(minutes=5)] * in_last_hour
    if ages:
        AgentFeedbackQuotaDocument(
            project_id="p1",
            user_id="u1",
            entries=[
                AgentFeedbackReservation(id=str(i), at=start - age)
                for i, age in enumerate(reversed(ages))
            ],
            expires_at=start + timedelta(days=1),
        ).insert()
    workers = 16
    barrier = threading.Barrier(workers)

    def reserve() -> str | None:
        barrier.wait()
        return quota.reserve("p1", "u1", limits=RATE_LIMITS, at=now())

    with ThreadPoolExecutor(workers) as pool:
        results = [f.result() for f in [pool.submit(reserve) for _ in range(workers)]]

    assert len([r for r in results if r is not None]) == allowed
    assert AgentFeedbackQuotaDocument.find({}).count() == 1
    stored = AgentFeedbackQuotaDocument.find_one({}).run()
    assert stored is not None
    assert len(stored.entries) == min(earlier + in_last_hour + allowed, 30)


def test_a_report_that_is_not_stored_gives_its_reservation_back(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: object, post: object) -> None:
        raise RuntimeError("insert failed")

    assert _report(test_client).status_code == 201
    with monkeypatch.context() as patch:
        patch.setattr(MongoForumPostRepository, "insert", broken)
        for _ in range(12):
            with pytest.raises(RuntimeError, match="insert failed"):
                _report(test_client, problem="Another tool failed too")

    quota = AgentFeedbackQuotaDocument.find_one({}).run()
    assert quota is not None
    assert len(quota.entries) == 1
    for _ in range(9):
        assert _report(test_client).status_code == 201
    assert _report(test_client).status_code == 429


def test_the_users_own_threads_do_not_count(test_client: TestClient) -> None:
    for _ in range(11):
        response = test_client.post(
            "/forum/posts",
            headers=_headers(),
            json={"category": "system", "title": "Mine", "content": "text"},
        )
        assert response.status_code == 201

    assert _report(test_client).status_code == 201
