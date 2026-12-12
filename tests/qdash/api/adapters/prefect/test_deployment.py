"""Tests for registering saved flows as Prefect deployments with the Prefect client."""

import logging
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from qdash.api.adapters.prefect import deployment as deployment_module
from qdash.api.adapters.prefect.deployment import WORK_POOL_NAME, PrefectDeploymentClient
from qdash.api.services.orchestration import DeploymentRegistrationError

FLOW_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
NEW_DEPLOYMENT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
OLD_DEPLOYMENT_ID = "33333333-3333-3333-3333-333333333333"
FLOW_SOURCE = """\
from qdash.workflow.service import calibration_flow


@calibration_flow
def my_flow(chip_id: str, qids: list[str] | None = None, repeat: int = 2) -> None:
    pass
"""


class _ObjectNotFoundError(Exception):
    """Stand-in for Prefect's ObjectNotFound (conftest stubs Prefect)."""


class _ObjectAlreadyExistsError(Exception):
    """Stand-in for Prefect's ObjectAlreadyExists."""


class _ClientCtx:
    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


@pytest.fixture(autouse=True)
def plain_prefect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the stubbed Prefect schema and error classes with plain stand-ins."""
    monkeypatch.setattr(deployment_module, "ObjectNotFound", _ObjectNotFoundError)
    monkeypatch.setattr(deployment_module, "ObjectAlreadyExists", _ObjectAlreadyExistsError)
    monkeypatch.setattr(deployment_module, "WorkPoolCreate", lambda **fields: fields)
    monkeypatch.setattr(deployment_module, "DeploymentScheduleCreate", lambda **fields: fields)


def _fake_client(*, old_deployment: object | None = None) -> Any:
    """A Prefect client stand-in that records the order of the calls made on it."""
    calls: list[str] = []
    results: dict[str, object] = {
        "create_flow_from_name": FLOW_ID,
        "create_deployment": NEW_DEPLOYMENT_ID,
        "read_deployment": old_deployment,
    }
    names = (
        "read_work_pool",
        "create_work_pool",
        "create_flow_from_name",
        "create_deployment",
        "read_deployment",
        "delete_deployment",
    )

    def recorder(name: str) -> AsyncMock:
        def record(*_args: object, **_kwargs: object) -> None:
            calls.append(name)

        mock = AsyncMock(return_value=results.get(name))
        mock.side_effect = _then_return(record, mock)
        return mock

    return SimpleNamespace(calls=calls, **{name: recorder(name) for name in names})


def _then_return(record: Any, mock: AsyncMock) -> Any:
    """Record the call, then answer like the mock (a test may swap in its own side effect)."""

    def side_effect(*args: object, **kwargs: object) -> object:
        record(*args, **kwargs)
        return mock.return_value

    return side_effect


def _status_error(status: int, text: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://prefect.test/api/deployments/")
    response = httpx.Response(status, text=text, request=request)
    return httpx.HTTPStatusError("failed", request=request, response=response)


def _deployments(client: object) -> PrefectDeploymentClient:
    return PrefectDeploymentClient(lambda: _ClientCtx(client))


async def _register(
    client: object,
    code: str = FLOW_SOURCE,
    *,
    flow_name: str = "my_flow",
    old_deployment_id: str | None = None,
    work_pool_name: str | None = None,
) -> str:
    return await _deployments(client).register(
        project_id="project-1",
        flow_name=flow_name,
        code=code,
        flow_function_name="my_flow",
        deployment_name="project-1-my_flow",
        old_deployment_id=old_deployment_id,
        work_pool_name=work_pool_name,
    )


@pytest.mark.asyncio
async def test_register_creates_the_flow_and_deployment() -> None:
    """A new flow is registered with its pull step, entrypoint, work pool and schema."""
    client = _fake_client()

    deployment_id = await _register(client)

    assert deployment_id == str(NEW_DEPLOYMENT_ID)
    assert client.calls == ["read_work_pool", "create_flow_from_name", "create_deployment"]
    client.create_flow_from_name.assert_awaited_once_with("my-flow")
    assert client.create_deployment.await_args.kwargs == {
        "flow_id": FLOW_ID,
        "name": "project-1-my_flow",
        "work_pool_name": WORK_POOL_NAME,
        "entrypoint": "my_flow.py:my_flow",
        "path": None,
        "pull_steps": [
            {
                "qdash.workflow.user_flow_storage.pull_user_flow": {
                    "project_id": "project-1",
                    "name": "my_flow",
                }
            }
        ],
        "schedules": None,
        "parameters": {},
        "parameter_openapi_schema": {
            "title": "Parameters",
            "type": "object",
            "properties": {
                "chip_id": {"position": 0, "title": "chip_id", "type": "string"},
                "qids": {
                    "position": 1,
                    "title": "qids",
                    "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
                    "default": None,
                },
                "repeat": {"position": 2, "title": "repeat", "type": "integer", "default": 2},
            },
            "required": ["chip_id"],
            "definitions": {},
        },
        "enforce_parameter_schema": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("flow_name", ["../my_flow", "sub/my_flow", "my flow", ""])
async def test_register_rejects_a_flow_name_that_is_not_a_file_name(flow_name: str) -> None:
    """The worker writes the source to ``<name>.py``, so a path-like name never registers."""
    client = _fake_client()

    with pytest.raises(DeploymentRegistrationError, match="Invalid flow name"):
        await _register(client, flow_name=flow_name, old_deployment_id=OLD_DEPLOYMENT_ID)

    assert client.calls == []


@pytest.mark.asyncio
async def test_register_creates_a_missing_work_pool() -> None:
    """A missing work pool is created as a process pool before the deployment."""
    client = _fake_client()
    client.read_work_pool.side_effect = _ObjectNotFoundError()

    await _register(client)

    client.create_work_pool.assert_awaited_once_with(
        {
            "name": WORK_POOL_NAME,
            "type": "process",
            "description": "Work pool for user-defined flows",
        }
    )
    client.create_deployment.assert_awaited_once()


@pytest.mark.asyncio
async def test_register_targets_and_creates_a_named_work_pool() -> None:
    """A backend's own pool is read, created when missing, and receives the deployment."""
    client = _fake_client()
    client.read_work_pool.side_effect = _ObjectNotFoundError()

    await _register(client, work_pool_name="lab-pool")

    client.read_work_pool.assert_awaited_once_with("lab-pool")
    client.create_work_pool.assert_awaited_once_with(
        {
            "name": "lab-pool",
            "type": "process",
            "description": "Work pool for user-defined flows",
        }
    )
    assert client.create_deployment.await_args.kwargs["work_pool_name"] == "lab-pool"


@pytest.mark.asyncio
async def test_register_leaves_an_existing_named_work_pool_alone() -> None:
    client = _fake_client()

    await _register(client, work_pool_name="lab-pool")

    client.read_work_pool.assert_awaited_once_with("lab-pool")
    client.create_work_pool.assert_not_awaited()
    assert client.create_deployment.await_args.kwargs["work_pool_name"] == "lab-pool"


@pytest.mark.asyncio
async def test_register_tolerates_a_work_pool_created_concurrently() -> None:
    """A work pool another process created meanwhile does not stop registration."""
    client = _fake_client()
    client.read_work_pool.side_effect = _ObjectNotFoundError()
    client.create_work_pool.side_effect = _ObjectAlreadyExistsError()

    assert await _register(client) == str(NEW_DEPLOYMENT_ID)


@pytest.mark.asyncio
async def test_register_carries_over_schedules_and_parameters_of_the_old_deployment() -> None:
    """A re-deploy keeps the old deployment's schedules and parameters, then deletes it."""
    cron = SimpleNamespace(cron="0 2 * * *", timezone="Asia/Tokyo")
    old = SimpleNamespace(
        parameters={"chip_id": "64Qv3"},
        schedules=[
            SimpleNamespace(
                schedule=cron,
                active=False,
                max_scheduled_runs=5,
                parameters={"qids": ["0"]},
                slug="nightly",
            )
        ],
    )
    client = _fake_client(old_deployment=old)

    await _register(client, old_deployment_id=OLD_DEPLOYMENT_ID)

    assert client.calls[:2] == ["read_deployment", "delete_deployment"]
    client.read_deployment.assert_awaited_once_with(uuid.UUID(OLD_DEPLOYMENT_ID))
    client.delete_deployment.assert_awaited_once_with(uuid.UUID(OLD_DEPLOYMENT_ID))
    kwargs = client.create_deployment.await_args.kwargs
    assert kwargs["schedules"] == [
        {
            "schedule": cron,
            "active": False,
            "max_scheduled_runs": 5,
            "parameters": {"qids": ["0"]},
            "slug": "nightly",
        }
    ]
    assert kwargs["parameters"] == {"chip_id": "64Qv3"}


@pytest.mark.asyncio
async def test_register_goes_on_when_the_old_deployment_cannot_be_read_or_deleted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reading and deleting the old deployment are best effort."""
    client = _fake_client()
    client.read_deployment.side_effect = RuntimeError("boom")
    client.delete_deployment.side_effect = _ObjectNotFoundError()

    with caplog.at_level(logging.WARNING, logger="uvicorn.app"):
        await _register(client, old_deployment_id=OLD_DEPLOYMENT_ID)

    kwargs = client.create_deployment.await_args.kwargs
    assert kwargs["schedules"] is None
    assert kwargs["parameters"] == {}
    messages = [record.getMessage() for record in caplog.records]
    assert any("schedule preservation" in message for message in messages)
    assert any("Failed to delete old deployment" in message for message in messages)


@pytest.mark.asyncio
async def test_register_rejects_an_old_deployment_id_that_is_not_a_uuid() -> None:
    """A malformed old deployment ID fails before anything is sent to Prefect."""
    client = _fake_client()

    with pytest.raises(DeploymentRegistrationError, match="Invalid old deployment ID"):
        await _register(client, old_deployment_id="deployment-1")

    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("def other_flow():\n    pass\n", "'my_flow' not found"),
        ("def my_flow(:\n", "syntax error"),
    ],
    ids=["missing-function", "syntax-error"],
)
async def test_register_keeps_the_old_deployment_when_the_source_is_unusable(
    source: str, message: str
) -> None:
    """A source that cannot be inspected fails before the old deployment is touched."""
    client = _fake_client()

    with pytest.raises(DeploymentRegistrationError, match=message):
        await _register(client, source, old_deployment_id=OLD_DEPLOYMENT_ID)

    assert client.calls == []


@pytest.mark.asyncio
async def test_register_reports_the_prefect_status() -> None:
    """A rejected deployment carries Prefect's status code and response body."""
    request = httpx.Request("POST", "http://prefect.test/api/deployments/")
    response = httpx.Response(422, text="bad schema", request=request)
    client = _fake_client()
    client.create_deployment.side_effect = httpx.HTTPStatusError(
        "rejected", request=request, response=response
    )

    with pytest.raises(DeploymentRegistrationError) as exc_info:
        await _register(client)

    assert str(exc_info.value) == "422: bad schema"
    assert exc_info.value.outcome_unknown is False


@pytest.mark.asyncio
async def test_register_reports_a_transport_failure() -> None:
    """A connection failure is reported with the underlying message."""
    client = _fake_client()
    client.read_work_pool.side_effect = httpx.ConnectError("connection refused")

    with pytest.raises(DeploymentRegistrationError) as exc_info:
        await _register(client)

    assert str(exc_info.value) == "connection refused"
    # The work pool lookup failed, so the creating request was never sent.
    assert exc_info.value.outcome_unknown is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "outcome_unknown"),
    [
        (httpx.ReadTimeout("read timed out"), True),
        (httpx.RemoteProtocolError("server disconnected"), True),
        (_status_error(503, "unavailable"), True),
        (_status_error(409, "conflict"), False),
    ],
    ids=["timeout", "dropped-connection", "server-error", "rejected"],
)
async def test_a_failed_creating_request_reports_whether_its_outcome_is_known(
    failure: Exception, outcome_unknown: bool
) -> None:
    """Only a definite rejection of the creating request says no deployment was created."""
    client = _fake_client()
    client.create_deployment.side_effect = failure

    with pytest.raises(DeploymentRegistrationError) as exc_info:
        await _register(client)

    assert exc_info.value.outcome_unknown is outcome_unknown


@pytest.mark.asyncio
async def test_a_failure_before_the_creating_request_creates_nothing() -> None:
    """A flow that Prefect refused to create leaves no deployment behind."""
    client = _fake_client()
    client.create_flow_from_name.side_effect = _status_error(503, "unavailable")

    with pytest.raises(DeploymentRegistrationError) as exc_info:
        await _register(client)

    assert exc_info.value.outcome_unknown is False
    assert "create_deployment" not in client.calls
