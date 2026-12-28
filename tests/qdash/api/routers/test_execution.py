"""Tests for execution router endpoints."""

import logging
from datetime import UTC, datetime, timedelta
from io import BytesIO
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database as PyMongoDatabase

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.plugin_sdk.raw_data import PreFitRawData
from tests.qdash.api._operation_errors import ERRORS_LOGGER, assert_operation_failure


@pytest.fixture
def test_project(init_db: PyMongoDatabase[Any]) -> ProjectDocument:
    """Create a test project with owner membership."""
    user = UserDocument(
        username="test_user",
        hashed_password="hashed",
        access_token="test_token",
        default_project_id="test_project",
        system_info=SystemInfoModel(),
    )
    user.insert()

    project = ProjectDocument(
        project_id="test_project",
        name="Test Project",
        owner_user_id=user.user_id,
        owner_username="test_user",
    )
    project.insert()

    membership = ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="test_user",
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="test_user",
    )
    membership.insert()

    return project


@pytest.fixture
def viewer_user(init_db: PyMongoDatabase[Any]) -> UserDocument:
    """Create a viewer user (non-owner)."""
    user = UserDocument(
        username="viewer_user",
        hashed_password="hashed",
        access_token="viewer_token",
        default_project_id="test_project",
        system_info=SystemInfoModel(),
    )
    user.insert()

    membership = ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="viewer_user",
        role=ProjectRole.VIEWER,
        status="active",
        invited_by="test_user",
    )
    membership.insert()

    return user


@pytest.fixture
def editor_user(init_db: PyMongoDatabase[Any]) -> UserDocument:
    """Create an editor user."""
    user = UserDocument(
        username="editor_user",
        hashed_password="hashed",
        access_token="editor_token",
        default_project_id="test_project",
        system_info=SystemInfoModel(),
    )
    user.insert()

    membership = ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="editor_user",
        role=ProjectRole.EDITOR,
        status="active",
        invited_by="test_user",
    )
    membership.insert()

    return user


@pytest.fixture
def auth_headers() -> dict[str, str]:
    """Owner authentication headers."""
    return {
        "Authorization": "Bearer test_token",
        "X-Project-Id": "test_project",
    }


@pytest.fixture
def viewer_headers() -> dict[str, str]:
    """Viewer authentication headers."""
    return {
        "Authorization": "Bearer viewer_token",
        "X-Project-Id": "test_project",
    }


@pytest.fixture
def editor_headers() -> dict[str, str]:
    """Editor authentication headers."""
    return {
        "Authorization": "Bearer editor_token",
        "X-Project-Id": "test_project",
    }


@pytest.fixture
def sample_execution(test_project: ProjectDocument) -> ExecutionHistoryDocument:
    """Create a sample execution history document."""
    execution = ExecutionHistoryDocument(
        project_id="test_project",
        execution_id="exec-001",
        name="test_flow",
        status="completed",
        chip_id="chip-1",
        username="test_user",
        tags=["test"],
        note={},
        calib_data_path="/tmp/calib",
        message="completed",
        system_info=SystemInfoModel(),
        start_at=datetime.now(tz=UTC),
        end_at=datetime.now(tz=UTC),
        elapsed_time=10.0,
    )
    execution.insert()
    return execution


CANCEL_FLOW_RUN_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"


def _seed_execution(
    *,
    execution_id: str,
    status: str,
    start_at: datetime | None,
    chip_id: str = "chip-1",
    project_id: str = "test_project",
) -> None:
    ExecutionHistoryDocument(
        project_id=project_id,
        username="test_user",
        name="flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note={},
        status=status,
        tags=[],
        chip_id=chip_id,
        start_at=start_at,
        message="",
        system_info=SystemInfoModel(),
    ).insert()


def _utc(moment: datetime) -> str:
    """A bucket boundary as the API renders it: UTC with a Z suffix."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hours(bucket: dict[str, Any]) -> float:
    span = datetime.fromisoformat(bucket["end"]) - datetime.fromisoformat(bucket["start"])
    return span.total_seconds() / 3600


class TestExecutionActivity:
    """GET /executions/activity buckets a chip's executions per calendar day."""

    def test_counts_per_day_by_status_with_empty_days(
        self, test_client, test_project, auth_headers
    ) -> None:
        zone = ZoneInfo("Asia/Tokyo")
        today = datetime.now(tz=zone).replace(hour=12, minute=0, second=0, microsecond=0)
        _seed_execution(execution_id="e-1", status="completed", start_at=today)
        _seed_execution(execution_id="e-2", status="completed", start_at=today)
        _seed_execution(execution_id="e-3", status="failed", start_at=today - timedelta(days=1))
        _seed_execution(execution_id="e-4", status="cancelling", start_at=today)
        _seed_execution(execution_id="e-5", status="pending", start_at=today)
        _seed_execution(execution_id="old", status="completed", start_at=today - timedelta(days=40))
        _seed_execution(execution_id="other-chip", status="failed", start_at=today, chip_id="x")
        _seed_execution(
            execution_id="other-project", status="completed", start_at=today, project_id="p2"
        )
        _seed_execution(execution_id="unstarted", status="scheduled", start_at=None)

        response = test_client.get(
            "/executions/activity",
            params={"chip_id": "chip-1", "days": 7, "timezone": "Asia/Tokyo"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        body = response.json()
        assert body["chip_id"] == "chip-1"
        assert body["days"] == 7
        assert body["timezone"] == "Asia/Tokyo"
        assert len(body["buckets"]) == 7
        assert body["until"] == today.date().isoformat()
        assert body["buckets"][-1]["date"] == body["until"]
        assert body["buckets"][0]["date"] == body["since"]
        assert body["granularity"] == "day"
        last = body["buckets"][-1]
        midnight = today.replace(hour=0)
        assert last == {
            "date": today.date().isoformat(),
            "start": _utc(midnight),
            "end": _utc(midnight + timedelta(days=1)),
            "completed": 2,
            "failed": 0,
            "running": 1,
            "scheduled": 1,
            "cancelled": 0,
            "other": 0,
            "total": 4,
        }
        yesterday = body["buckets"][-2]
        assert yesterday["failed"] == 1 and yesterday["total"] == 1
        assert all(bucket["total"] == 0 for bucket in body["buckets"][:-2])

    def test_days_follow_the_requested_time_zone(
        self, test_client, test_project, auth_headers
    ) -> None:
        """An execution late in the UTC evening belongs to the next day in Tokyo."""
        utc_today = datetime.now(tz=UTC).date()
        late_utc = datetime.combine(utc_today, datetime.min.time(), tzinfo=UTC).replace(hour=22)
        _seed_execution(execution_id="late", status="completed", start_at=late_utc)

        in_utc = test_client.get(
            "/executions/activity",
            params={"chip_id": "chip-1", "days": 3, "timezone": "UTC"},
            headers=auth_headers,
        ).json()
        in_tokyo = test_client.get(
            "/executions/activity",
            params={"chip_id": "chip-1", "days": 3, "timezone": "Asia/Tokyo"},
            headers=auth_headers,
        ).json()

        utc_day = next(b for b in in_utc["buckets"] if b["total"] == 1)["date"]
        tokyo_days = [b["date"] for b in in_tokyo["buckets"] if b["total"] == 1]
        expected_tokyo = late_utc.astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat()
        assert utc_day == utc_today.isoformat()
        # The Tokyo day is tomorrow in UTC terms; it is inside the window only when the
        # Tokyo calendar has already reached it, which is exactly what the API reports.
        assert tokyo_days in ([expected_tokyo], [])

    def test_rejects_an_unknown_time_zone(self, test_client, test_project, auth_headers) -> None:
        response = test_client.get(
            "/executions/activity",
            params={"chip_id": "chip-1", "timezone": "Mars/Olympus"},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert "Unknown time zone" in response.json()["detail"]

    def test_without_chip_id_counts_every_chip_in_the_project_only(
        self, test_client, test_project, auth_headers
    ) -> None:
        zone = ZoneInfo("Asia/Tokyo")
        today = datetime.now(tz=zone).replace(hour=12, minute=0, second=0, microsecond=0)
        _seed_execution(execution_id="a-1", status="completed", start_at=today, chip_id="chip-1")
        _seed_execution(execution_id="b-1", status="failed", start_at=today, chip_id="chip-2")
        _seed_execution(
            execution_id="b-2", status="running", start_at=today - timedelta(days=2), chip_id="c3"
        )
        _seed_execution(execution_id="old", status="completed", start_at=today - timedelta(days=9))
        _seed_execution(
            execution_id="other-project", status="completed", start_at=today, project_id="p2"
        )
        _seed_execution(execution_id="unstarted", status="scheduled", start_at=None)

        response = test_client.get(
            "/executions/activity",
            params={"days": 7, "timezone": "Asia/Tokyo"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        body = response.json()
        assert body["chip_id"] is None
        assert body["days"] == 7
        assert body["timezone"] == "Asia/Tokyo"
        assert len(body["buckets"]) == 7
        assert body["until"] == today.date().isoformat()
        last = body["buckets"][-1]
        assert (last["completed"], last["failed"], last["total"]) == (1, 1, 2)
        assert body["buckets"][-3]["running"] == 1
        assert sum(bucket["total"] for bucket in body["buckets"]) == 3

    def test_chip_id_still_limits_the_counts_to_that_chip(
        self, test_client, test_project, auth_headers
    ) -> None:
        now = datetime.now(tz=UTC)
        _seed_execution(execution_id="a-1", status="completed", start_at=now, chip_id="chip-1")
        _seed_execution(execution_id="b-1", status="failed", start_at=now, chip_id="chip-2")

        body = test_client.get(
            "/executions/activity", params={"chip_id": "chip-2"}, headers=auth_headers
        ).json()

        assert body["chip_id"] == "chip-2"
        assert body["days"] == 30
        assert body["timezone"] == "UTC"
        assert sum(bucket["total"] for bucket in body["buckets"]) == 1
        assert sum(bucket["failed"] for bucket in body["buckets"]) == 1

    def test_project_wide_counts_follow_the_callers_project_header(
        self, test_client, test_project, auth_headers
    ) -> None:
        """A member of two projects sees only the project named in X-Project-Id."""
        owner = UserDocument.find_one({"username": "test_user"}).run()
        assert owner is not None
        ProjectDocument(
            project_id="p2",
            name="Second Project",
            owner_user_id=owner.user_id,
            owner_username="test_user",
        ).insert()
        now = datetime.now(tz=UTC)
        _seed_execution(execution_id="t-1", status="completed", start_at=now)
        _seed_execution(execution_id="p2-1", status="failed", start_at=now, project_id="p2")
        _seed_execution(execution_id="p2-2", status="failed", start_at=now, project_id="p2")

        body = test_client.get(
            "/executions/activity", headers={**auth_headers, "X-Project-Id": "p2"}
        ).json()

        assert sum(bucket["total"] for bucket in body["buckets"]) == 2
        assert sum(bucket["failed"] for bucket in body["buckets"]) == 2

    def test_viewer_can_read_project_wide_counts(
        self, test_client, test_project, viewer_user, viewer_headers
    ) -> None:
        _seed_execution(execution_id="t-1", status="completed", start_at=datetime.now(tz=UTC))

        response = test_client.get("/executions/activity", headers=viewer_headers)

        assert response.status_code == 200
        assert sum(bucket["total"] for bucket in response.json()["buckets"]) == 1

    def test_non_member_cannot_read_another_projects_counts(
        self, test_client, test_project, init_db
    ) -> None:
        UserDocument(
            username="outsider",
            hashed_password="hashed",
            access_token="outsider_token",
            system_info=SystemInfoModel(),
        ).insert()
        _seed_execution(execution_id="t-1", status="completed", start_at=datetime.now(tz=UTC))

        response = test_client.get(
            "/executions/activity",
            headers={"Authorization": "Bearer outsider_token", "X-Project-Id": "test_project"},
        )

        assert response.status_code == 403

    def test_requires_authentication(self, test_client, test_project) -> None:
        response = test_client.get("/executions/activity", headers={"X-Project-Id": "test_project"})

        assert response.status_code in (401, 403)


TOKYO = ZoneInfo("Asia/Tokyo")
NEW_YORK = ZoneInfo("America/New_York")


@pytest.fixture
def pin_activity_now(monkeypatch: pytest.MonkeyPatch):
    """Pin the clock the activity window is computed from."""

    def pin(moment: datetime) -> None:
        monkeypatch.setattr(
            "qdash.api.services.execution.activity._activity_now",
            moment.astimezone,
        )

    return pin


def _activity(test_client, auth_headers, **params: Any) -> Any:
    return test_client.get(
        "/executions/activity", params={"chip_id": "chip-1", **params}, headers=auth_headers
    )


class TestExecutionActivityBuckets:
    """Bucket boundaries of GET /executions/activity, daily and 6-hour, with a pinned clock."""

    def test_six_hour_window_ends_with_the_current_slot(
        self, test_client, test_project, auth_headers, pin_activity_now
    ) -> None:
        pin_activity_now(datetime(2026, 11, 4, 14, 30, tzinfo=TOKYO))

        response = _activity(
            test_client, auth_headers, days=7, timezone="Asia/Tokyo", granularity="6h"
        )

        assert response.status_code == 200
        body = response.json()
        assert body["granularity"] == "6h"
        assert body["days"] == 7
        buckets = body["buckets"]
        assert len(buckets) == 28
        # Current slot (12:00-18:00) is last; nothing later is padded with zeros.
        assert buckets[-1]["start"] == _utc(datetime(2026, 11, 4, 12, tzinfo=TOKYO))
        assert buckets[-1]["end"] == _utc(datetime(2026, 11, 4, 18, tzinfo=TOKYO))
        # 27 preceding slots reach back to 18:00 eight calendar days earlier.
        assert buckets[0]["start"] == _utc(datetime(2026, 10, 28, 18, tzinfo=TOKYO))
        assert (body["since"], body["until"]) == ("2026-10-28", "2026-11-04")
        assert [b["date"] for b in buckets[:2]] == ["2026-10-28", "2026-10-29"]
        for earlier, later in pairwise(buckets):
            assert earlier["end"] == later["start"]
        hours = {datetime.fromisoformat(b["start"]).astimezone(TOKYO).hour for b in buckets}
        assert hours == {0, 6, 12, 18}

    def test_six_hour_boundaries_count_each_execution_once(
        self, test_client, test_project, auth_headers, pin_activity_now
    ) -> None:
        pin_activity_now(datetime(2026, 11, 4, 14, 30, tzinfo=TOKYO))
        seeds = {
            "before-window": (datetime(2026, 10, 28, 17, 59, 59, tzinfo=TOKYO), "completed"),
            "window-start": (datetime(2026, 10, 28, 18, 0, tzinfo=TOKYO), "completed"),
            "late-evening": (datetime(2026, 11, 3, 23, 59, 59, tzinfo=TOKYO), "failed"),
            "local-midnight": (datetime(2026, 11, 4, 0, 0, tzinfo=TOKYO), "completed"),
            "before-noon": (datetime(2026, 11, 4, 11, 59, 59, tzinfo=TOKYO), "running"),
            "noon": (datetime(2026, 11, 4, 12, 0, tzinfo=TOKYO), "completed"),
            "noon-failed": (datetime(2026, 11, 4, 12, 0, tzinfo=TOKYO), "failed"),
            "noon-pending": (datetime(2026, 11, 4, 13, 0, tzinfo=TOKYO), "pending"),
            "noon-odd": (datetime(2026, 11, 4, 14, 0, tzinfo=TOKYO), "mystery"),
        }
        for execution_id, (start_at, status) in seeds.items():
            _seed_execution(execution_id=execution_id, status=status, start_at=start_at)

        body = _activity(
            test_client, auth_headers, days=7, timezone="Asia/Tokyo", granularity="6h"
        ).json()

        by_start = {b["start"]: b for b in body["buckets"]}
        assert by_start[_utc(datetime(2026, 10, 28, 18, tzinfo=TOKYO))]["total"] == 1
        assert by_start[_utc(datetime(2026, 11, 3, 18, tzinfo=TOKYO))]["failed"] == 1
        assert by_start[_utc(datetime(2026, 11, 4, 0, tzinfo=TOKYO))]["completed"] == 1
        assert by_start[_utc(datetime(2026, 11, 4, 6, tzinfo=TOKYO))]["running"] == 1
        noon = by_start[_utc(datetime(2026, 11, 4, 12, tzinfo=TOKYO))]
        assert {key: noon[key] for key in ("completed", "failed", "scheduled", "other")} == {
            "completed": 1,
            "failed": 1,
            "scheduled": 1,
            "other": 1,
        }
        assert noon["total"] == 4
        for bucket in body["buckets"]:
            statuses = ("completed", "failed", "running", "scheduled", "cancelled", "other")
            assert bucket["total"] == sum(bucket[key] for key in statuses)
        # Everything but the execution before the window is counted, exactly once.
        assert sum(b["total"] for b in body["buckets"]) == len(seeds) - 1
        empty = [b for b in body["buckets"] if b["total"] == 0]
        assert len(empty) == 28 - 5

    def test_six_hour_buckets_add_up_to_the_daily_counts(
        self, test_client, test_project, auth_headers, pin_activity_now
    ) -> None:
        pin_activity_now(datetime(2026, 11, 4, 20, 0, tzinfo=TOKYO))
        # Every 5 hours from 19:00 today back to 2026-10-29 00:00, the window's first instant.
        offsets = range(0, 6 * 24 + 20, 5)
        for offset in offsets:
            _seed_execution(
                execution_id=f"e-{offset}",
                status="failed" if offset % 3 else "completed",
                start_at=datetime(2026, 11, 4, 19, 0, tzinfo=TOKYO) - timedelta(hours=offset),
            )

        daily = _activity(test_client, auth_headers, days=7, timezone="Asia/Tokyo").json()
        six_hour = _activity(
            test_client, auth_headers, days=7, timezone="Asia/Tokyo", granularity="6h"
        ).json()

        # At 20:00 the current slot is the day's last, so both windows cover the same days.
        assert six_hour["buckets"][0]["start"] == daily["buckets"][0]["start"]
        assert six_hour["buckets"][-1]["end"] == daily["buckets"][-1]["end"]
        for day in daily["buckets"]:
            slots = [b for b in six_hour["buckets"] if b["date"] == day["date"]]
            assert len(slots) == 4
            for key in ("completed", "failed", "total"):
                assert sum(slot[key] for slot in slots) == day[key]
        assert sum(day["total"] for day in daily["buckets"]) == len(offsets)

    def test_buckets_follow_local_wall_clock_across_a_dst_change(
        self, test_client, test_project, auth_headers, pin_activity_now
    ) -> None:
        """New York leaves DST at 02:00 on 2026-11-01, so that day lasts 25 hours."""
        pin_activity_now(datetime(2026, 11, 2, 10, 0, tzinfo=NEW_YORK))
        # 01:30 after the clocks fell back, 06:30 UTC; still the day's first 6-hour slot.
        _seed_execution(
            execution_id="repeated-hour",
            status="completed",
            start_at=datetime(2026, 11, 1, 6, 30, tzinfo=UTC),
        )

        daily = _activity(test_client, auth_headers, days=3, timezone="America/New_York").json()
        six_hour = _activity(
            test_client, auth_headers, days=2, timezone="America/New_York", granularity="6h"
        ).json()

        sunday = next(b for b in daily["buckets"] if b["date"] == "2026-11-01")
        assert sunday["start"] == _utc(datetime(2026, 11, 1, 0, tzinfo=NEW_YORK))
        assert sunday["end"] == _utc(datetime(2026, 11, 2, 0, tzinfo=NEW_YORK))
        assert sunday["start"] == "2026-11-01T04:00:00Z"
        assert _hours(sunday) == 25
        assert sunday["total"] == 1
        first_slot = next(
            b
            for b in six_hour["buckets"]
            if b["start"] == _utc(datetime(2026, 11, 1, 0, tzinfo=NEW_YORK))
        )
        assert first_slot["end"] == _utc(datetime(2026, 11, 1, 6, tzinfo=NEW_YORK))
        assert _hours(first_slot) == 7
        assert first_slot["total"] == 1

    def test_daily_buckets_start_at_local_midnight(
        self, test_client, test_project, auth_headers, pin_activity_now
    ) -> None:
        pin_activity_now(datetime(2026, 11, 4, 0, 5, tzinfo=TOKYO))
        _seed_execution(
            execution_id="just-before-midnight",
            status="completed",
            start_at=datetime(2026, 11, 3, 23, 59, 59, tzinfo=TOKYO),
        )
        _seed_execution(
            execution_id="midnight",
            status="failed",
            start_at=datetime(2026, 11, 4, 0, 0, tzinfo=TOKYO),
        )

        body = _activity(test_client, auth_headers, days=2, timezone="Asia/Tokyo").json()

        assert [(b["date"], b["start"], b["completed"], b["failed"]) for b in body["buckets"]] == [
            ("2026-11-03", _utc(datetime(2026, 11, 3, 0, tzinfo=TOKYO)), 1, 0),
            ("2026-11-04", _utc(datetime(2026, 11, 4, 0, tzinfo=TOKYO)), 0, 1),
        ]
        assert body["buckets"][-1]["end"] == _utc(datetime(2026, 11, 5, 0, tzinfo=TOKYO))

    def test_rejects_an_unknown_granularity(self, test_client, test_project, auth_headers) -> None:
        response = _activity(test_client, auth_headers, granularity="1h")

        assert response.status_code == 422

    def test_rejects_six_hour_buckets_over_more_than_31_days(
        self, test_client, test_project, auth_headers
    ) -> None:
        assert _activity(test_client, auth_headers, days=31, granularity="6h").status_code == 200

        response = _activity(test_client, auth_headers, days=32, granularity="6h")

        assert response.status_code == 400
        assert "at most 31 days" in response.json()["detail"]

    @pytest.mark.parametrize("days", [0, 366])
    def test_rejects_a_window_outside_one_to_365_days(
        self, test_client, test_project, auth_headers, days: int
    ) -> None:
        assert _activity(test_client, auth_headers, days=days).status_code == 422


def test_get_execution_lock_status_includes_latest_execution(
    test_client: TestClient,
    test_project: ProjectDocument,
    auth_headers: dict[str, str],
) -> None:
    execution = ExecutionHistoryDocument(
        project_id=test_project.project_id,
        execution_id="exec-running",
        name="quick-run:CheckChevron",
        status="running",
        chip_id="chip-1",
        username="test_user",
        tags=[],
        note={},
        calib_data_path="/tmp/calib",
        message="running",
        system_info=SystemInfoModel(),
        start_at=datetime.now(tz=UTC),
    )
    execution.insert()
    ExecutionLockDocument.lock(test_project.project_id)

    response = test_client.get("/executions/lock-status", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "lock": True,
        "execution_id": "exec-running",
        "chip_id": "chip-1",
        "name": "quick-run:CheckChevron",
        "status": "running",
    }


@pytest.fixture
def calib_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Serve ``tmp_path`` as the calibration data tree."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    return tmp_path


def test_get_figure_by_path_maps_container_calib_data_path(
    test_client: TestClient,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Serve figures stored under the container calib-data mount from host API mode."""
    local_base = tmp_path / "calib_data"
    figure = local_base / "proj-1" / "figure.png"
    figure.parent.mkdir(parents=True)
    figure.write_bytes(b"png")
    monkeypatch.setenv("CALIB_DATA_PATH", str(local_base))

    response = test_client.get(
        "/executions/figure",
        params={"path": "/app/calib_data/proj-1/figure.png"},
    )

    assert response.status_code == 200
    assert response.content == b"png"
    assert response.headers["cache-control"] == "private, max-age=86400, immutable"


@pytest.mark.parametrize(
    ("name", "media_type"),
    [
        ("figure.png", "image/png"),
        ("figure.svg", "image/svg+xml"),
        ("figure.webp", "image/webp"),
        ("figure.jpg", "image/jpeg"),
        ("figure.JPEG", "image/jpeg"),
    ],
)
def test_get_figure_by_path_serves_each_image_format(
    test_client: TestClient, calib_data: Path, name: str, media_type: str
) -> None:
    figure = calib_data / name
    figure.write_bytes(b"image")

    response = test_client.get("/executions/figure", params={"path": str(figure)})

    assert response.status_code == 200
    assert response.content == b"image"
    assert response.headers["content-type"].split(";")[0] == media_type
    assert response.headers["cache-control"] == "private, max-age=86400, immutable"
    is_svg = media_type == "image/svg+xml"
    assert ("content-security-policy" in response.headers) is is_svg
    assert ("x-content-type-options" in response.headers) is is_svg


@pytest.mark.parametrize("endpoint", ["/executions/figure", "/executions/artifact"])
def test_svg_figures_are_sandboxed(
    test_client: TestClient, calib_data: Path, endpoint: str
) -> None:
    figure = calib_data / "figure.svg"
    figure.write_bytes(b"<svg><script>alert(1)</script></svg>")

    response = test_client.get(endpoint, params={"path": str(figure)})

    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "sandbox" in csp
    assert "script-src" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"


def test_download_artifact_by_path(
    test_client: TestClient,
    calib_data: Path,
) -> None:
    tmp_path = calib_data
    artifact = tmp_path / "raw_data.nc"
    artifact.write_bytes(b"netcdf")

    response = test_client.get("/executions/artifact", params={"path": str(artifact)})

    assert response.status_code == 200
    assert response.content == b"netcdf"
    assert response.headers["content-disposition"] == 'attachment; filename="raw_data.nc"'
    assert response.headers["cache-control"] == "private, max-age=86400, immutable"


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("CheckRabi_raw_0.h5", b"\x89HDF\r\n\x1a\n"),
        ("CheckRabi_raw_0.npz", b"PK\x03\x04"),
        ("CheckRabi_raw_0.json", b'{"shots": [0, 1]}'),
        ("CheckRabi_raw_0.parquet", b"PAR1"),
    ],
)
def test_download_artifact_by_path_serves_non_netcdf_raw_data(
    test_client: TestClient,
    calib_data: Path,
    filename: str,
    content: bytes,
) -> None:
    artifact = calib_data / "raw_data" / filename
    artifact.parent.mkdir()
    artifact.write_bytes(content)

    response = test_client.get("/executions/artifact", params={"path": str(artifact)})

    assert response.status_code == 200
    assert response.content == content
    assert response.headers["content-disposition"] == f'attachment; filename="{filename}"'
    assert not response.headers["content-type"].startswith("text/plain")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_download_artifacts_as_archive_includes_non_netcdf_raw_data(
    test_client: TestClient,
    calib_data: Path,
) -> None:
    raw_dir = calib_data / "raw_data"
    raw_dir.mkdir()
    netcdf = raw_dir / "CheckRabi_raw_0.nc"
    hdf5 = raw_dir / "CheckRabi_raw_1.h5"
    netcdf.write_bytes(b"netcdf")
    hdf5.write_bytes(b"hdf5")

    response = test_client.get(
        "/executions/artifacts/archive",
        params=[("paths", str(netcdf)), ("paths", str(hdf5))],
    )

    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.namelist() == ["CheckRabi_raw_0.nc", "CheckRabi_raw_1.h5"]
        assert archive.read("CheckRabi_raw_1.h5") == b"hdf5"


@pytest.mark.parametrize(
    ("filename", "extension", "media_type", "previewable"),
    [
        ("CheckRabi_raw_0.nc", "nc", "application/x-netcdf", True),
        ("CheckRabi_raw_0.json", "json", "application/json", False),
        # An extension no media type table knows, in upper case.
        ("CheckRabi_raw_0.QDRAW", "qdraw", "application/octet-stream", False),
        ("CheckRabi_raw_0", "", "application/octet-stream", False),
    ],
)
def test_get_artifact_metadata_describes_any_format(
    test_client: TestClient,
    calib_data: Path,
    filename: str,
    extension: str,
    media_type: str,
    previewable: bool,
) -> None:
    artifact = calib_data / "raw_data" / filename
    artifact.parent.mkdir()
    artifact.write_bytes(b"0123456789")

    response = test_client.get("/executions/artifact/metadata", params={"path": str(artifact)})

    assert response.status_code == 200
    assert response.json() == {
        "filename": filename,
        "extension": extension,
        "media_type": media_type,
        "size_bytes": 10,
        "previewable": previewable,
    }


def test_get_artifact_metadata_hides_files_outside_calib_data(
    test_client: TestClient, calib_data: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "secret.h5"
    outside.write_bytes(b"secret")

    for path in (outside, calib_data / "missing.h5", calib_data):
        response = test_client.get("/executions/artifact/metadata", params={"path": str(path)})
        assert response.status_code == 404


def test_preview_artifact_by_path_rejects_non_netcdf_raw_data(
    test_client: TestClient,
    calib_data: Path,
) -> None:
    artifact = calib_data / "CheckRabi_raw_0.h5"
    artifact.write_bytes(b"hdf5")

    response = test_client.get("/executions/artifact/preview", params={"path": str(artifact)})

    assert response.status_code == 400


def test_download_artifacts_as_archive(
    test_client: TestClient,
    calib_data: Path,
) -> None:
    tmp_path = calib_data
    figure_dir = tmp_path / "figures"
    raw_dir = tmp_path / "raw"
    figure_dir.mkdir()
    raw_dir.mkdir()
    figure = figure_dir / "artifact.json"
    raw_data = raw_dir / "artifact.json"
    figure.write_text('{"data": []}')
    raw_data.write_text("raw")

    response = test_client.get(
        "/executions/artifacts/archive",
        params=[("paths", str(figure)), ("paths", str(raw_data))],
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == 'attachment; filename="artifacts.zip"'
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.namelist() == ["artifact.json", "artifact_2.json"]
        assert archive.read("artifact.json") == b'{"data": []}'
        assert archive.read("artifact_2.json") == b"raw"


def test_preview_artifact_by_path_returns_complex_table(
    test_client: TestClient,
    calib_data: Path,
) -> None:
    tmp_path = calib_data
    artifact = tmp_path / "raw_data.nc"
    PreFitRawData(
        target="Q00",
        data=np.array([1 + 2j, 3 + 4j]),
        axes={"sweep_range": np.array([10.0, 20.0])},
        source_type="test.SweepData",
    ).save_netcdf(artifact)

    response = test_client.get("/executions/artifact/preview", params={"path": str(artifact)})

    assert response.status_code == 200
    body = response.json()
    assert body["filename"] == "raw_data.nc"
    assert body["target"] == "Q00"
    assert body["source_type"] == "test.SweepData"
    assert body["shape"] == [2]
    assert body["dtype"] == "complex"
    assert body["columns"] == ["sweep_range", "real", "imag", "abs"]
    assert body["rows"] == [
        {"sweep_range": 10.0, "real": 1.0, "imag": 2.0, "abs": pytest.approx(5**0.5)},
        {"sweep_range": 20.0, "real": 3.0, "imag": 4.0, "abs": 5.0},
    ]
    assert body["total_rows"] == 2
    assert body["truncated"] is False


def test_preview_artifact_by_path_rejects_non_netcdf(
    test_client: TestClient,
    calib_data: Path,
) -> None:
    tmp_path = calib_data
    artifact = tmp_path / "figure.json"
    artifact.write_text("{}")

    response = test_client.get("/executions/artifact/preview", params={"path": str(artifact)})

    assert response.status_code == 400


@pytest.mark.parametrize(
    "endpoint",
    ["/executions/figure", "/executions/artifact", "/executions/artifact/preview"],
)
@pytest.mark.parametrize("escape", ["absolute", "traversal", "symlink"])
def test_calibration_file_endpoints_serve_nothing_outside_calib_data(
    test_client: TestClient,
    calib_data: Path,
    tmp_path_factory: pytest.TempPathFactory,
    endpoint: str,
    escape: str,
) -> None:
    """These endpoints take no token, so a path must not reach other server files."""
    secret = tmp_path_factory.mktemp("outside") / "secret.nc"
    secret.write_bytes(b"TOP-SECRET-CONTENT")
    if escape == "absolute":
        path = str(secret)
    elif escape == "traversal":
        path = f"{calib_data}/../{secret.parent.name}/secret.nc"
        (calib_data.parent / secret.parent.name).mkdir(exist_ok=True)
        (calib_data.parent / secret.parent.name / "secret.nc").write_bytes(b"TOP-SECRET-CONTENT")
    else:
        link = calib_data / "link.nc"
        link.symlink_to(secret)
        path = str(link)

    response = test_client.get(endpoint, params={"path": path})

    assert response.status_code == 404
    assert b"TOP-SECRET-CONTENT" not in response.content


def test_file_endpoints_serve_paths_relative_to_the_calibration_data_root(
    test_client: TestClient, calib_data: Path
) -> None:
    """New task results list relative paths; older ones list absolute paths."""
    figure = calib_data / "alice" / "fig" / "rabi.png"
    figure.parent.mkdir(parents=True)
    figure.write_bytes(b"png")

    for path in ("alice/fig/rabi.png", str(figure), "/app/calib_data/alice/fig/rabi.png"):
        for endpoint in ("/executions/figure", "/executions/artifact"):
            response = test_client.get(endpoint, params={"path": path})
            assert response.status_code == 200, (endpoint, path)
            assert response.content == b"png"


@pytest.mark.parametrize(
    "path",
    ["bad\x00.png", "a" * 512 + ".png", "/app/calib_data/" + "a" * 512, "..\\a.png"],
    ids=["nul", "long-relative", "long-container", "backslash"],
)
@pytest.mark.parametrize("endpoint", ["/executions/figure", "/executions/artifact"])
def test_file_endpoints_report_an_unusable_path_as_missing(
    test_client: TestClient, calib_data: Path, endpoint: str, path: str
) -> None:
    (calib_data / "..\\a.png").write_bytes(b"png")

    assert test_client.get(endpoint, params={"path": path}).status_code == 404


def test_file_endpoints_refuse_a_relative_escape(test_client: TestClient, calib_data: Path) -> None:
    (calib_data.parent / "secret.png").write_bytes(b"TOP-SECRET-CONTENT")

    response = test_client.get("/executions/figure", params={"path": "../secret.png"})

    assert response.status_code == 404
    assert b"TOP-SECRET-CONTENT" not in response.content


def test_artifact_archive_refuses_a_path_outside_calib_data(
    test_client: TestClient,
    calib_data: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    inside = calib_data / "figure.json"
    inside.write_text("{}")
    secret = tmp_path_factory.mktemp("outside") / "secret.txt"
    secret.write_text("secret")

    response = test_client.get(
        "/executions/artifacts/archive",
        params=[("paths", str(inside)), ("paths", str(secret))],
    )

    assert response.status_code == 404


class TestCancelExecution:
    """Tests for POST /executions/{flow_run_id}/cancel endpoint."""

    def test_cancel_success(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test successful cancellation of a running execution."""
        mock_state = MagicMock()
        mock_state.type.value = "RUNNING"

        mock_flow_run = MagicMock()
        mock_flow_run.state = mock_state
        mock_flow_run.parameters = {"project_id": "test_project"}

        mock_client = MagicMock()
        mock_client.read_flow_run = AsyncMock(return_value=mock_flow_run)
        mock_client.set_flow_run_state = AsyncMock(return_value=None)

        async_cm = MagicMock()
        async_cm.__aenter__ = AsyncMock(return_value=mock_client)
        async_cm.__aexit__ = AsyncMock(return_value=None)

        with patch("qdash.api.adapters.prefect.flow_runs.get_client", return_value=async_cm):
            response = test_client.post(
                f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
                headers=auth_headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["execution_id"] == CANCEL_FLOW_RUN_ID
        assert data["status"] == "cancelling"

    def test_cancel_success_marks_execution_cancelling(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """A successful cancellation marks the matching execution cancelling in Mongo."""
        execution = ExecutionHistoryDocument(
            project_id="test_project",
            execution_id="exec-cancel",
            name="test_flow",
            status="running",
            chip_id="chip-1",
            username="test_user",
            tags=["test"],
            note={"flow_run_id": CANCEL_FLOW_RUN_ID},
            calib_data_path="/tmp/calib",
            message="running",
            system_info=SystemInfoModel(),
            start_at=datetime.now(tz=UTC),
        )
        execution.insert()

        mock_state = MagicMock()
        mock_state.type.value = "RUNNING"

        mock_flow_run = MagicMock()
        mock_flow_run.state = mock_state
        mock_flow_run.parameters = {"project_id": "test_project"}

        mock_client = MagicMock()
        mock_client.read_flow_run = AsyncMock(return_value=mock_flow_run)
        mock_client.set_flow_run_state = AsyncMock(return_value=None)

        async_cm = MagicMock()
        async_cm.__aenter__ = AsyncMock(return_value=mock_client)
        async_cm.__aexit__ = AsyncMock(return_value=None)

        with patch("qdash.api.adapters.prefect.flow_runs.get_client", return_value=async_cm):
            response = test_client.post(
                f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
                headers=auth_headers,
            )

        assert response.status_code == 200
        reloaded = ExecutionHistoryDocument.find_one(
            {"project_id": "test_project", "execution_id": "exec-cancel"}
        ).run()
        assert reloaded is not None
        assert reloaded.status == "cancelling"

    def test_cancel_success_returns_200_when_marking_cancelling_fails(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Prefect already accepted the cancellation, so a failed cancelling write still returns 200."""
        mock_state = MagicMock()
        mock_state.type.value = "RUNNING"

        mock_flow_run = MagicMock()
        mock_flow_run.state = mock_state
        mock_flow_run.parameters = {"project_id": "test_project"}

        mock_client = MagicMock()
        mock_client.read_flow_run = AsyncMock(return_value=mock_flow_run)
        mock_client.set_flow_run_state = AsyncMock(return_value=None)

        async_cm = MagicMock()
        async_cm.__aenter__ = AsyncMock(return_value=mock_client)
        async_cm.__aexit__ = AsyncMock(return_value=None)

        with (
            patch("qdash.api.adapters.prefect.flow_runs.get_client", return_value=async_cm),
            patch(
                "qdash.api.services.execution.cancellation.mark_executions_cancelling_by_flow_run_id",
                side_effect=RuntimeError("boom"),
            ),
        ):
            response = test_client.post(
                f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
                headers=auth_headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "cancelling"

    def test_cancel_invalid_uuid_returns_400(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test cancelling with non-UUID returns 400."""
        response = test_client.post(
            "/executions/not-a-uuid/cancel",
            headers=auth_headers,
        )
        assert response.status_code == 400
        assert "Invalid flow run ID" in response.json()["detail"]

    def test_cancel_wrong_project_returns_403(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test cancelling a flow run from another project returns 403."""
        mock_state = MagicMock()
        mock_state.type.value = "RUNNING"

        mock_flow_run = MagicMock()
        mock_flow_run.state = mock_state
        mock_flow_run.parameters = {"project_id": "other_project"}

        mock_client = MagicMock()
        mock_client.read_flow_run = AsyncMock(return_value=mock_flow_run)

        async_cm = MagicMock()
        async_cm.__aenter__ = AsyncMock(return_value=mock_client)
        async_cm.__aexit__ = AsyncMock(return_value=None)

        with patch("qdash.api.adapters.prefect.flow_runs.get_client", return_value=async_cm):
            response = test_client.post(
                f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
                headers=auth_headers,
            )

        assert response.status_code == 403

    def test_cancel_completed_execution_returns_409(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test cancelling a completed execution returns 409."""
        mock_state = MagicMock()
        mock_state.type.value = "COMPLETED"

        mock_flow_run = MagicMock()
        mock_flow_run.state = mock_state
        mock_flow_run.parameters = {"project_id": "test_project"}

        mock_client = MagicMock()
        mock_client.read_flow_run = AsyncMock(return_value=mock_flow_run)

        async_cm = MagicMock()
        async_cm.__aenter__ = AsyncMock(return_value=mock_client)
        async_cm.__aexit__ = AsyncMock(return_value=None)

        with patch("qdash.api.adapters.prefect.flow_runs.get_client", return_value=async_cm):
            response = test_client.post(
                f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
                headers=auth_headers,
            )

        assert response.status_code == 409
        assert "cannot be cancelled" in response.json()["detail"]

    def test_cancel_prefect_failure_returns_code_message_and_logged_error_id(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """An unreachable Prefect answers 500 without the underlying exception text."""
        mock_client = MagicMock()
        mock_client.read_flow_run = AsyncMock(
            side_effect=ConnectionError("connect refused http://prefect-server:4200/api")
        )

        async_cm = MagicMock()
        async_cm.__aenter__ = AsyncMock(return_value=mock_client)
        async_cm.__aexit__ = AsyncMock(return_value=None)

        with (
            patch("qdash.api.adapters.prefect.flow_runs.get_client", return_value=async_cm),
            caplog.at_level(logging.ERROR),
        ):
            response = test_client.post(
                f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
                headers=auth_headers,
            )

        assert_operation_failure(
            response,
            caplog,
            code="execution_cancel_failed",
            message="Failed to cancel execution",
            cause=ConnectionError,
            hidden=("connect refused", "prefect-server:4200"),
        )
        # The boundary handler logs the traceback once; the service does not log it again.
        tracebacks = [
            r for r in caplog.records if isinstance(r.exc_info, tuple) and r.exc_info[1] is not None
        ]
        assert [r.name for r in tracebacks] == [ERRORS_LOGGER]

    def test_cancel_requires_authentication(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
    ) -> None:
        """Test cancellation without auth returns 401."""
        response = test_client.post(
            f"/executions/{CANCEL_FLOW_RUN_ID}/cancel",
        )
        assert response.status_code == 401


class TestListExecutions:
    """Tests for GET /executions endpoint."""

    def test_list_executions_empty(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test listing executions when none exist."""
        response = test_client.get(
            "/executions",
            headers=auth_headers,
            params={"chip_id": "chip-1"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["executions"] == []
        assert data["total"] == 0

    def test_list_executions_with_data(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
        sample_execution: ExecutionHistoryDocument,
    ) -> None:
        """Test listing executions returns data."""
        response = test_client.get(
            "/executions",
            headers=auth_headers,
            params={"chip_id": "chip-1"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["executions"]) == 1
        assert data["executions"][0]["execution_id"] == "exec-001"
        assert data["total"] == 1

    def test_list_executions_total_reflects_all_records(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test that total reflects all records even when pagination limits results."""
        now = datetime.now(tz=UTC)
        for i in range(3):
            execution = ExecutionHistoryDocument(
                project_id="test_project",
                execution_id=f"exec-multi-{i:03d}",
                name="test_flow",
                status="completed",
                chip_id="chip-1",
                username="test_user",
                tags=["test"],
                note={},
                calib_data_path="/tmp/calib",
                message="completed",
                system_info=SystemInfoModel(),
                start_at=datetime(2024, 1, i + 1, tzinfo=UTC),
                end_at=now,
                elapsed_time=10.0,
            )
            execution.insert()

        response = test_client.get(
            "/executions",
            headers=auth_headers,
            params={"chip_id": "chip-1", "skip": 2, "limit": 2},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["executions"]) == 1
        assert data["total"] == 3

    def test_list_executions_for_one_day_in_the_requested_time_zone(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """``date`` keeps only that calendar day, with the day defined by ``timezone``."""
        _seed_execution(
            execution_id="noon",
            status="completed",
            start_at=datetime(2024, 1, 1, 10, tzinfo=UTC),
        )
        _seed_execution(
            execution_id="late",
            status="failed",
            start_at=datetime(2024, 1, 1, 22, tzinfo=UTC),
        )
        _seed_execution(execution_id="unstarted", status="scheduled", start_at=None)
        _seed_execution(
            execution_id="other-project",
            status="completed",
            start_at=datetime(2024, 1, 1, 10, tzinfo=UTC),
            project_id="p2",
        )

        def ids(params: dict[str, str]) -> tuple[list[str], int]:
            response = test_client.get(
                "/executions", headers=auth_headers, params={"chip_id": "chip-1", **params}
            )
            assert response.status_code == 200
            body = response.json()
            return [e["execution_id"] for e in body["executions"]], cast("int", body["total"])

        assert ids({"date": "20240101"}) == (["late", "noon"], 2)
        # 22:00 UTC is already January 2 in Tokyo.
        assert ids({"date": "20240101", "timezone": "Asia/Tokyo"}) == (["noon"], 1)
        assert ids({"date": "20240102", "timezone": "Asia/Tokyo"}) == (["late"], 1)
        assert ids({"date": "20240103"}) == ([], 0)
        assert ids({})[1] == 3

    def test_list_executions_rejects_a_malformed_date(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        response = test_client.get(
            "/executions", headers=auth_headers, params={"chip_id": "chip-1", "date": "2024-01-01"}
        )
        assert response.status_code == 422

        response = test_client.get(
            "/executions", headers=auth_headers, params={"chip_id": "chip-1", "date": "20241399"}
        )
        assert response.status_code == 400
        assert "Invalid date" in response.json()["detail"]


class TestGetExecution:
    """Tests for GET /executions/{execution_id} endpoint."""

    def test_get_execution_by_prefect_flow_run_id(
        self,
        test_client: TestClient,
        sample_execution: ExecutionHistoryDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Resolve a dispatched Prefect flow run to its QDash execution."""
        sample_execution.note = {"flow_run_id": "flow-run-001"}
        sample_execution.save()

        response = test_client.get(
            "/executions/flow-run-001",
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["name"] == "test_flow-exec-001"

    def test_get_execution_not_found(
        self,
        test_client: TestClient,
        test_project: ProjectDocument,
        auth_headers: dict[str, str],
    ) -> None:
        """Test getting non-existent execution returns 404."""
        response = test_client.get(
            "/executions/nonexistent",
            headers=auth_headers,
        )
        assert response.status_code == 404


def test_execution_availability_tracks_target_conflicts_without_creating_executions(
    test_client: TestClient,
    test_project: ProjectDocument,
    auth_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.repository.execution_lock import MongoExecutionLockRepository
    from qdash_qubex.config import paths as qubex_paths

    wiring = tmp_path / "chip-1" / "config" / "wiring.yaml"
    wiring.parent.mkdir(parents=True)
    wiring.write_text(
        "chip-1:\n"
        "  - mux: 0\n    ctrl: [C0-1]\n    read_out: R0-1\n"
        "  - mux: 1\n    ctrl: [C1-1]\n    read_out: R1-1\n"
    )
    monkeypatch.setattr(qubex_paths, "resolve_qubex_config_dir", lambda: tmp_path)
    repo = MongoExecutionLockRepository()
    assert repo.try_lock(test_project.project_id, "running", "chip-1", ("mux:0",), False)
    before = list(ExecutionHistoryDocument.find_all().run())
    for chip, qid, available in [
        ("chip-1", "0", False),
        ("chip-1", "4", True),
        ("chip-2", "0", True),
    ]:
        response = test_client.post(
            "/executions/check-availability",
            headers=auth_headers,
            json={"parameters": {"chip_id": chip, "qid": qid}},
        )
        assert response.status_code == 200
        assert response.json()["available"] is available
        assert bool(response.json()["reason"]) is not available
    assert list(ExecutionHistoryDocument.find_all().run()) == before
    repo.unlock(test_project.project_id, "running")
    response = test_client.post(
        "/executions/check-availability",
        headers=auth_headers,
        json={"parameters": {"chip_id": "chip-1", "qid": "0"}},
    )
    assert response.json()["available"] is True


def test_execution_availability_requires_authentication(test_client: TestClient) -> None:
    response = test_client.post(
        "/executions/check-availability", json={"parameters": {"chip_id": "chip-1", "qid": "0"}}
    )
    assert response.status_code in (401, 403)
