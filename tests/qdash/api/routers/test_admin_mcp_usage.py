"""Tests of the admin MCP usage routes: who reads them, and what they add up over time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.services import mcp_usage
from qdash.datamodel.mcp_usage import OVERSIZED_RESPONSE_BYTES
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.workspace.mcp_usage import McpToolUsageBucketDocument

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

SUMMARY_URL = "/admin/mcp-usage/summary"
TIMESERIES_URL = "/admin/mcp-usage/timeseries"
# Yesterday: mongomock drops what the TTL index expires by the real clock.
HOUR = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
DAY = HOUR.replace(hour=0)
NOW = HOUR + timedelta(minutes=34, seconds=56)
IDLE = {
    "calls": 0,
    "errors": 0,
    "truncated": 0,
    "truncation_checked": 0,
    "oversized": 0,
    "retry_count": 0,
    "mean_duration_ms": None,
    "max_response_bytes": 0,
}


@pytest.fixture(autouse=True)
def _users_and_projects(init_db: object) -> None:
    owner_id = _insert_user("owner")
    _insert_user("admin", SystemRole.ADMIN)
    for project_id in ("p1", "p2"):
        ProjectDocument(
            project_id=project_id,
            name=project_id,
            owner_user_id=owner_id,
            owner_username="owner",
        ).insert()
        ProjectMembershipDocument(
            project_id=project_id,
            user_id=owner_id,
            username="owner",
            role=ProjectRole.OWNER,
            status="active",
        ).insert()


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_usage, "now", lambda: NOW)


def _insert_user(username: str, role: SystemRole = SystemRole.USER) -> str:
    user = UserDocument(
        username=username,
        hashed_password="hashed",
        access_token=f"{username}_token",
        system_role=role,
        system_info=SystemInfoModel(),
    )
    user.insert()
    return user.user_id


def _bucket(hour: datetime = HOUR, project_id: str = "p1", **fields: Any) -> None:
    values = {
        "tool": "qdash_list_chips",
        "source": "mcp",
        "mcp_version": "1.13.0",
        "client_name": "codex",
        "call_count": 1,
        "error_count": 0,
        "error_counts": {},
        "truncated_count": 0,
        "truncation_known_count": 0,
        "oversized_count": 0,
        "retry_count": 0,
        "total_duration_ms": 100,
        "max_duration_ms": 100,
        "total_response_bytes": 1000,
        "max_response_bytes": 1000,
        **fields,
    }
    McpToolUsageBucketDocument(project_id=project_id, bucket_start=hour, **values).insert()


def _headers(username: str = "admin") -> dict[str, str]:
    return {"Authorization": f"Bearer {username}_token"}


def _get(client: TestClient, url: str, **params: Any) -> Any:
    response = client.get(url, headers=_headers(), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _calls(series: dict[str, Any]) -> dict[str, int]:
    return {point["bucket_start"]: point["calls"] for point in series["points"] if point["calls"]}


# Access


@pytest.mark.parametrize("url", [SUMMARY_URL, TIMESERIES_URL])
@pytest.mark.parametrize("params", [{}, {"project_id": "p1"}])
def test_only_admins_read_usage(test_client: TestClient, url: str, params: dict[str, str]) -> None:
    # The owner of p1 is no admin, and the admin is no member of it.
    owner = test_client.get(url, headers=_headers("owner"), params=params)
    assert owner.status_code == 403
    assert test_client.get(url, headers=_headers("admin"), params=params).status_code == 200
    assert test_client.get(url, params=params).status_code == 401


def test_the_project_route_still_needs_the_owner(test_client: TestClient) -> None:
    def status_code(username: str) -> int:
        headers = {**_headers(username), "X-Project-Id": "p1"}
        return test_client.get("/mcp-usage/summary", headers=headers).status_code

    assert status_code("owner") == 200
    assert status_code("admin") == 403


# Projects and filters


def test_usage_covers_every_project_or_one(test_client: TestClient) -> None:
    _bucket(project_id="p1", call_count=2, client_name="codex")
    _bucket(project_id="p2", call_count=3, client_name="claude-code")

    for params, calls, clients in (
        ({}, 5, ["claude-code", "codex"]),
        ({"project_id": "p1"}, 2, ["codex"]),
        ({"project_id": "p2"}, 3, ["claude-code"]),
        ({"project_id": "p3"}, 0, []),
    ):
        summary = _get(test_client, SUMMARY_URL, **params)
        assert summary["totals"]["call_count"] == calls
        assert [item["client_names"] for item in summary["items"]] == ([clients] if calls else [])
        assert sum(_calls(_get(test_client, TIMESERIES_URL, **params)).values()) == calls


@pytest.mark.parametrize(
    ("params", "calls"),
    [
        ({}, 7),
        ({"tool": "qdash_list_chips"}, 3),
        ({"tool": "qdash_get_flow"}, 4),
        ({"source": "mcp"}, 5),
        ({"source": "code_mode"}, 2),
        ({"tool": "qdash_get_flow", "source": "code_mode"}, 0),
    ],
)
def test_filters_select_calls(test_client: TestClient, params: dict[str, str], calls: int) -> None:
    _bucket(call_count=1)
    _bucket(call_count=2, source="code_mode")
    _bucket(call_count=4, tool="qdash_get_flow")

    assert _get(test_client, SUMMARY_URL, **params)["totals"]["call_count"] == calls
    assert sum(_calls(_get(test_client, TIMESERIES_URL, **params)).values()) == calls


def test_the_summary_is_ranked_and_limited(test_client: TestClient) -> None:
    _bucket(tool="qdash_busy", call_count=9)
    _bucket(tool="qdash_failing", call_count=2, error_count=2, error_counts={"timeout": 2})

    def tools(**params: Any) -> list[str]:
        return [item["tool"] for item in _get(test_client, SUMMARY_URL, **params)["items"]]

    assert tools() == ["qdash_failing", "qdash_busy"]
    assert tools(sort_by="calls", limit=1) == ["qdash_busy"]


# Time series


def test_a_point_gives_counts_with_their_denominators(test_client: TestClient) -> None:
    _bucket(
        call_count=3,
        error_count=1,
        error_counts={"timeout": 1},
        truncated_count=1,
        truncation_known_count=2,
        total_duration_ms=600,
        max_response_bytes=2000,
    )
    _bucket(
        project_id="p2",
        oversized_count=1,
        retry_count=1,
        total_duration_ms=200,
        max_response_bytes=OVERSIZED_RESPONSE_BYTES,
    )

    series = _get(test_client, TIMESERIES_URL, since=_iso(HOUR - timedelta(hours=1)))

    assert series == {
        "window": {"start": _iso(HOUR - timedelta(hours=1)), "end": _iso(NOW)},
        "granularity": "hour",
        "points": [
            {"bucket_start": _iso(HOUR - timedelta(hours=1)), **IDLE},
            {
                "bucket_start": _iso(HOUR),
                "calls": 4,
                "errors": 1,
                "truncated": 1,
                "truncation_checked": 2,
                "oversized": 1,
                "retry_count": 1,
                "mean_duration_ms": 200.0,
                "max_response_bytes": OVERSIZED_RESPONSE_BYTES,
            },
        ],
    }


@pytest.mark.parametrize(
    ("params", "granularity", "points"),
    [
        # Only the part up to now counts, for the default as for the limit of hourly buckets.
        ({"since": _iso(HOUR), "until": _iso(NOW + timedelta(days=3))}, "hour", 1),
        (
            {
                "since": _iso(NOW - timedelta(days=13)),
                "until": _iso(NOW + timedelta(days=30)),
                "granularity": "hour",
            },
            "hour",
            13 * 24 + 1,
        ),
        # The hours or days of both ends are partly in the window.
        ({}, "day", 8),
        ({"since": _iso(NOW - timedelta(hours=48))}, "hour", 49),
        ({"since": _iso(NOW - timedelta(hours=48, seconds=1))}, "day", 3),
        ({"since": _iso(NOW - timedelta(hours=1)), "granularity": "day"}, "day", 1),
        ({"since": _iso(NOW - timedelta(days=14)), "granularity": "hour"}, "hour", 14 * 24 + 1),
        ({"since": _iso(NOW - timedelta(days=90))}, "day", 91),
    ],
)
def test_the_granularity_follows_the_window_unless_given(
    test_client: TestClient, params: dict[str, str], granularity: str, points: int
) -> None:
    series = _get(test_client, TIMESERIES_URL, **params)
    assert (series["granularity"], len(series["points"])) == (granularity, points)


def test_days_begin_at_midnight_utc_and_idle_ones_are_zero(test_client: TestClient) -> None:
    _bucket(DAY - timedelta(days=2), call_count=1)
    _bucket(DAY - timedelta(hours=1), call_count=2)
    _bucket(DAY, call_count=4)
    _bucket(HOUR, call_count=8)

    # The offset of the query does not move the buckets.
    since = (DAY - timedelta(days=3)).astimezone(timezone(timedelta(hours=9)))
    series = _get(test_client, TIMESERIES_URL, since=since.isoformat())

    assert [(point["bucket_start"], point["calls"]) for point in series["points"]] == [
        (_iso(DAY - timedelta(days=3)), 0),
        (_iso(DAY - timedelta(days=2)), 1),
        (_iso(DAY - timedelta(days=1)), 2),
        (_iso(DAY), 12),
    ]
    assert series["points"][0] == {"bucket_start": _iso(DAY - timedelta(days=3)), **IDLE}


def test_the_points_add_up_to_the_summary_of_the_window(test_client: TestClient) -> None:
    for hours in (1, 11, 13, 24, 72, 73, 96):
        _bucket(HOUR - timedelta(hours=hours))
    # The first day began before the window, and the last one goes on after it.
    window = {
        "since": _iso(HOUR - timedelta(hours=72)),
        "until": _iso(HOUR - timedelta(hours=11)),
    }

    summary = _get(test_client, SUMMARY_URL, **window)
    series = _get(test_client, TIMESERIES_URL, **window)

    assert series["window"] == {"start": summary["window_start"], "end": summary["window_end"]}
    assert series["points"][0]["bucket_start"] == _iso(DAY - timedelta(days=3))
    assert sum(_calls(series).values()) == summary["totals"]["call_count"] == 3


@pytest.mark.parametrize(("since", "until"), [(1, 2), (0, 60), (60 * 24, 60 * 24 * 5)])
def test_a_window_that_has_not_begun_has_no_points(
    test_client: TestClient, since: int, until: int
) -> None:
    # Same hour as now, so the hour's bucket holds calls from before the window.
    _bucket()
    start, end = (_iso(NOW + timedelta(minutes=offset)) for offset in (since, until))

    series = _get(test_client, TIMESERIES_URL, since=start, until=end)

    assert series["window"] == {"start": start, "end": end}
    assert series["points"] == []


@pytest.mark.parametrize(
    ("since", "until"),
    [(timedelta(days=1), timedelta(days=30)), (timedelta(days=-150), timedelta(days=-100))],
    ids=["future", "expired"],
)
@pytest.mark.parametrize("granularity", ["hour", "day"])
def test_time_that_cannot_have_calls_does_not_count_toward_the_hourly_limit(
    test_client: TestClient, since: timedelta, until: timedelta, granularity: str
) -> None:
    window = {"since": _iso(NOW + since), "until": _iso(NOW + until)}

    series = _get(test_client, TIMESERIES_URL, **window, granularity=granularity)

    assert series == {
        "window": {"start": window["since"], "end": window["until"]},
        "granularity": granularity,
        "points": [],
    }


def test_a_window_that_extends_into_the_future_ends_now(test_client: TestClient) -> None:
    _bucket()
    window = {"since": _iso(HOUR), "until": _iso(NOW + timedelta(days=1))}

    series = _get(test_client, TIMESERIES_URL, **window)

    assert series["window"] == {"start": _iso(HOUR), "end": _iso(NOW)}
    assert [(p["bucket_start"], p["calls"]) for p in series["points"]] == [(_iso(HOUR), 1)]


def test_a_window_starts_no_earlier_than_the_oldest_calls_kept(test_client: TestClient) -> None:
    series = _get(test_client, TIMESERIES_URL, since="2000-01-01T00:00:00Z")
    assert series["window"]["start"] == _iso(HOUR - timedelta(days=90))
    assert len(series["points"]) == 91


@pytest.fixture
def _late_expiry() -> None:
    """Keep expired buckets, as MongoDB does until its TTL monitor runs."""
    McpToolUsageBucketDocument.get_collection().drop_index("bucket_start_ttl_idx")


@pytest.mark.usefixtures("_late_expiry")
@pytest.mark.parametrize(
    ("since", "until", "calls"),
    [
        # Days before now; the hour in which retention starts counts in full.
        (120, 0, 6),
        (91, 0, 6),
        (90, 0, 6),
        (120, 89, 2),
        (120, 90, 0),
        (120, 95, 0),
    ],
)
def test_expired_calls_count_in_neither_route(
    test_client: TestClient, since: int, until: int, calls: int
) -> None:
    _bucket(HOUR - timedelta(days=100), call_count=16)
    _bucket(HOUR - timedelta(days=90, hours=1), call_count=8)
    _bucket(HOUR - timedelta(days=90), call_count=2)
    _bucket(HOUR, call_count=4)
    assert McpToolUsageBucketDocument.find({}).count() == 4
    window = {
        "since": _iso(NOW - timedelta(days=since)),
        "until": _iso(NOW - timedelta(days=until)),
    }

    summary = _get(test_client, SUMMARY_URL, **window)
    series = _get(test_client, TIMESERIES_URL, **window)

    assert summary["totals"]["call_count"] == sum(_calls(series).values()) == calls
    assert (summary["items"] == []) == (calls == 0)
    assert (series["points"] == []) == (calls == 0)
    assert series["window"] == {"start": summary["window_start"], "end": summary["window_end"]}


@pytest.mark.parametrize(
    ("url", "params", "status_code"),
    [
        *(
            (url, params, status_code)
            for url in (SUMMARY_URL, TIMESERIES_URL)
            for params, status_code in (
                ({"since": _iso(HOUR), "until": _iso(HOUR)}, 400),
                ({"since": _iso(HOUR), "until": _iso(HOUR - timedelta(hours=1))}, 400),
                ({"until": "0001-01-01T00:00:00Z"}, 400),
                ({"until": "9999-12-31T23:59:59-05:00"}, 400),
                ({"source": "pi"}, 422),
                ({"tool": "private"}, 422),
                ({"since": "yesterday"}, 422),
            )
        ),
        (SUMMARY_URL, {"limit": 101}, 422),
        (SUMMARY_URL, {"sort_by": "tool"}, 422),
        (TIMESERIES_URL, {"granularity": "minute"}, 422),
        (
            TIMESERIES_URL,
            {"granularity": "hour", "since": _iso(NOW - timedelta(days=14, seconds=1))},
            400,
        ),
    ],
)
def test_invalid_queries_are_rejected(
    test_client: TestClient, url: str, params: dict[str, Any], status_code: int
) -> None:
    response = test_client.get(url, headers=_headers(), params=params)
    assert response.status_code == status_code, response.text
