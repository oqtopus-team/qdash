"""Tests of the MCP usage routes: what is counted, what is never stored, and who reads it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pymongo.errors import DuplicateKeyError

from qdash.api.services import mcp_usage
from qdash.datamodel.mcp_usage import OVERSIZED_RESPONSE_BYTES
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.workspace.mcp_usage import McpToolUsageBucketDocument

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

EVENTS_URL = "/mcp-usage/events"
SUMMARY_URL = "/mcp-usage/summary"
# Yesterday: mongomock drops what the TTL index expires by the real clock.
HOUR = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
NOW = HOUR + timedelta(minutes=34, seconds=56)
OK: dict[str, Any] = {
    "tool": "qdash_list_chips",
    "source": "mcp",
    "outcome": "ok",
    "duration_ms": 100,
    "response_bytes": 1000,
    "truncated": False,
}
FAILED: dict[str, Any] = {
    **OK,
    "outcome": "error",
    "error_code": "timeout",
    "response_bytes": 50,
    "truncated": None,
}
# The MCP server applies the same rules before it logs or reports (test/metadata.test.mjs there).
METADATA_CASES: dict[str, list[dict[str, Any]]] = json.loads(
    (
        Path(__file__).parents[4] / "packages/qdash-mcp/test/fixtures/usage-metadata-cases.json"
    ).read_text(encoding="utf-8")
)
MEMBERS = {
    "p1": {"alice": ProjectRole.OWNER, "erin": ProjectRole.EDITOR, "bob": ProjectRole.VIEWER},
    "p2": {"alice": ProjectRole.OWNER},
}


@pytest.fixture(autouse=True)
def _projects(init_db: object) -> None:
    ids = {name: _insert_user(name) for name in ("alice", "erin", "bob", "carol")}
    for project_id, members in MEMBERS.items():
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


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """The current time of the service, which a test may replace."""
    moments = [NOW]
    monkeypatch.setattr(mcp_usage, "now", lambda: moments[0])
    return moments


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


def _post(
    client: TestClient,
    *events: dict[str, Any],
    username: str = "bob",
    project_id: str = "p1",
    **fields: Any,
) -> Any:
    body = {"mcp_version": "1.13.0", "client_name": "codex", "events": list(events), **fields}
    return client.post(EVENTS_URL, headers=_headers(username, project_id), json=body)


def _record(client: TestClient, *events: dict[str, Any], **fields: Any) -> None:
    response = _post(client, *events, **fields)
    assert response.status_code == 204, response.text


def _summary(client: TestClient, project_id: str = "p1", **params: Any) -> Any:
    response = client.get(SUMMARY_URL, headers=_headers(project_id=project_id), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _buckets() -> list[McpToolUsageBucketDocument]:
    return McpToolUsageBucketDocument.find({}).to_list()


# Recording


def test_a_batch_is_added_up_in_the_hour_it_arrives(test_client: TestClient) -> None:
    _record(
        test_client,
        OK,
        {**OK, "duration_ms": 300, "truncated": True, "response_bytes": OVERSIZED_RESPONSE_BYTES},
        {**OK, "response_bytes": OVERSIZED_RESPONSE_BYTES - 1, "truncated": None},
        FAILED,
        {**FAILED, "error_code": "not_found", "retry_count": 3},
    )

    (bucket,) = _buckets()
    assert bucket.model_dump(exclude={"id"}) == {
        "project_id": "p1",
        "bucket_start": HOUR.replace(tzinfo=None),
        "tool": "qdash_list_chips",
        "source": "mcp",
        "mcp_version": "1.13.0",
        "client_name": "codex",
        "call_count": 5,
        "error_count": 2,
        "error_counts": {"timeout": 1, "not_found": 1},
        "truncated_count": 1,
        "truncation_known_count": 2,
        "oversized_count": 1,
        "retry_count": 1,
        "total_duration_ms": 700,
        "max_duration_ms": 300,
        "total_response_bytes": 1000 + 2 * OVERSIZED_RESPONSE_BYTES - 1 + 100,
        "max_response_bytes": OVERSIZED_RESPONSE_BYTES,
    }


def test_later_batches_add_to_the_bucket(test_client: TestClient) -> None:
    for duration in (100, 900, 200):
        _record(test_client, {**OK, "duration_ms": duration}, FAILED, client_name=None)

    (bucket,) = _buckets()
    assert bucket.client_name is None
    assert (bucket.call_count, bucket.error_counts) == (6, {"timeout": 3})
    assert (bucket.total_duration_ms, bucket.max_duration_ms) == (1500, 900)


def test_each_hour_tool_source_version_client_and_project_has_its_bucket(
    test_client: TestClient, clock: list[datetime]
) -> None:
    _record(test_client, OK, {**OK, "source": "code_mode"}, {**OK, "tool": "qdash_get_flow"})
    _record(test_client, OK, mcp_version="1.14.0")
    _record(test_client, OK, client_name="claude-code")
    _record(test_client, OK, username="alice", project_id="p2")
    clock[0] = NOW + timedelta(hours=1)
    _record(test_client, OK)

    buckets = _buckets()
    assert len(buckets) == 7
    assert {bucket.call_count for bucket in buckets} == {1}


def test_a_bucket_inserted_meanwhile_is_updated(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    collection = McpToolUsageBucketDocument.get_collection()
    update_one = collection.update_one
    calls: list[object] = []

    def lose_the_first_race(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        if len(calls) == 1:
            raise DuplicateKeyError("E11000")
        return update_one(*args, **kwargs)

    monkeypatch.setattr(collection, "update_one", lose_the_first_race)
    _record(test_client, OK)

    (bucket,) = _buckets()
    assert bucket.call_count == 1


@pytest.mark.parametrize(
    "event",
    [
        {**OK, "arguments": {"chip_id": "private"}},
        {**OK, "error_message": "private"},
        {**OK, "username": "bob"},
        {**OK, "tool": "private_tool"},
        {**OK, "tool": "qdash_List"},
        {**OK, "source": "pi"},
        {**OK, "outcome": "error"},
        {**OK, "error_code": "timeout"},
        {**FAILED, "error_code": "private text"},
        {**OK, "duration_ms": "100"},
        {**OK, "duration_ms": 1.5},
        {**OK, "duration_ms": -1},
        {**OK, "response_bytes": True},
        {**OK, "response_bytes": 2**31},
        {**OK, "truncated": "yes"},
        {**OK, "truncated": 1},
        # A failed call returned no data that could be cut.
        {**FAILED, "truncated": True},
        {**FAILED, "truncated": False},
    ],
)
def test_an_event_holds_nothing_but_the_documented_facts(
    test_client: TestClient, event: dict[str, Any]
) -> None:
    assert _post(test_client, event).status_code == 422
    assert _buckets() == []


@pytest.mark.parametrize(
    "fields",
    [
        {"events": []},
        {"events": [OK] * 101},
        {"project_id": "p2"},
        {"mcp_version": "a version"},
        {"mcp_version": ""},
        {"mcp_version": "1.0.0-" + "a.b." * 20 + "c"},
        {"client_name": "x" * 129},
    ],
)
def test_a_batch_is_strict_and_bounded(test_client: TestClient, fields: dict[str, Any]) -> None:
    body = {"mcp_version": "1.13.0", "events": [OK], **fields}
    response = test_client.post(EVENTS_URL, headers=_headers(), json=body)
    assert response.status_code == 422
    assert _buckets() == []


def test_a_full_batch_is_accepted(test_client: TestClient) -> None:
    _record(test_client, *[OK] * 100)
    assert _summary(test_client)["totals"]["call_count"] == 100


def test_a_failed_call_without_truncation_is_counted_as_unknown(test_client: TestClient) -> None:
    _record(test_client, FAILED, {**OK, "truncated": True})
    totals = _summary(test_client)["totals"]
    assert (totals["call_count"], totals["truncated_count"]) == (2, 1)
    assert totals["truncation_known_count"] == 1


@pytest.mark.parametrize("number", ["1e9999", "-1e9999", "NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("field", ["duration_ms", "response_bytes", "retry_count"])
def test_a_number_that_is_not_finite_is_a_validation_error(
    test_client: TestClient, field: str, number: str
) -> None:
    body = json.dumps({"mcp_version": "1.13.0", "events": [{**OK, field: "NUMBER"}]})
    response = test_client.post(
        EVENTS_URL,
        headers={**_headers(), "Content-Type": "application/json"},
        content=body.replace('"NUMBER"', number),
    )

    assert response.status_code == 422, response.text
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "events", 0, field]
    assert error["input"] in {"nan", "inf", "-inf"}
    assert _buckets() == []


@pytest.mark.parametrize(
    ("field", "text", "stored"),
    [
        (field, case["input"], case["stored"])
        for field in METADATA_CASES
        for case in METADATA_CASES[field]
    ],
)
def test_metadata_is_stored_only_in_its_expected_form(
    test_client: TestClient, field: str, text: str, stored: str | None
) -> None:
    response = (
        _post(test_client, {**OK, "tool": text})
        if field == "tool"
        else _post(test_client, OK, **{field: text})
    )

    buckets = _buckets()
    if response.status_code == 422:
        assert stored != text
        assert buckets == []
        return
    assert response.status_code == 204, response.text
    (bucket,) = buckets
    assert getattr(bucket, field) == stored
    if stored != text.strip() and text.strip() != "":
        assert text not in repr(bucket.model_dump())


def test_the_callers_token_is_stored_in_no_field(test_client: TestClient) -> None:
    user = UserDocument.find_one({"username": "bob"}).run()
    assert user is not None
    # Short, lower-case, and without a digit, so that only knowing it tells it apart.
    user.access_token = "qdash_" + "opaque"
    user.save()
    headers = {"Authorization": f"Bearer {user.access_token}", "X-Project-Id": "p1"}

    for event, fields in (
        ({**OK, "tool": user.access_token}, {}),
        (OK, {"client_name": user.access_token}),
        (OK, {"mcp_version": f"1.0.0-{user.access_token.replace('_', '-')}"}),
    ):
        body = {"mcp_version": "1.13.0", "events": [event], **fields}
        response = test_client.post(EVENTS_URL, headers=headers, json=body)
        assert response.status_code == 204, response.text

    assert user.access_token not in repr([bucket.model_dump() for bucket in _buckets()])


# Access


@pytest.mark.parametrize(
    ("username", "events_status", "summary_status"),
    [("alice", 204, 200), ("erin", 204, 403), ("bob", 204, 403), ("carol", 403, 403)],
)
def test_members_report_and_only_owners_read(
    test_client: TestClient, username: str, events_status: int, summary_status: int
) -> None:
    assert _post(test_client, OK, username=username).status_code == events_status
    response = test_client.get(SUMMARY_URL, headers=_headers(username))
    assert response.status_code == summary_status


def test_both_routes_need_a_user(test_client: TestClient) -> None:
    headers = {"X-Project-Id": "p1"}
    body = {"mcp_version": "1.13.0", "events": [OK]}
    assert test_client.post(EVENTS_URL, headers=headers, json=body).status_code == 401
    assert test_client.get(SUMMARY_URL, headers=headers).status_code == 401


def test_a_summary_covers_its_project_only(test_client: TestClient) -> None:
    _record(test_client, OK, client_name="p1-client")
    _record(test_client, FAILED, FAILED, username="alice", project_id="p2", client_name="p2-client")

    first, second = _summary(test_client), _summary(test_client, "p2")

    assert (first["totals"]["call_count"], first["totals"]["error_count"]) == (1, 0)
    assert first["items"][0]["client_names"] == ["p1-client"]
    assert (second["totals"]["call_count"], second["totals"]["error_count"]) == (2, 2)
    assert second["items"][0]["client_names"] == ["p2-client"]


# Summary


def test_a_summary_gives_counts_with_their_denominators(test_client: TestClient) -> None:
    _record(test_client, OK, {**OK, "truncated": True, "duration_ms": 200}, client_name="codex")
    _record(test_client, FAILED, client_name="claude-code")
    _record(test_client, {**OK, "source": "code_mode", "response_bytes": 70_000}, client_name=None)

    counts = {
        "call_count": 3,
        "error_count": 1,
        "error_counts": {"timeout": 1},
        "truncated_count": 1,
        "truncation_known_count": 2,
        "oversized_count": 0,
        "retry_count": 0,
        "avg_duration_ms": pytest.approx(400 / 3),
        "max_duration_ms": 200,
        "avg_response_bytes": pytest.approx(2050 / 3),
        "max_response_bytes": 1000,
    }
    assert _summary(test_client) == {
        "window_start": _iso(HOUR - timedelta(days=7)),
        "window_end": _iso(NOW),
        "oversized_threshold_bytes": 65_536,
        "totals": {
            **counts,
            "call_count": 4,
            "truncation_known_count": 3,
            "oversized_count": 1,
            "avg_duration_ms": 125.0,
            "avg_response_bytes": 18_012.5,
            "max_response_bytes": 70_000,
        },
        "items": [
            {
                **counts,
                "tool": "qdash_list_chips",
                "source": "mcp",
                "mcp_version": "1.13.0",
                "client_names": ["claude-code", "codex"],
            },
            {
                "call_count": 1,
                "error_count": 0,
                "error_counts": {},
                "truncated_count": 0,
                "truncation_known_count": 1,
                "oversized_count": 1,
                "retry_count": 0,
                "avg_duration_ms": 100.0,
                "max_duration_ms": 100,
                "avg_response_bytes": 70_000.0,
                "max_response_bytes": 70_000,
                "tool": "qdash_list_chips",
                "source": "code_mode",
                "mcp_version": "1.13.0",
                "client_names": [],
            },
        ],
        "total_items": 2,
        "has_more": False,
    }


def test_a_window_without_calls_has_no_averages(test_client: TestClient) -> None:
    summary = _summary(test_client)
    assert summary["items"] == []
    assert summary["totals"]["call_count"] == 0
    for name in ("avg_duration_ms", "max_duration_ms", "avg_response_bytes", "max_response_bytes"):
        assert summary["totals"][name] is None


@pytest.mark.parametrize(
    ("params", "clients"),
    [
        ({}, {"now", "6d"}),
        ({"days": 1}, {"now"}),
        ({"days": 90}, {"now", "6d", "30d"}),
        ({"since": _iso(HOUR - timedelta(days=40))}, {"now", "6d", "30d"}),
        ({"until": _iso(HOUR)}, {"6d"}),
        ({"until": _iso(HOUR + timedelta(seconds=1))}, {"now", "6d"}),
        (
            {
                "since": _iso(HOUR + timedelta(minutes=30)),
                "until": _iso(HOUR + timedelta(hours=1)),
            },
            {"now"},
        ),
        # Without an offset the time is UTC; with one it is converted.
        ({"since": HOUR.replace(tzinfo=None).isoformat()}, {"now"}),
        ({"since": HOUR.astimezone(timezone(timedelta(hours=9))).isoformat()}, {"now"}),
        (
            {
                "since": _iso(HOUR - timedelta(days=9)),
                "until": _iso(HOUR - timedelta(days=5)),
                "days": 90,
            },
            {"6d"},
        ),
    ],
)
def test_the_window_covers_full_hours(
    test_client: TestClient, clock: list[datetime], params: dict[str, Any], clients: set[str]
) -> None:
    for client, age in (("now", 0), ("6d", 6), ("30d", 30)):
        clock[0] = NOW - timedelta(days=age)
        _record(test_client, OK, client_name=f"at-{client}")
    clock[0] = NOW

    items = _summary(test_client, **params)["items"]
    assert {name.removeprefix("at-") for item in items for name in item["client_names"]} == clients


@pytest.mark.parametrize(
    ("minutes", "covered_hours"), [((0, 60), (0, 1)), ((20, 80), (0, 2)), ((20, 40), (0, 1))]
)
def test_the_summary_names_the_window_it_covers(
    test_client: TestClient, minutes: tuple[int, int], covered_hours: tuple[int, int]
) -> None:
    day = HOUR - timedelta(days=1)
    since, until = (_iso(day + timedelta(minutes=offset)) for offset in minutes)
    summary = _summary(test_client, since=since, until=until)
    assert [summary["window_start"], summary["window_end"]] == [
        _iso(day + timedelta(hours=offset)) for offset in covered_hours
    ]


@pytest.mark.parametrize(("since", "until"), [(1, 2), (0, 1), (1, 120), (60 * 24, 60 * 48)])
def test_a_window_that_has_not_begun_is_empty(
    test_client: TestClient, since: int, until: int
) -> None:
    # Same hour as now, so the hour's bucket holds calls from before the window.
    _record(test_client, *[OK] * 60)
    window = [_iso(NOW + timedelta(minutes=offset)) for offset in (since, until)]

    summary = _summary(test_client, since=window[0], until=window[1])

    assert [summary["window_start"], summary["window_end"]] == window
    assert (summary["items"], summary["total_items"], summary["has_more"]) == ([], 0, False)
    totals = summary["totals"]
    assert (totals["call_count"], totals["error_counts"]) == (0, {})
    assert totals["avg_duration_ms"] is None
    assert totals["max_response_bytes"] is None


def test_a_window_that_extends_into_the_future_ends_now(test_client: TestClient) -> None:
    _record(test_client, OK)
    since, until = (_iso(NOW + timedelta(minutes=offset)) for offset in (-1, 60 * 24))

    summary = _summary(test_client, since=since, until=until)

    assert (summary["window_start"], summary["window_end"]) == (_iso(HOUR), _iso(NOW))
    assert summary["totals"]["call_count"] == 1


def test_filters_select_calls(test_client: TestClient) -> None:
    _record(test_client, OK, {**OK, "source": "code_mode"}, {**OK, "tool": "(refused)"})
    _record(test_client, OK, mcp_version="1.14.0")

    def selected(**params: Any) -> list[tuple[str, str, str]]:
        summary = _summary(test_client, **params)
        items = summary["items"]
        assert summary["totals"]["call_count"] == sum(item["call_count"] for item in items)
        return [(item["tool"], item["source"], item["mcp_version"]) for item in items]

    assert len(selected(source="all")) == 4
    assert selected(source="code_mode") == [("qdash_list_chips", "code_mode", "1.13.0")]
    assert selected(mcp_version="1.14.0") == [("qdash_list_chips", "mcp", "1.14.0")]
    assert selected(tool="(refused)") == [("(refused)", "mcp", "1.13.0")]
    assert selected(tool="qdash_list_chips", source="mcp", mcp_version="1.13.0") == [
        ("qdash_list_chips", "mcp", "1.13.0")
    ]


@pytest.mark.parametrize(
    ("sort_by", "order"),
    [
        (None, ["failing", "big", "busy", "cut"]),
        ("errors", ["failing", "big", "busy", "cut"]),
        ("truncation", ["cut", "failing", "big", "busy"]),
        ("oversized", ["big", "busy", "cut", "failing"]),
        ("calls", ["big", "busy", "cut", "failing"]),
        ("max_response_bytes", ["big", "busy", "cut", "failing"]),
    ],
)
def test_items_are_ranked_then_by_calls_and_name(
    test_client: TestClient, sort_by: str | None, order: list[str]
) -> None:
    def calls(name: str, count: int, **fields: Any) -> list[dict[str, Any]]:
        return [{**OK, "tool": f"qdash_{name}", **fields}] * count

    failed = {"outcome": "error", "error_code": "timeout", "truncated": None}
    _record(test_client, *calls("busy", 5), *calls("cut", 1), *calls("cut", 2, truncated=True))
    _record(test_client, *calls("big", 4), *calls("big", 1, response_bytes=100_000))
    _record(test_client, *calls("failing", 1, truncated=True), *calls("failing", 2, **failed))

    params = {"sort_by": sort_by} if sort_by is not None else {}
    items = _summary(test_client, **params)["items"]

    assert [item["tool"].removeprefix("qdash_") for item in items] == order


def test_a_limited_summary_says_so_and_still_totals_every_call(test_client: TestClient) -> None:
    _record(test_client, *[{**OK, "tool": f"qdash_t{i}"} for i in range(5)])

    summary = _summary(test_client, limit=2)

    assert [item["tool"] for item in summary["items"]] == ["qdash_t0", "qdash_t1"]
    assert (summary["total_items"], summary["has_more"]) == (5, True)
    assert summary["totals"]["call_count"] == 5


def test_an_item_names_a_bounded_number_of_clients(test_client: TestClient) -> None:
    for index in range(25):
        _record(test_client, OK, client_name=f"client-{index:02}")

    (item,) = _summary(test_client)["items"]
    assert item["client_names"] == [f"client-{index:02}" for index in range(20)]
    assert item["call_count"] == 25


@pytest.mark.parametrize(
    ("params", "status_code"),
    [
        ({"days": 0}, 422),
        ({"days": 91}, 422),
        ({"limit": 0}, 422),
        ({"limit": 101}, 422),
        ({"sort_by": "tool"}, 422),
        ({"source": "pi"}, 422),
        ({"tool": "private"}, 422),
        ({"since": "yesterday"}, 422),
        ({"since": _iso(HOUR), "until": _iso(HOUR)}, 400),
        ({"since": _iso(NOW + timedelta(days=1))}, 400),
        ({"until": "0001-01-01T00:00:00Z"}, 400),
        ({"until": "9999-12-31T23:59:59-05:00"}, 400),
    ],
)
def test_invalid_queries_are_rejected(
    test_client: TestClient, params: dict[str, Any], status_code: int
) -> None:
    response = test_client.get(SUMMARY_URL, headers=_headers(), params=params)
    assert response.status_code == status_code, response.text
