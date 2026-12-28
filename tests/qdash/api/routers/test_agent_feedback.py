"""Tests of the agent feedback routes: the user's policy, and the Forum thread of a report."""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import mongomock
import pytest

from qdash.api.schemas.forum import AgentFeedbackCreate
from qdash.api.services.forum import notifications as forum_notifications
from qdash.api.services.forum import taxonomy
from qdash.api.services.forum.agent_feedback import (
    RATE_LIMITS,
    SHORTENED,
    feedback_content,
    feedback_fingerprint,
    redact_feedback,
)
from qdash.api.services.forum.agent_threads import MAX_CONTENT_CHARS
from qdash.api.services.notification_service import NotificationService
from qdash.common.utils.datetime import now
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.agent_feedback_quota import (
    AgentFeedbackQuotaDocument,
    AgentFeedbackReservation,
)
from qdash.dbmodel.forum import ForumCategoryDocument, ForumPostDocument
from qdash.dbmodel.notification import NotificationDocument
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.user import UserDocument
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
    created = _report(test_client).json()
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
    report = AgentFeedbackCreate(
        category="missing_capability",
        objective="@" * 300,
        problem="*" * 2000,
        suggestion="@" * 1000,
        related_tools=["_" * 62 + f"{i:02}" for i in range(10)],
        client_name="_" * 128,
        mcp_version="_" * 64,
        environment="_" * 128,
    )

    content = feedback_content(report, "bob")

    assert len(content) <= MAX_CONTENT_CHARS
    assert SHORTENED in content
    assert "| Reported by | bob |" in content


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
    for _ in range(10):
        assert _report(test_client).status_code == 201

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
    """Apply each single update atomically, as MongoDB does and mongomock does not.

    Nothing else is serialized, so a check made in one operation and used in another still races.
    """
    lock = threading.Lock()
    update = mongomock.Collection._update

    def locked(self: Any, *args: Any, **kwargs: Any) -> Any:
        with lock:
            return update(self, *args, **kwargs)

    monkeypatch.setattr(mongomock.Collection, "_update", locked)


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
                _report(test_client)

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
