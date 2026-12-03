"""Tests for the Prefect gateway wrapper."""

from typing import Any

import pytest
from typing_extensions import override

from qdash.api.services.flow_service import prefect_gateway
from qdash.api.services.flow_service.prefect_gateway import (
    DEFAULT_PREFECT_DISPATCH_TIMEOUT_SECONDS,
    PrefectGateway,
    SystemDeploymentUnavailable,
)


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
