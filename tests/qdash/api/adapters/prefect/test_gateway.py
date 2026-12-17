"""Tests for the Prefect gateway wrapper."""

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from typing_extensions import override

from qdash.api.adapters.prefect import gateway as prefect_gateway
from qdash.api.adapters.prefect.gateway import (
    DEFAULT_PREFECT_DISPATCH_TIMEOUT_SECONDS,
    PrefectGateway,
)
from qdash.api.services.orchestration import SchedulePauseError, SystemDeploymentUnavailable


class _FakeClient:
    """Prefect client stub returning fixed identifiers."""

    def __init__(
        self,
        *,
        flow_run_id: str = "flow-run-1",
        deployment_id: str = "deployment-1",
        read_failure: Exception | None = None,
        delete_failure: Exception | None = None,
        parameter_schema: Any = None,
    ) -> None:
        self.parameter_schema = parameter_schema
        self.flow_run_id = flow_run_id
        self.deployment_id = deployment_id
        self.read_failure = read_failure
        self.delete_failure = delete_failure
        self.created: list[dict[str, Any]] = []
        self.deleted: list[Any] = []

    async def create_flow_run_from_deployment(
        self,
        *,
        deployment_id: Any,
        parameters: dict[str, Any],
    ) -> Any:
        """Record the dispatch and return a stub flow run."""
        self.created.append({"deployment_id": deployment_id, "parameters": parameters})
        return type("FlowRun", (), {"id": self.flow_run_id})()

    async def read_deployment_by_name(self, deployment_name: str) -> Any:
        """Return a stub deployment or raise the configured failure."""
        if self.read_failure is not None:
            raise self.read_failure
        return type(
            "Deployment",
            (),
            {"id": self.deployment_id, "parameter_openapi_schema": self.parameter_schema},
        )()

    async def delete_deployment(self, deployment_id: Any) -> None:
        """Record the deletion or raise the configured failure."""
        if self.delete_failure is not None:
            raise self.delete_failure
        self.deleted.append(deployment_id)


class _ClientContext:
    """Async context manager yielding the configured client."""

    def __init__(self, client: _FakeClient) -> None:
        self._client = client

    async def __aenter__(self) -> _FakeClient:
        """Return the configured client."""
        return self._client

    async def __aexit__(self, *_args: object) -> None:
        """Do nothing on context exit."""


def _gateway(client: _FakeClient) -> PrefectGateway:
    """Build a gateway whose client factory yields the stub."""
    return PrefectGateway(client_factory=lambda: _ClientContext(client))


@pytest.mark.asyncio
async def test_create_flow_run_returns_the_prefect_run_id() -> None:
    """Creating a run returns its Prefect ID and forwards the parameters."""
    client = _FakeClient(flow_run_id="flow-run-9")

    flow_run_id = await _gateway(client).create_flow_run(
        deployment_id="deployment-1",
        parameters={"chip_id": "chip-1"},
    )

    assert flow_run_id == "flow-run-9"
    assert client.created == [
        {"deployment_id": "deployment-1", "parameters": {"chip_id": "chip-1"}}
    ]


@pytest.mark.asyncio
async def test_read_deployment_id_returns_the_registered_deployment() -> None:
    """A registered system deployment resolves to its ID."""
    client = _FakeClient(deployment_id="deployment-7")

    deployment_id = await _gateway(client).read_deployment_id(
        "calibration-pipeline/system-calibration-pipeline"
    )

    assert str(deployment_id) == "deployment-7"


@pytest.mark.asyncio
async def test_read_deployment_id_reports_an_unregistered_deployment() -> None:
    """A missing system deployment raises the unavailable marker."""
    client = _FakeClient(read_failure=RuntimeError("deployment not found"))

    with pytest.raises(SystemDeploymentUnavailable) as exc_info:
        await _gateway(client).read_deployment_id("single-task-executor/system-single-task")

    assert exc_info.value.deployment_name == "single-task-executor/system-single-task"


@pytest.mark.asyncio
async def test_delete_deployment_removes_the_registered_deployment() -> None:
    """Deleting a flow deployment forwards its ID to Prefect."""
    client = _FakeClient()

    await _gateway(client).delete_deployment("deployment-3")

    assert client.deleted == ["deployment-3"]


@pytest.mark.asyncio
async def test_delete_deployment_tolerates_a_missing_deployment() -> None:
    """A deployment that is already gone does not fail the deletion."""
    client = _FakeClient(delete_failure=RuntimeError("not found"))

    await _gateway(client).delete_deployment("deployment-3")

    assert client.deleted == []


@pytest.mark.asyncio
async def test_create_flow_run_forwards_context_separately_from_parameters():
    from unittest.mock import AsyncMock

    client = AsyncMock(spec=_FakeClient)
    client.create_flow_run_from_deployment = AsyncMock(
        return_value=type("Run", (), {"id": "run-1"})()
    )
    context = {"qdash_target_override": {"qids": ["9"]}}
    await _gateway(client).create_flow_run(
        deployment_id="deployment-1", parameters={}, context=context
    )
    client.create_flow_run_from_deployment.assert_awaited_once_with(
        deployment_id="deployment-1", parameters={}, context=context
    )


@pytest.mark.asyncio
async def test_read_deployment_returns_its_id_and_recorded_schema() -> None:
    """A system deployment is read with the parameter schema it was registered with."""
    schema = {"properties": {"approved_plan": {"x-contract": 1}}}
    deployment = await _gateway(
        _FakeClient(deployment_id="deployment-7", parameter_schema=schema)
    ).read_deployment("calibration-pipeline/system-calibration-pipeline")
    assert deployment.id == "deployment-7"
    assert deployment.parameter_schema == schema


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded", [None, "not a schema", ["approved_plan"]])
async def test_read_deployment_without_a_readable_schema_reports_none(recorded: Any) -> None:
    """A deployment with no schema, or one that is not an object, reports none."""
    deployment = await _gateway(_FakeClient(parameter_schema=recorded)).read_deployment("x/y")
    assert deployment.parameter_schema is None


@pytest.mark.asyncio
async def test_read_deployment_reports_a_missing_deployment() -> None:
    """A deployment that cannot be read is unavailable."""
    with pytest.raises(SystemDeploymentUnavailable):
        await _gateway(_FakeClient(read_failure=RuntimeError("404"))).read_deployment("x/y")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dispatch_timeout", "expected"),
    [(None, DEFAULT_PREFECT_DISPATCH_TIMEOUT_SECONDS), (4.0, 4.0)],
)
async def test_the_default_client_bounds_every_prefect_request(
    monkeypatch: pytest.MonkeyPatch, dispatch_timeout: float | None, expected: float
) -> None:
    """Without an injected factory, the Prefect client is built with an explicit timeout."""
    client = _FakeClient(flow_run_id="flow-run-3")
    settings: list[Any] = []

    def fake_get_client(**client_kwargs: Any) -> _ClientContext:
        settings.append(client_kwargs.get("httpx_settings"))
        return _ClientContext(client)

    monkeypatch.setattr(prefect_gateway, "get_client", fake_get_client)

    gateway = (
        PrefectGateway() if dispatch_timeout is None else PrefectGateway(timeout=dispatch_timeout)
    )
    flow_run_id = await gateway.create_flow_run(deployment_id="deployment-1", parameters={})

    assert flow_run_id == "flow-run-3"
    assert settings == [{"timeout": expected}]


@pytest.mark.asyncio
async def test_a_dispatch_retrying_past_the_deadline_is_cut_off() -> None:
    """Client retries cannot stretch a dispatch beyond the gateway's overall deadline."""
    import asyncio

    attempts: list[int] = []

    class _RetryingClient(_FakeClient):
        @override
        async def create_flow_run_from_deployment(
            self, *, deployment_id: Any, parameters: dict[str, Any]
        ) -> Any:
            # Stands in for Prefect's ReadTimeout retries with backoff.
            while True:
                attempts.append(1)
                await asyncio.sleep(0.02)

    gateway = PrefectGateway(client_factory=lambda: _ClientContext(_RetryingClient()), timeout=0.1)

    with pytest.raises(TimeoutError):
        await gateway.create_flow_run(deployment_id="deployment-1", parameters={})

    assert 1 < len(attempts) < 20


@pytest.mark.asyncio
async def test_an_idempotency_key_is_forwarded_only_when_given() -> None:
    """Prefect returns the run already created under the key instead of a second one."""
    calls: list[dict[str, Any]] = []

    class _KeyedClient(_FakeClient):
        @override
        async def create_flow_run_from_deployment(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            return type("FlowRun", (), {"id": "flow-run-1"})()

    gateway = PrefectGateway(client_factory=lambda: _ClientContext(_KeyedClient()))

    await gateway.create_flow_run(deployment_id="d", parameters={}, idempotency_key="key-1")
    await gateway.create_flow_run(deployment_id="d", parameters={})

    assert calls[0]["idempotency_key"] == "key-1"
    assert "idempotency_key" not in calls[1]


class _ScheduleClient:
    """Prefect client stub holding one deployment's schedules."""

    def __init__(
        self,
        schedules: list[Any],
        *,
        read_failure: Exception | None = None,
        update_failures: dict[Any, Exception] | None = None,
        scheduled_runs: list[Any] | None = None,
        run_delete_failures: dict[Any, Exception] | None = None,
    ) -> None:
        self.schedules = schedules
        self.read_failure = read_failure
        self.update_failures = update_failures or {}
        self.updates: list[tuple[Any, Any, bool]] = []
        self.scheduled_runs = list(scheduled_runs or [])
        self.run_delete_failures = run_delete_failures or {}
        self.deleted_runs: list[Any] = []
        self.run_filters: list[dict[str, Any]] = []

    async def read_deployment(self, deployment_id: Any) -> Any:
        """Return a stub deployment carrying the schedules."""
        if self.read_failure is not None:
            raise self.read_failure
        return SimpleNamespace(id=deployment_id, schedules=self.schedules)

    async def update_deployment_schedule(
        self, deployment_id: Any, schedule_id: Any, *, active: bool
    ) -> None:
        """Record the schedule update, or raise the failure configured for the schedule."""
        if schedule_id in self.update_failures:
            raise self.update_failures[schedule_id]
        self.updates.append((deployment_id, schedule_id, active))

    async def read_flow_runs(self, **kwargs: Any) -> list[Any]:
        """Return the scheduled runs not deleted yet, recording the filters."""
        self.run_filters.append(kwargs)
        return list(self.scheduled_runs)

    async def delete_flow_run(self, flow_run_id: Any) -> None:
        """Delete a scheduled run, or raise the failure configured for it."""
        self.scheduled_runs = [run for run in self.scheduled_runs if run.id != flow_run_id]
        if flow_run_id in self.run_delete_failures:
            raise self.run_delete_failures[flow_run_id]
        self.deleted_runs.append(flow_run_id)


def _run(run_id: str, *, auto_scheduled: bool = False) -> SimpleNamespace:
    return SimpleNamespace(id=run_id, auto_scheduled=auto_scheduled)


def _schedule_gateway(client: _ScheduleClient) -> PrefectGateway:
    return PrefectGateway(client_factory=lambda: _ClientContext(cast("Any", client)))


@pytest.mark.asyncio
async def test_pause_deployment_schedules_pauses_only_active_cron_schedules() -> None:
    """Active cron schedules are deactivated; paused and non-cron schedules are left alone."""
    deployment_id = uuid.uuid4()
    client = _ScheduleClient(
        [
            SimpleNamespace(id="a", active=True, schedule=SimpleNamespace(cron="0 2 * * *")),
            SimpleNamespace(id="b", active=False, schedule=SimpleNamespace(cron="0 3 * * *")),
            SimpleNamespace(id="c", active=True, schedule=SimpleNamespace(interval=60)),
        ]
    )

    paused = await _schedule_gateway(client).pause_deployment_schedules(str(deployment_id))

    assert paused == 1
    assert client.updates == [(deployment_id, "a", False)]


class ObjectNotFound(Exception):
    """Stands in for Prefect's not-found error, which the gateway matches by name."""


def _cron(schedule_id: str, *, active: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        id=schedule_id, active=active, schedule=SimpleNamespace(cron="0 2 * * *")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing",
    [ObjectNotFound("gone"), type("HTTPStatusError", (Exception,), {"status_code": 404})()],
)
async def test_pause_deployment_schedules_treats_a_missing_deployment_as_nothing_to_pause(
    missing: Exception,
) -> None:
    """A deployment Prefect does not know has no schedules left to pause."""
    client = _ScheduleClient([], read_failure=missing)

    paused = await _schedule_gateway(client).pause_deployment_schedules(str(uuid.uuid4()))

    assert paused == 0
    assert client.updates == []


@pytest.mark.asyncio
async def test_pause_deployment_schedules_ignores_a_non_uuid_deployment_id() -> None:
    """An ID that is not a UUID cannot name a Prefect deployment."""
    client = _ScheduleClient([_cron("a")])

    assert await _schedule_gateway(client).pause_deployment_schedules("not-a-uuid") == 0
    assert client.updates == []


@pytest.mark.asyncio
async def test_pause_deployment_schedules_raises_when_the_deployment_cannot_be_read() -> None:
    """A transient Prefect failure is not mistaken for a deployment without schedules."""
    client = _ScheduleClient([], read_failure=RuntimeError("connection reset"))

    with pytest.raises(SchedulePauseError):
        await _schedule_gateway(client).pause_deployment_schedules(str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_pause_deployment_schedules_raises_when_a_schedule_cannot_be_paused() -> None:
    """A schedule that stays active fails the pause; one deleted meanwhile is skipped."""
    deployment_id = uuid.uuid4()
    client = _ScheduleClient(
        [_cron("gone"), _cron("a"), _cron("b")],
        update_failures={"gone": ObjectNotFound("gone"), "b": RuntimeError("timeout")},
    )

    with pytest.raises(SchedulePauseError):
        await _schedule_gateway(client).pause_deployment_schedules(str(deployment_id))

    assert client.updates == [(deployment_id, "a", False)]


@pytest.mark.asyncio
async def test_pause_deployment_schedules_deletes_scheduled_runs_and_counts_one_time_runs() -> None:
    """Scheduled runs are deleted; only one-time runs are counted beside the paused crons."""
    deployment_id = uuid.uuid4()
    client = _ScheduleClient(
        [_cron("a")],
        scheduled_runs=[_run("one-time"), _run("from-cron", auto_scheduled=True)],
    )

    stopped = await _schedule_gateway(client).pause_deployment_schedules(str(deployment_id))

    assert stopped == 2
    assert client.updates == [(deployment_id, "a", False)]
    assert client.deleted_runs == ["one-time", "from-cron"]
    assert len(client.run_filters) == 1


@pytest.mark.asyncio
async def test_pause_deployment_schedules_skips_a_scheduled_run_deleted_meanwhile() -> None:
    """A run another request already deleted is not counted and does not fail the pause."""
    client = _ScheduleClient(
        [],
        scheduled_runs=[_run("gone"), _run("kept")],
        run_delete_failures={"gone": ObjectNotFound("gone")},
    )

    stopped = await _schedule_gateway(client).pause_deployment_schedules(str(uuid.uuid4()))

    assert stopped == 1
    assert client.deleted_runs == ["kept"]


@pytest.mark.asyncio
async def test_pause_deployment_schedules_raises_when_a_scheduled_run_cannot_be_deleted() -> None:
    """A one-time run that could still start fails the pause."""
    client = _ScheduleClient(
        [],
        scheduled_runs=[_run("a")],
        run_delete_failures={"a": RuntimeError("timeout")},
    )

    with pytest.raises(SchedulePauseError):
        await _schedule_gateway(client).pause_deployment_schedules(str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_pause_deployment_schedules_pages_through_scheduled_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full page is followed by another read until a short page comes back."""
    monkeypatch.setattr(prefect_gateway, "SCHEDULED_RUN_PAGE_SIZE", 2)

    class _PagedClient(_ScheduleClient):
        @override
        async def read_flow_runs(self, **kwargs: Any) -> list[Any]:
            self.run_filters.append(kwargs)
            return list(self.scheduled_runs[: kwargs["limit"]])

    paged = _PagedClient([], scheduled_runs=[_run(f"r{i}") for i in range(3)])

    stopped = await _schedule_gateway(paged).pause_deployment_schedules(str(uuid.uuid4()))

    assert stopped == 3
    assert paged.deleted_runs == ["r0", "r1", "r2"]
    assert len(paged.run_filters) == 2
