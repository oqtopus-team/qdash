"""Tests for registering the built-in Prefect deployments on worker startup."""

import importlib
import logging
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from qdash.workflow import register_system_flows as register_module
from qdash.workflow.register_system_flows import SystemFlow, get_system_flows

SCHEMA = {"title": "Parameters", "type": "object", "properties": {}, "definitions": {}}


class _ObjectNotFoundError(Exception):
    """Stand-in for Prefect's ObjectNotFound (conftest stubs Prefect)."""


class _ClientCtx:
    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


def _fake_client(existing: object | None = None) -> Any:
    read = (
        AsyncMock(return_value=existing)
        if existing is not None
        else AsyncMock(side_effect=_ObjectNotFoundError())
    )
    return SimpleNamespace(
        read_deployment_by_name=read,
        create_flow=AsyncMock(return_value=uuid.uuid4()),
        create_deployment=AsyncMock(return_value=uuid.uuid4()),
    )


@pytest.fixture
def plain_prefect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the stubbed Prefect helpers with plain stand-ins."""
    monkeypatch.setattr(register_module, "ObjectNotFound", _ObjectNotFoundError)
    monkeypatch.setattr(
        register_module,
        "DeploymentScheduleCreate",
        lambda **fields: fields,
    )
    monkeypatch.setattr(
        register_module,
        "load_flow",
        lambda system_flow: SimpleNamespace(
            name=system_flow.flow_function_name.replace("_", "-"),
            parameters=SimpleNamespace(model_dump_for_openapi=lambda: SCHEMA),
        ),
    )


def test_system_flow_registration_includes_legacy_and_agent_deployments() -> None:
    """Worker startup registers every built-in deployment at its workflow entrypoint."""
    by_name = {item.deployment_name: item.entrypoint for item in get_system_flows()}

    assert by_name == {
        "system-single-task": "service/single_task_flow.py:single_task_executor",
        "system-calibration-pipeline": "service/pipeline_flow.py:calibration_pipeline",
        "system-candidate-apply": "service/agent_candidate_apply_flow.py:agent_candidate_apply",
    }


@pytest.mark.parametrize("system_flow", get_system_flows(), ids=lambda flow: flow.deployment_name)
def test_built_in_system_flows_import(system_flow: SystemFlow) -> None:
    """Every worker-registered module imports and exposes its flow function."""
    module = importlib.import_module(system_flow.module)

    assert callable(getattr(module, system_flow.flow_function_name))


@pytest.mark.asyncio
@pytest.mark.usefixtures("plain_prefect")
async def test_register_system_flow_creates_the_deployment() -> None:
    """A first registration targets the work pool with the flow's Prefect schema."""
    client = _fake_client()
    system_flow = get_system_flows()[0]

    deployment_id = await register_module.register_system_flow(client, system_flow)

    assert deployment_id == str(client.create_deployment.return_value)
    client.read_deployment_by_name.assert_awaited_once_with(
        "single-task-executor/system-single-task"
    )
    kwargs = client.create_deployment.await_args.kwargs
    assert kwargs == {
        "flow_id": client.create_flow.return_value,
        "name": "system-single-task",
        "work_pool_name": "user-flows-pool",
        "entrypoint": "service/single_task_flow.py:single_task_executor",
        "path": "/app/qdash/workflow",
        "schedules": None,
        "parameters": {},
        "parameter_openapi_schema": SCHEMA,
        "enforce_parameter_schema": False,
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("plain_prefect")
async def test_register_system_flow_keeps_existing_schedules_and_parameters() -> None:
    """Re-registering carries over the deployment's schedules and parameters."""
    schedule = SimpleNamespace(cron="0 2 * * *", timezone="Asia/Tokyo")
    existing = SimpleNamespace(
        schedules=[
            SimpleNamespace(
                schedule=schedule,
                active=False,
                max_scheduled_runs=5,
                parameters={"qids": ["0"]},
                slug="nightly",
            )
        ],
        parameters={"chip_id": "64Qv3"},
    )
    client = _fake_client(existing)

    await register_module.register_system_flow(client, get_system_flows()[0])

    kwargs = client.create_deployment.await_args.kwargs
    assert kwargs["schedules"] == [
        {
            "schedule": schedule,
            "active": False,
            "max_scheduled_runs": 5,
            "parameters": {"qids": ["0"]},
            "slug": "nightly",
        }
    ]
    assert kwargs["parameters"] == {"chip_id": "64Qv3"}


@pytest.mark.asyncio
@pytest.mark.usefixtures("plain_prefect")
async def test_register_system_flows_ensures_the_pool_and_registers_each_flow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup ensures the work pool, then registers every system flow."""
    client = _fake_client()
    setup_work_pool = AsyncMock()
    monkeypatch.setattr(register_module, "setup_work_pool", setup_work_pool)
    monkeypatch.setattr(register_module, "get_client", lambda: _ClientCtx(client))

    await register_module.register_system_flows()

    setup_work_pool.assert_awaited_once()
    names = [call.kwargs["name"] for call in client.create_deployment.await_args_list]
    assert names == [flow.deployment_name for flow in get_system_flows()]


@pytest.mark.asyncio
@pytest.mark.usefixtures("plain_prefect")
async def test_register_system_flows_logs_and_raises_a_rejection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A Prefect failure is logged with the deployment name and stops worker startup."""
    client = _fake_client()
    client.create_deployment.side_effect = RuntimeError("422 Unprocessable Entity")
    monkeypatch.setattr(register_module, "setup_work_pool", AsyncMock())
    monkeypatch.setattr(register_module, "get_client", lambda: _ClientCtx(client))

    with (
        caplog.at_level(logging.ERROR, logger=register_module.logger.name),
        pytest.raises(RuntimeError, match="422"),
    ):
        await register_module.register_system_flows()

    first_name = get_system_flows()[0].deployment_name
    assert any(first_name in record.getMessage() for record in caplog.records)
