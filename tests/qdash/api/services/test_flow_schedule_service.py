"""Tests for FlowScheduleService per-schedule cron resolution and mutation (#795)."""

import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from prefect.client.schemas.sorting import FlowRunSort

from qdash.api.adapters.prefect import schedules as prefect_schedules
from qdash.api.adapters.prefect.schedules import PrefectScheduleSession
from qdash.api.lib.errors import (
    ConflictError,
    ExternalDependencyError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.api.schemas.flow import ScheduleFlowRequest, UpdateScheduleRequest
from qdash.api.services import flow_schedule_service
from qdash.api.services.flow_schedule_service import FlowScheduleService
from qdash.api.services.orchestration import (
    DeploymentSchedule,
    DeploymentSnapshot,
    FlowRunSnapshot,
    ScheduledRun,
)

if TYPE_CHECKING:
    from qdash.api.services.orchestration import ScheduleOrchestrator
    from qdash.repository import MongoFlowRepository


class _FakeFlowRepo:
    """Minimal stand-in for MongoFlowRepository."""

    def __init__(self, flows: list[object]) -> None:
        self._flows = flows

    def list_by_project(self, project_id: str, *, include_archived: bool = False) -> list[object]:
        return [
            flow
            for flow in self._flows
            if include_archived or not getattr(flow, "is_archived", False)
        ]

    def find_one(self, query: dict[str, object]) -> object | None:
        for flow in self._flows:
            if all(getattr(flow, key, None) == value for key, value in query.items()):
                return flow
        return None

    def find_by_project_and_name(self, project_id: str, name: str) -> object | None:
        for flow in self._flows:
            if getattr(flow, "name", None) == name:
                return flow
        return None


def _service(flows: list[object]) -> FlowScheduleService:
    return FlowScheduleService(flow_repository=cast("MongoFlowRepository", _FakeFlowRepo(flows)))


class _ClientCtx:
    """Async-context-manager stand-in for ``get_client()``."""

    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


def _fake_schedule(
    schedule_id: uuid.UUID,
    cron: str = "0 2 * * *",
    timezone: str = "Asia/Tokyo",
    active: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=schedule_id,
        schedule=SimpleNamespace(cron=cron, timezone=timezone),
        active=active,
        created=None,
    )


def _flow(
    name: str = "myflow",
    deployment_id: str | None = None,
    project_id: str = "proj-1",
    *,
    is_archived: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name, deployment_id=deployment_id, project_id=project_id, is_archived=is_archived
    )


def _non_cron_schedule() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        schedule=SimpleNamespace(interval=3600),
        active=True,
        created=None,
    )


# --- schedule conversion ---


@pytest.mark.asyncio
async def test_read_deployment_schedules_keeps_cron_only_for_cron_schedules() -> None:
    cron = _fake_schedule(uuid.uuid4())
    interval = _non_cron_schedule()
    client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[interval, cron]))

    schedules = await PrefectScheduleSession(client).read_deployment_schedules(uuid.uuid4())

    assert [(s.id, s.cron, s.timezone) for s in schedules] == [
        (interval.id, None, None),
        (cron.id, "0 2 * * *", "Asia/Tokyo"),
    ]


# --- _resolve_cron_schedule ---


@pytest.mark.asyncio
async def test_resolve_cron_schedule_found() -> None:
    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    schedule = _fake_schedule(schedule_id)
    flow = _flow(deployment_id=str(deployment_id))
    client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[schedule]))
    service = _service([flow])

    result = await service._resolve_cron_schedule(
        PrefectScheduleSession(client), str(schedule_id), "proj-1"
    )

    assert result is not None
    found_flow, found_deployment_uuid, found_schedule = result
    assert found_flow is flow
    assert found_deployment_uuid == deployment_id
    assert found_schedule.id == schedule_id


@pytest.mark.asyncio
async def test_resolve_cron_schedule_not_found() -> None:
    deployment_id = uuid.uuid4()
    flow = _flow(deployment_id=str(deployment_id))
    client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[]))
    service = _service([flow])

    result = await service._resolve_cron_schedule(
        PrefectScheduleSession(client), str(uuid.uuid4()), "proj-1"
    )

    assert result is None


@pytest.mark.asyncio
async def test_resolve_cron_schedule_invalid_uuid() -> None:
    client = SimpleNamespace(read_deployment_schedules=AsyncMock())
    service = _service([])

    result = await service._resolve_cron_schedule(
        PrefectScheduleSession(client), "not-a-uuid", "proj-1"
    )

    assert result is None
    client.read_deployment_schedules.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_cron_schedule_skips_flow_whose_read_fails() -> None:
    """A flow whose deployment schedules can't be read is skipped, not fatal."""
    schedule_id = uuid.uuid4()
    bad_deployment_id = uuid.uuid4()
    good_deployment_id = uuid.uuid4()
    schedule = _fake_schedule(schedule_id)
    bad_flow = _flow(name="bad", deployment_id=str(bad_deployment_id))
    good_flow = _flow(name="good", deployment_id=str(good_deployment_id))

    async def read_schedules(deployment_uuid: uuid.UUID) -> list[object]:
        if deployment_uuid == bad_deployment_id:
            raise RuntimeError("boom")
        return [schedule]

    client = SimpleNamespace(read_deployment_schedules=AsyncMock(side_effect=read_schedules))
    service = _service([bad_flow, good_flow])

    result = await service._resolve_cron_schedule(
        PrefectScheduleSession(client), str(schedule_id), "proj-1"
    )

    assert result is not None
    found_flow, found_deployment_uuid, _found_schedule = result
    assert found_flow is good_flow
    assert found_deployment_uuid == good_deployment_id


@pytest.mark.asyncio
async def test_resolve_cron_schedule_skips_flow_without_deployment() -> None:
    """A flow with no deployment_id is skipped without querying Prefect."""
    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    schedule = _fake_schedule(schedule_id)
    no_deploy_flow = _flow(name="nodeploy", deployment_id=None)
    flow = _flow(deployment_id=str(deployment_id))
    client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[schedule]))
    service = _service([no_deploy_flow, flow])

    result = await service._resolve_cron_schedule(
        PrefectScheduleSession(client), str(schedule_id), "proj-1"
    )

    assert result is not None
    assert result[0] is flow
    client.read_deployment_schedules.assert_awaited_once_with(deployment_id)


# --- update_schedule ---


@pytest.mark.asyncio
async def test_update_schedule_updates_cron_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """Updating cron patches the matched schedule; nothing is deleted or recreated."""
    _use_plain_prefect_schemas(monkeypatch)

    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    schedule = _fake_schedule(schedule_id, cron="0 2 * * *", timezone="Asia/Tokyo")
    flow = _flow(deployment_id=str(deployment_id))

    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[schedule]),
        update_deployment_schedule=AsyncMock(),
        delete_deployment_schedule=AsyncMock(),
        create_deployment_schedules=AsyncMock(),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    service = _service([flow])
    request = UpdateScheduleRequest(active=False, cron="0 3 * * *", timezone="Asia/Tokyo")

    response = await service.update_schedule(str(schedule_id), request, "user", "proj-1")

    client.delete_deployment_schedule.assert_not_called()
    client.create_deployment_schedules.assert_not_called()
    client.update_deployment_schedule.assert_awaited_once()
    args, kwargs = client.update_deployment_schedule.await_args
    assert args == (deployment_id, schedule_id)
    assert kwargs["active"] is False
    assert kwargs["schedule"].cron == "0 3 * * *"
    assert response.schedule_id == str(schedule_id)


@pytest.mark.asyncio
async def test_update_schedule_active_only_leaves_cron_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    schedule = _fake_schedule(schedule_id)
    flow = _flow(deployment_id=str(deployment_id))

    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[schedule]),
        update_deployment_schedule=AsyncMock(),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    service = _service([flow])
    request = UpdateScheduleRequest(active=False)

    await service.update_schedule(str(schedule_id), request, "user", "proj-1")

    client.update_deployment_schedule.assert_awaited_once_with(
        deployment_id, schedule_id, active=False
    )


@pytest.mark.asyncio
async def test_update_schedule_not_found_raises_404(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[]))
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    service = _service([])
    request = UpdateScheduleRequest(active=True)

    with pytest.raises(NotFoundError) as exc_info:
        await service.update_schedule(str(uuid.uuid4()), request, "user", "proj-1")

    assert exc_info.value.status_code == 404


# --- delete_schedule ---


@pytest.mark.asyncio
async def test_delete_schedule_deletes_only_matched_cron_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    other_schedule_id = uuid.uuid4()
    target = _fake_schedule(schedule_id)
    other = _fake_schedule(other_schedule_id, cron="0 5 * * *")
    flow = _flow(deployment_id=str(deployment_id))

    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[target, other]),
        delete_deployment_schedule=AsyncMock(),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    service = _service([flow])

    response = await service.delete_schedule(str(schedule_id), "user", "proj-1")

    client.delete_deployment_schedule.assert_awaited_once_with(deployment_id, schedule_id)
    assert response.schedule_type == "cron"
    assert response.schedule_id == str(schedule_id)


@pytest.mark.asyncio
async def test_delete_schedule_falls_back_to_one_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A schedule_id that doesn't match any cron schedule is tried as a flow_run_id."""
    flow_run_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    flow = _flow(deployment_id=str(deployment_id))
    flow_run = SimpleNamespace(
        id=flow_run_id, deployment_id=deployment_id, parameters={}, state=None
    )

    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[]),
        read_flow_run=AsyncMock(return_value=flow_run),
        delete_flow_run=AsyncMock(),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    service = _service([flow])

    response = await service.delete_schedule(str(flow_run_id), "user", "proj-1")

    client.delete_flow_run.assert_awaited_once_with(flow_run_id)
    assert response.schedule_type == "one-time"
    assert response.schedule_id == str(flow_run_id)


@pytest.mark.asyncio
async def test_delete_schedule_not_found_raises_404(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[]),
        read_flow_run=AsyncMock(side_effect=Exception("not found")),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    service = _service([])

    with pytest.raises(NotFoundError) as exc_info:
        await service.delete_schedule(str(uuid.uuid4()), "user", "proj-1")

    assert exc_info.value.status_code == 404


# --- list_all_schedules / list_flow_schedules ---


@pytest.mark.asyncio
async def test_list_all_schedules_returns_cron_schedules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cron schedules are collected across flows; non-cron schedules are ignored."""
    deployment_id = uuid.uuid4()
    schedule_id = uuid.uuid4()
    flow = _flow(deployment_id=str(deployment_id))
    deployment = SimpleNamespace(
        id=deployment_id,
        schedules=[_fake_schedule(schedule_id), _non_cron_schedule()],
        created=None,
    )
    client = SimpleNamespace(
        read_deployments=AsyncMock(return_value=[deployment]),
        read_flow_runs=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    service = _service([flow])

    response = await service.list_all_schedules("user", "proj-1")

    assert [s.schedule_id for s in response.schedules] == [str(schedule_id)]
    summary = response.schedules[0]
    assert summary.schedule_type == "cron"
    assert summary.cron == "0 2 * * *"
    assert summary.flow_name == "myflow"


@pytest.mark.asyncio
async def test_list_flow_schedules_returns_cron_schedules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Schedules for a named flow include its cron schedules."""
    deployment_id = uuid.uuid4()
    schedule_id = uuid.uuid4()
    flow = _flow(deployment_id=str(deployment_id))
    deployment = SimpleNamespace(
        id=deployment_id, schedules=[_fake_schedule(schedule_id)], created=None
    )
    client = SimpleNamespace(
        read_deployment=AsyncMock(return_value=deployment),
        read_flow_runs=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    service = _service([flow])

    response = await service.list_flow_schedules("myflow", "user", "proj-1")

    assert [s.schedule_id for s in response.schedules] == [str(schedule_id)]
    assert response.schedules[0].schedule_type == "cron"


@pytest.mark.asyncio
async def test_list_all_schedules_returns_upcoming_runs_with_target_chip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scheduled runs are read soonest first and carry their target chip."""
    deployment_id = uuid.uuid4()
    flow = SimpleNamespace(
        name="myflow", deployment_id=str(deployment_id), project_id="proj-1", chip_id="chip-default"
    )
    now = datetime.now(UTC)
    later_run = SimpleNamespace(
        id=uuid.uuid4(),
        deployment_id=deployment_id,
        next_scheduled_start_time=now + timedelta(hours=2),
        created=now,
        parameters={},
    )
    sooner_run = SimpleNamespace(
        id=uuid.uuid4(),
        deployment_id=deployment_id,
        next_scheduled_start_time=now + timedelta(hours=1),
        created=now,
        parameters={"chip_id": "chip-override"},
    )
    past_run = SimpleNamespace(
        id=uuid.uuid4(),
        deployment_id=deployment_id,
        next_scheduled_start_time=now - timedelta(minutes=5),
        created=now,
        parameters={},
    )
    client = SimpleNamespace(
        read_deployments=AsyncMock(
            return_value=[SimpleNamespace(id=deployment_id, schedules=[], created=None)]
        ),
        read_flow_runs=AsyncMock(return_value=[later_run, past_run, sooner_run]),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    service = _service([flow])

    response = await service.list_all_schedules("user", "proj-1")

    assert client.read_flow_runs.await_args is not None
    assert (
        client.read_flow_runs.await_args.kwargs["sort"] == FlowRunSort.NEXT_SCHEDULED_START_TIME_ASC
    )
    assert [s.schedule_id for s in response.schedules] == [str(sooner_run.id), str(later_run.id)]
    assert [s.chip_id for s in response.schedules] == ["chip-override", "chip-default"]


@pytest.mark.asyncio
@pytest.mark.parametrize("all_flows", [True, False])
async def test_upcoming_runs_are_filtered_before_prefect_limit(
    monkeypatch: pytest.MonkeyPatch, all_flows: bool
) -> None:
    """Overdue scheduled runs must not consume the upcoming query's limit."""
    now = datetime.now(UTC)
    deployment_id = uuid.uuid4()
    flow = SimpleNamespace(
        name="myflow", deployment_id=str(deployment_id), project_id="proj-1", chip_id=None
    )
    runs = [
        SimpleNamespace(
            id=uuid.uuid4(),
            deployment_id=deployment_id,
            next_scheduled_start_time=now + timedelta(minutes=minute),
            created=now,
            parameters={},
        )
        for minute in [*range(-60, 0), 60]
    ]
    monkeypatch.setattr(prefect_schedules, "FlowRunFilter", SimpleNamespace)
    monkeypatch.setattr(
        prefect_schedules,
        "FlowRunFilterNextScheduledStartTime",
        SimpleNamespace(model_validate=lambda values: SimpleNamespace(**values)),
    )

    async def read_runs(**kwargs):
        query = kwargs["flow_run_filter"]
        cutoff = query.next_scheduled_start_time.after_
        assert now <= cutoff <= datetime.now(UTC)
        matching = [run for run in runs if run.next_scheduled_start_time >= cutoff]
        offset = kwargs.get("offset", 0)
        return matching[offset : offset + kwargs["limit"]]

    client = SimpleNamespace(
        read_deployment=AsyncMock(
            return_value=SimpleNamespace(id=deployment_id, schedules=[], created=None)
        ),
        read_deployments=AsyncMock(
            return_value=[SimpleNamespace(id=deployment_id, schedules=[], created=None)]
        ),
        read_flow_runs=AsyncMock(side_effect=read_runs),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    service = _service([flow])
    if all_flows:
        response = await service.list_all_schedules("user", "proj-1")
    else:
        response = await service.list_flow_schedules("myflow", "user", "proj-1")
    assert [entry.schedule_id for entry in response.schedules] == [str(runs[-1].id)]


@pytest.mark.asyncio
async def test_list_all_schedules_reads_every_flow_in_one_request_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deployments and upcoming runs of all flows are read with one filtered call each."""
    now = datetime.now(UTC)
    first_id, second_id = uuid.uuid4(), uuid.uuid4()
    first_schedule, second_schedule = uuid.uuid4(), uuid.uuid4()
    flows: list[object] = [
        _flow("first", str(first_id)),
        _flow("no-deployment", None),
        _flow("bad-deployment", "not-a-uuid"),
        _flow("second", str(second_id)),
    ]
    deployments = [
        SimpleNamespace(id=second_id, schedules=[_fake_schedule(second_schedule)], created=None),
        SimpleNamespace(id=first_id, schedules=[_fake_schedule(first_schedule)], created=None),
    ]
    run = SimpleNamespace(
        id=uuid.uuid4(),
        deployment_id=second_id,
        next_scheduled_start_time=now + timedelta(hours=1),
        created=now,
        parameters={},
    )
    client = SimpleNamespace(
        read_deployment=AsyncMock(),
        read_deployments=AsyncMock(return_value=deployments),
        read_flow_runs=AsyncMock(return_value=[run]),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    monkeypatch.setattr(prefect_schedules, "DeploymentFilter", SimpleNamespace)
    monkeypatch.setattr(prefect_schedules, "DeploymentFilterId", SimpleNamespace)

    response = await _service(flows).list_all_schedules("user", "proj-1")

    client.read_deployment.assert_not_awaited()
    client.read_deployments.assert_awaited_once()
    client.read_flow_runs.assert_awaited_once()
    for call in (client.read_deployments, client.read_flow_runs):
        assert call.await_args is not None
        deployment_filter = call.await_args.kwargs["deployment_filter"]
        assert deployment_filter.id.any_ == [first_id, second_id]
    assert [(s.flow_name, s.schedule_type) for s in response.schedules] == [
        ("second", "one-time"),
        ("first", "cron"),
        ("second", "cron"),
    ]


@pytest.mark.asyncio
async def test_list_all_schedules_pages_upcoming_runs_up_to_the_requested_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs are paged by Prefect's request limit until ``offset + limit`` are read."""
    now = datetime.now(UTC)
    deployment_id = uuid.uuid4()
    runs = [
        SimpleNamespace(
            id=uuid.uuid4(),
            deployment_id=deployment_id,
            next_scheduled_start_time=now + timedelta(minutes=minute + 1),
            created=now,
            parameters={},
        )
        for minute in range(260)
    ]
    pages: list[tuple[int, int]] = []

    async def read_runs(**kwargs: object) -> list[SimpleNamespace]:
        offset, limit = cast("int", kwargs["offset"]), cast("int", kwargs["limit"])
        pages.append((offset, limit))
        return runs[offset : offset + limit]

    client = SimpleNamespace(
        read_deployments=AsyncMock(
            return_value=[SimpleNamespace(id=deployment_id, schedules=[], created=None)]
        ),
        read_flow_runs=AsyncMock(side_effect=read_runs),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    response = await _service([_flow(deployment_id=str(deployment_id))]).list_all_schedules(
        "user", "proj-1", limit=100, offset=150
    )

    assert pages == [(0, 200), (200, 50)]
    assert [s.schedule_id for s in response.schedules] == [str(r.id) for r in runs[150:250]]


@pytest.mark.asyncio
async def test_list_all_schedules_without_deployments_skips_prefect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_client() -> None:
        raise AssertionError("Prefect must not be called")

    monkeypatch.setattr(prefect_schedules, "get_client", no_client)

    response = await _service([_flow(deployment_id=None)]).list_all_schedules("user", "proj-1")

    assert response.schedules == []


@pytest.mark.asyncio
async def test_flow_lookups_run_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Synchronous repository reads are handed to a worker thread."""
    offloaded: list[Callable[..., object]] = []
    real_to_thread = flow_schedule_service.asyncio.to_thread

    async def recording_to_thread(
        func: Callable[..., object], /, *args: object, **kwargs: object
    ) -> object:
        offloaded.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(flow_schedule_service.asyncio, "to_thread", recording_to_thread)
    client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[]))
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    repo = _FakeFlowRepo([_flow(deployment_id=str(uuid.uuid4()))])
    service = FlowScheduleService(flow_repository=cast("MongoFlowRepository", repo))

    await service.list_all_schedules("user", "proj-1")
    with pytest.raises(NotFoundError):
        await service.list_flow_schedules("missing", "user", "proj-1")

    assert offloaded == [repo.list_by_project, repo.find_by_project_and_name]


# --- _schedule_cron ---


def _use_plain_prefect_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    """Swap the Prefect schema classes (stubbed by conftest) for plain records."""
    monkeypatch.setattr(
        prefect_schedules,
        "CronSchedule",
        lambda cron, timezone: SimpleNamespace(cron=cron, timezone=timezone),
    )
    monkeypatch.setattr(
        prefect_schedules,
        "DeploymentUpdate",
        lambda parameters: SimpleNamespace(parameters=parameters),
    )
    monkeypatch.setattr(
        prefect_schedules,
        "Scheduled",
        lambda scheduled_time: SimpleNamespace(type="SCHEDULED", scheduled_time=scheduled_time),
    )


def _scheduling_client(
    *, existing: list[object] | None = None, created_id: uuid.UUID | None = None
) -> SimpleNamespace:
    """A Prefect client stand-in for creating cron and one-time schedules."""
    created_id = created_id or uuid.uuid4()
    return SimpleNamespace(
        read_deployment=AsyncMock(),
        read_deployment_schedules=AsyncMock(return_value=existing or []),
        create_deployment_schedules=AsyncMock(return_value=[SimpleNamespace(id=created_id)]),
        update_deployment=AsyncMock(),
        create_flow_run_from_deployment=AsyncMock(return_value=SimpleNamespace(id=created_id)),
        delete_deployment_schedule=AsyncMock(),
        delete_flow_run=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_schedule_cron_creates_the_schedule_and_stores_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cron scheduling adds a Prefect schedule and stores the run parameters on the deployment."""
    deployment_id = uuid.uuid4()
    schedule_id = uuid.uuid4()
    client = _scheduling_client(created_id=schedule_id)
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    _use_plain_prefect_schemas(monkeypatch)
    request = ScheduleFlowRequest(cron="0 2 * * *", timezone="Asia/Tokyo", active=False)

    response = await _service([])._schedule_cron(
        "myflow", request, str(deployment_id), {"param": 1}
    )

    client.create_deployment_schedules.assert_awaited_once()
    create_args = client.create_deployment_schedules.await_args
    assert create_args is not None
    assert create_args.args[0] == deployment_id
    [(schedule, active)] = create_args.args[1]
    assert (schedule.cron, schedule.timezone, active) == ("0 2 * * *", "Asia/Tokyo", False)
    update_args = client.update_deployment.await_args
    assert update_args is not None
    assert update_args.args[0] == deployment_id
    assert update_args.args[1].parameters == {"param": 1}
    assert response.schedule_id == str(schedule_id)
    assert response.schedule_type == "cron"
    assert response.cron == "0 2 * * *"
    assert response.active is False
    assert response.next_run is not None


@pytest.mark.asyncio
async def test_schedule_cron_rejects_a_duplicate_cron_and_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cron already on the deployment with the same timezone is refused with 409."""
    client = _scheduling_client(existing=[_fake_schedule(uuid.uuid4(), cron="0 2 * * *")])
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(ConflictError) as exc_info:
        await _service([])._schedule_cron(
            "myflow", ScheduleFlowRequest(cron="0 2 * * *"), str(uuid.uuid4()), {}
        )

    assert exc_info.value.status_code == 409
    client.create_deployment_schedules.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_cron_allows_the_same_cron_in_another_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only an identical (cron, timezone) pair counts as a duplicate."""
    client = _scheduling_client(existing=[_fake_schedule(uuid.uuid4(), timezone="UTC")])
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    await _service([])._schedule_cron(
        "myflow", ScheduleFlowRequest(cron="0 2 * * *"), str(uuid.uuid4()), {}
    )

    client.create_deployment_schedules.assert_awaited_once()
    client.update_deployment.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_cron_reports_a_prefect_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unexpected Prefect error becomes a 500 that does not echo its text."""
    client = _scheduling_client()
    client.create_deployment_schedules.side_effect = RuntimeError("prefect at /srv/secret")
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(OperationFailedError) as exc_info:
        await _service([])._schedule_cron(
            "myflow", ScheduleFlowRequest(cron="0 2 * * *"), str(uuid.uuid4()), {}
        )

    raised = exc_info.value
    assert raised.status_code == 500
    assert raised.code == "schedule_create_failed"
    assert raised.detail == "Failed to set cron schedule"
    assert isinstance(raised.__cause__, RuntimeError)


@pytest.mark.asyncio
async def test_schedule_one_time_creates_a_scheduled_flow_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A one-time schedule is a flow run in the Scheduled state at the requested time."""
    deployment_id = uuid.uuid4()
    run_id = uuid.uuid4()
    client = _scheduling_client(created_id=run_id)
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    _use_plain_prefect_schemas(monkeypatch)
    later = (datetime.now(UTC) + timedelta(hours=1)).replace(microsecond=0)

    response = await _service([])._schedule_one_time(
        "myflow",
        ScheduleFlowRequest(scheduled_time=later.isoformat()),
        str(deployment_id),
        {"param": 1},
    )

    call = client.create_flow_run_from_deployment.await_args
    assert call is not None
    assert call.kwargs["deployment_id"] == deployment_id
    assert call.kwargs["parameters"] == {"param": 1}
    state = call.kwargs["state"]
    assert state.type == "SCHEDULED"
    assert state.scheduled_time == later
    assert response.schedule_id == str(run_id)
    assert response.schedule_type == "one-time"
    assert response.next_run == later


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled_time", ["not-a-time", "2000-01-01T00:00:00+00:00"])
async def test_schedule_one_time_rejects_an_invalid_or_past_time(
    monkeypatch: pytest.MonkeyPatch, scheduled_time: str
) -> None:
    """A malformed or past scheduled_time is a 400 and never reaches Prefect."""
    client = _scheduling_client()
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(ValidationError) as exc_info:
        await _service([])._schedule_one_time(
            "myflow", ScheduleFlowRequest(scheduled_time=scheduled_time), str(uuid.uuid4()), {}
        )

    assert exc_info.value.status_code == 400
    client.create_flow_run_from_deployment.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_one_time_rejects_a_deployment_id_that_is_not_a_uuid() -> None:
    """A stored deployment ID that is not a UUID asks for a re-save."""
    later = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(ValidationError) as exc_info:
        await _service([])._schedule_one_time(
            "myflow", ScheduleFlowRequest(scheduled_time=later.isoformat()), "dep-1", {}
        )

    assert exc_info.value.status_code == 400
    assert "Please re-save the flow" in exc_info.value.detail


# --- archived flows ---


@pytest.mark.asyncio
async def test_schedule_flow_rejects_an_archived_flow() -> None:
    """An archived flow cannot get a new schedule."""
    service = _service([_flow(deployment_id=str(uuid.uuid4()), is_archived=True)])
    request = ScheduleFlowRequest(cron="0 2 * * *")

    with pytest.raises(ValidationError) as exc_info:
        await service.schedule_flow("myflow", request, "user", "proj-1")

    assert exc_info.value.status_code == 400
    assert "archived" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_update_schedule_refuses_to_activate_an_archived_flow_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paused schedule of an archived flow stays paused until the flow is restored."""
    schedule_id = uuid.uuid4()
    flow = _flow(deployment_id=str(uuid.uuid4()), is_archived=True)
    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[_fake_schedule(schedule_id)]),
        update_deployment_schedule=AsyncMock(),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(ValidationError) as exc_info:
        await _service([flow]).update_schedule(
            str(schedule_id), UpdateScheduleRequest(active=True), "user", "proj-1"
        )

    assert exc_info.value.status_code == 400
    client.update_deployment_schedule.assert_not_called()


@pytest.mark.asyncio
async def test_update_schedule_can_pause_an_archived_flow_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pausing a schedule of an archived flow is still allowed."""
    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    flow = _flow(deployment_id=str(deployment_id), is_archived=True)
    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[_fake_schedule(schedule_id)]),
        update_deployment_schedule=AsyncMock(),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    await _service([flow]).update_schedule(
        str(schedule_id), UpdateScheduleRequest(active=False), "user", "proj-1"
    )

    client.update_deployment_schedule.assert_awaited_once_with(
        deployment_id, schedule_id, active=False
    )


def _schedulable_flow(deployment_id: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(
        name="myflow",
        deployment_id=str(deployment_id),
        project_id="proj-1",
        is_archived=False,
        chip_id="64Qv3",
        default_parameters={},
        tags=[],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["cron", "one-time"])
async def test_schedule_flow_removes_a_schedule_created_after_a_concurrent_archive(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """An archive that completes during the Prefect write cannot leave the new schedule."""
    deployment_id = uuid.uuid4()
    created_id = uuid.uuid4()
    flow = _schedulable_flow(deployment_id)
    client = _scheduling_client(created_id=created_id)

    def archive(*_args: object, **_kwargs: object) -> None:
        flow.is_archived = True

    client.update_deployment.side_effect = archive
    client.create_flow_run_from_deployment.side_effect = lambda **_kwargs: (
        archive(),
        SimpleNamespace(id=created_id),
    )[1]
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    service = _service([flow])
    if kind == "cron":
        request = ScheduleFlowRequest(cron="0 2 * * *")
    else:
        later = datetime.now(UTC) + timedelta(hours=1)
        request = ScheduleFlowRequest(scheduled_time=later.isoformat())

    with pytest.raises(ValidationError) as exc_info:
        await service.schedule_flow("myflow", request, "user", "proj-1")

    assert exc_info.value.status_code == 400
    assert "archived" in str(exc_info.value.detail)
    if kind == "cron":
        client.delete_deployment_schedule.assert_awaited_once_with(deployment_id, created_id)
        client.delete_flow_run.assert_not_called()
    else:
        client.delete_flow_run.assert_awaited_once_with(created_id)
        client.delete_deployment_schedule.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_flow_reports_a_schedule_it_could_not_remove_after_an_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed removal is surfaced as 503 instead of a silent stray schedule."""
    flow = _schedulable_flow(uuid.uuid4())
    client = _scheduling_client()
    client.delete_deployment_schedule.side_effect = RuntimeError("timeout")

    def archive(*_args: object, **_kwargs: object) -> None:
        flow.is_archived = True

    client.update_deployment.side_effect = archive
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    service = _service([flow])

    with pytest.raises(ExternalDependencyError) as exc_info:
        await service.schedule_flow("myflow", ScheduleFlowRequest(cron="0 2 * * *"), "u", "proj-1")

    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_update_schedule_pauses_again_when_the_flow_is_archived_during_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Activating a schedule while the flow is archived leaves the schedule paused."""
    schedule_id = uuid.uuid4()
    deployment_id = uuid.uuid4()
    flow = _flow(deployment_id=str(deployment_id))

    async def activate_and_archive(*_args: object, **_kwargs: object) -> None:
        flow.is_archived = True

    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(
            return_value=[_fake_schedule(schedule_id, active=False)]
        ),
        update_deployment_schedule=AsyncMock(side_effect=activate_and_archive),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(ValidationError) as exc_info:
        await _service([flow]).update_schedule(
            str(schedule_id), UpdateScheduleRequest(active=True), "user", "proj-1"
        )

    assert exc_info.value.status_code == 400
    calls = client.update_deployment_schedule.await_args_list
    assert [call.kwargs["active"] for call in calls] == [True, False]
    assert calls[-1].args == (deployment_id, schedule_id)


@pytest.mark.asyncio
async def test_update_schedule_reports_a_schedule_it_could_not_pause_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed re-pause after a concurrent archive is a 503 saying the schedule may be active."""
    schedule_id = uuid.uuid4()
    flow = _flow(deployment_id=str(uuid.uuid4()))

    async def activate_then_fail(*_args: object, active: bool, **_kwargs: object) -> None:
        if active:
            flow.is_archived = True
            return
        raise RuntimeError("timeout")

    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(
            return_value=[_fake_schedule(schedule_id, active=False)]
        ),
        update_deployment_schedule=AsyncMock(side_effect=activate_then_fail),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(ExternalDependencyError) as exc_info:
        await _service([flow]).update_schedule(
            str(schedule_id), UpdateScheduleRequest(active=True), "user", "proj-1"
        )

    assert exc_info.value.status_code == 503
    assert "may still be active" in str(exc_info.value.detail)
    assert "Archive the flow again" in str(exc_info.value.detail)


# --- failures reported through AppError ---


@pytest.mark.asyncio
async def test_update_schedule_wraps_an_unexpected_failure_without_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected Prefect failure becomes an OperationFailedError chained to its cause."""
    schedule_id = uuid.uuid4()
    flow = _flow(deployment_id=str(uuid.uuid4()))
    client = SimpleNamespace(
        read_deployment_schedules=AsyncMock(return_value=[_fake_schedule(schedule_id)]),
        update_deployment_schedule=AsyncMock(side_effect=RuntimeError("prefect at /srv/secret")),
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(OperationFailedError) as exc_info:
        await _service([flow]).update_schedule(
            str(schedule_id), UpdateScheduleRequest(active=False), "user", "proj-1"
        )

    error = exc_info.value
    assert error.code == "schedule_update_failed"
    assert error.status_code == 500
    assert "/srv/secret" not in error.detail
    assert isinstance(error.__cause__, RuntimeError)


@pytest.mark.asyncio
async def test_schedule_flow_hides_the_prefect_error_of_a_missing_deployment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deployment Prefect cannot read is a 400 that does not echo Prefect's error text."""
    flow = _schedulable_flow(uuid.uuid4())
    client = SimpleNamespace(
        read_deployment=AsyncMock(side_effect=RuntimeError("prefect at /srv/secret"))
    )
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(ValidationError) as exc_info:
        await _service([flow]).schedule_flow(
            "myflow", ScheduleFlowRequest(cron="0 2 * * *"), "user", "proj-1"
        )

    assert "deployment not found in Prefect" in exc_info.value.detail
    assert "/srv/secret" not in exc_info.value.detail


def _status_error(
    status: int, *, json: object | None = None, text: str = ""
) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://prefect-server/api/deployments/schedules")
    if json is not None:
        response = httpx.Response(status, json=json, request=request)
    else:
        response = httpx.Response(status, text=text, request=request)
    return httpx.HTTPStatusError("upstream error", request=request, response=response)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (409, ConflictError),
        (404, NotFoundError),
        (400, ValidationError),
        (422, ValidationError),
    ],
)
async def test_schedule_cron_maps_a_prefect_client_error(
    monkeypatch: pytest.MonkeyPatch, status: int, error_type: type[Exception]
) -> None:
    """A 4xx answer keeps its status and passes on only the upstream ``detail`` string."""
    error = _status_error(status, json={"detail": "A schedule already exists"})
    client = _scheduling_client()
    client.create_deployment_schedules.side_effect = error
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))

    with pytest.raises(error_type) as exc_info:
        await _service([])._schedule_cron(
            "myflow", ScheduleFlowRequest(cron="0 2 * * *"), str(uuid.uuid4()), {}
        )

    raised = exc_info.value
    assert isinstance(raised, ValidationError | ConflictError | NotFoundError)
    assert raised.status_code == status
    assert raised.detail == "Failed to set cron schedule: A schedule already exists"
    assert raised.__cause__ is error


@pytest.mark.asyncio
async def test_schedule_one_time_hides_a_prefect_server_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 5xx answer becomes an OperationFailedError that does not echo the upstream body."""
    error = _status_error(500, text="Traceback: /srv/secret/flow.py")
    client = _scheduling_client()
    client.create_flow_run_from_deployment.side_effect = error
    monkeypatch.setattr(prefect_schedules, "get_client", lambda: _ClientCtx(client))
    later = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(OperationFailedError) as exc_info:
        await _service([])._schedule_one_time(
            "myflow", ScheduleFlowRequest(scheduled_time=later.isoformat()), str(uuid.uuid4()), {}
        )

    raised = exc_info.value
    assert raised.code == "schedule_create_failed"
    assert raised.detail == "Failed to create one-time schedule"
    assert "/srv/secret" not in raised.detail
    assert raised.__cause__ is error


# --- an orchestrator other than Prefect ---


class _FakeScheduleSession:
    """Schedule session holding one deployment and its scheduled runs in memory."""

    def __init__(self, deployment: DeploymentSnapshot, runs: list[ScheduledRun]) -> None:
        self.deployment = deployment
        self.runs = runs
        self.deleted_runs: list[uuid.UUID] = []

    async def read_deployment(self, deployment_id: uuid.UUID | str) -> DeploymentSnapshot:
        assert str(deployment_id) == str(self.deployment.id)
        return self.deployment

    async def read_upcoming_runs(
        self,
        deployment_ids: Sequence[uuid.UUID],
        *,
        after: datetime,
        limit: int,
        offset: int = 0,
    ) -> list[ScheduledRun]:
        upcoming = [
            run
            for run in self.runs
            if run.deployment_id in deployment_ids
            and run.next_scheduled_start_time is not None
            and run.next_scheduled_start_time > after
        ]
        return upcoming[offset : offset + limit]

    async def read_deployment_schedules(self, deployment_id: uuid.UUID) -> list[DeploymentSchedule]:
        return list(self.deployment.schedules)

    async def read_flow_run(self, flow_run_id: uuid.UUID) -> FlowRunSnapshot:
        run = next(run for run in self.runs if run.id == flow_run_id)
        return FlowRunSnapshot(
            id=run.id, deployment_id=run.deployment_id, parameters=run.parameters, state=None
        )

    async def delete_flow_run(self, flow_run_id: uuid.UUID) -> None:
        self.deleted_runs.append(flow_run_id)


class _FakeSchedules:
    def __init__(self, session: _FakeScheduleSession) -> None:
        self._session = session

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[_FakeScheduleSession, None]:
        yield self._session


def _in_memory_service(flows: list[object], session: _FakeScheduleSession) -> FlowScheduleService:
    return FlowScheduleService(
        flow_repository=cast("MongoFlowRepository", _FakeFlowRepo(flows)),
        schedules=cast("ScheduleOrchestrator", _FakeSchedules(session)),
    )


@pytest.mark.asyncio
async def test_list_flow_schedules_reads_an_injected_orchestrator() -> None:
    """Cron schedules and upcoming runs come from the injected orchestrator, not Prefect."""
    now = datetime.now(UTC)
    deployment_id, cron_id, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    deployment = DeploymentSnapshot(
        id=deployment_id,
        created=now,
        schedules=(
            DeploymentSchedule(
                id=cron_id,
                cron="0 2 * * *",
                timezone="UTC",
                active=True,
                created=None,
                parameters={"chip_id": "chip-cron"},
            ),
            DeploymentSchedule(
                id=uuid.uuid4(), cron=None, timezone=None, active=True, created=None, parameters={}
            ),
        ),
    )
    run = ScheduledRun(
        id=run_id,
        deployment_id=deployment_id,
        next_scheduled_start_time=now + timedelta(hours=1),
        created=now,
        parameters={},
    )
    session = _FakeScheduleSession(deployment, [run])
    flow = SimpleNamespace(
        name="myflow", deployment_id=str(deployment_id), project_id="proj-1", chip_id="chip-1"
    )

    response = await _in_memory_service([flow], session).list_flow_schedules(
        "myflow", "user", "proj-1"
    )

    assert [(s.schedule_id, s.schedule_type, s.chip_id) for s in response.schedules] == [
        (str(cron_id), "cron", "chip-cron"),
        (str(run_id), "one-time", "chip-1"),
    ]


@pytest.mark.asyncio
async def test_delete_schedule_deletes_a_one_time_run_through_the_orchestrator() -> None:
    now = datetime.now(UTC)
    deployment_id, run_id = uuid.uuid4(), uuid.uuid4()
    session = _FakeScheduleSession(
        DeploymentSnapshot(id=deployment_id, created=now, schedules=()),
        [
            ScheduledRun(
                id=run_id,
                deployment_id=deployment_id,
                next_scheduled_start_time=now + timedelta(hours=1),
                created=now,
                parameters={},
            )
        ],
    )
    flow = _flow(deployment_id=str(deployment_id))

    response = await _in_memory_service([flow], session).delete_schedule(
        str(run_id), "user", "proj-1"
    )

    assert response.schedule_type == "one-time"
    assert session.deleted_runs == [run_id]
