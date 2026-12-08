import logging
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from qdash.common.errors import (
    ConflictError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.workflow import deployment_service
from qdash.workflow.deployment_service import (
    WORK_POOL_NAME,
    _capture_deployment_state,
    _ensure_work_pool,
    _load_flow_function,
)
from qdash.workflow.register_system_flows import get_system_flows
from tests.qdash.api._operation_errors import assert_operation_failure

SRC_ROOT = Path(__file__).resolve().parents[3] / "src"

DATACLASS_FLOW_SOURCE = """\
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class _Attempt:
    qubit: str
    notes: list[str] = field(default_factory=list)


def my_flow(qubit: str = "Q00") -> _Attempt:
    return _Attempt(qubit=qubit)
"""


class ObjectNotFound(Exception):
    """Test stand-in for Prefect's not-found exception."""


class ObjectAlreadyExists(Exception):
    """Test stand-in for Prefect's already-exists exception."""


class FakeWorkPoolCreate:
    """Test stand-in for Prefect's WorkPoolCreate model."""

    def __init__(self, name: str, type: str, description: str) -> None:  # noqa: A002
        self.name = name
        self.type = type
        self.description = description


def _raise(exc: Exception) -> None:
    raise exc


@pytest.mark.asyncio
async def test_ensure_work_pool_skips_existing_pool() -> None:
    client = SimpleNamespace(
        read_work_pool=AsyncMock(return_value=SimpleNamespace(id="pool-id")),
        create_work_pool=AsyncMock(),
    )

    await _ensure_work_pool(client)

    client.read_work_pool.assert_awaited_once_with(WORK_POOL_NAME)
    client.create_work_pool.assert_not_called()


@pytest.mark.asyncio
async def test_ensure_work_pool_creates_missing_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deployment_service, "WorkPoolCreate", FakeWorkPoolCreate)
    client = SimpleNamespace(
        read_work_pool=AsyncMock(side_effect=lambda *_args, **_kwargs: _raise(ObjectNotFound())),
        create_work_pool=AsyncMock(return_value=SimpleNamespace(id="pool-id")),
    )

    await _ensure_work_pool(client)

    client.read_work_pool.assert_awaited_once_with(WORK_POOL_NAME)
    client.create_work_pool.assert_awaited_once()
    request = client.create_work_pool.await_args.args[0]
    assert request.name == WORK_POOL_NAME
    assert request.type == "process"


@pytest.mark.asyncio
async def test_ensure_work_pool_ignores_race_when_pool_already_created() -> None:
    client = SimpleNamespace(
        read_work_pool=AsyncMock(side_effect=lambda *_args, **_kwargs: _raise(ObjectNotFound())),
        create_work_pool=AsyncMock(
            side_effect=lambda *_args, **_kwargs: _raise(ObjectAlreadyExists())
        ),
    )

    await _ensure_work_pool(client)

    client.create_work_pool.assert_awaited_once()


class _FakeClientCtx:
    """Async-context-manager stand-in for ``get_client()`` yielding a fake client."""

    def __init__(self, deployment: object) -> None:
        self._client = SimpleNamespace(read_deployment=AsyncMock(return_value=deployment))

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


def _patch_get_client(monkeypatch: pytest.MonkeyPatch, deployment: object) -> None:
    monkeypatch.setattr(deployment_service, "get_client", lambda: _FakeClientCtx(deployment))


@pytest.mark.asyncio
async def test_capture_deployment_state_preserves_cron_and_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Old deployment's cron schedule and parameters are captured for re-use (#793)."""

    # conftest mocks out prefect, so DeploymentScheduleCreate is not a real class here.
    # Stand in a recording factory to assert the schedule + active flag are carried over.
    # Assert on the recorded calls rather than the typed return value: the declared
    # return type's `schedule` is a prefect schedule union with no `.cron` attribute,
    # which the type checker would reject (the SimpleNamespace records type as `Any`).
    recorded: list[SimpleNamespace] = []

    def fake_schedule_create(schedule: object, active: bool) -> SimpleNamespace:
        created = SimpleNamespace(schedule=schedule, active=active)
        recorded.append(created)
        return created

    monkeypatch.setattr(deployment_service, "DeploymentScheduleCreate", fake_schedule_create)

    cron = SimpleNamespace(cron="0 2 * * *", timezone="Asia/Tokyo")
    deployment = SimpleNamespace(
        parameters={"chip_id": "X", "username": "u"},
        schedules=[SimpleNamespace(schedule=cron, active=True)],
    )
    _patch_get_client(monkeypatch, deployment)

    schedules, parameters = await _capture_deployment_state(
        uuid.UUID("00000000-0000-0000-0000-000000000000")
    )

    assert parameters == {"chip_id": "X", "username": "u"}
    assert len(schedules) == 1
    assert len(recorded) == 1
    assert recorded[0].active is True
    # The original schedule object is passed through to DeploymentScheduleCreate unchanged.
    assert recorded[0].schedule is cron
    assert recorded[0].schedule.cron == "0 2 * * *"


@pytest.mark.asyncio
async def test_capture_deployment_state_handles_no_schedules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deployment with no schedules and empty parameters yields ([], None)."""
    deployment = SimpleNamespace(parameters={}, schedules=[])
    _patch_get_client(monkeypatch, deployment)

    schedules, parameters = await _capture_deployment_state(
        uuid.UUID("00000000-0000-0000-0000-000000000000")
    )

    assert schedules == []
    assert parameters is None


class _FullFakeClient:
    """Fake Prefect client recording the calls ``register_deployment`` makes."""

    def __init__(self, deployment: object, new_deployment_id: uuid.UUID) -> None:
        self._new_deployment_id = new_deployment_id
        self.deleted: list[object] = []
        self.create_deployment_kwargs: dict[str, Any] | None = None
        self.read_work_pool = AsyncMock(return_value=SimpleNamespace(id="pool-id"))
        self.create_flow = AsyncMock(return_value="flow-id")
        self.read_deployment = AsyncMock(return_value=deployment)

    async def delete_deployment(self, deployment_id: object) -> None:
        self.deleted.append(deployment_id)

    async def create_deployment(self, **kwargs: object) -> uuid.UUID:
        self.create_deployment_kwargs = kwargs
        return self._new_deployment_id


class _SharedClientCtx:
    """Async-context-manager yielding the same client on every ``get_client()`` call."""

    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


def _make_flow_file(tmp_path: Path) -> Path:
    flow_file = tmp_path / "myflow.py"
    flow_file.write_text("def my_flow():\n    return None\n")
    return flow_file


def _patch_register_deps(
    monkeypatch: pytest.MonkeyPatch, client: object, workflow_dir: Path
) -> None:
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))
    monkeypatch.setattr(
        deployment_service,
        "get_path_resolver",
        lambda: SimpleNamespace(workflow_dir=workflow_dir),
    )
    monkeypatch.setattr(
        deployment_service,
        "DeploymentScheduleCreate",
        lambda schedule, active: SimpleNamespace(schedule=schedule, active=active),
    )


@pytest.mark.asyncio
async def test_register_deployment_preserves_schedules_from_old_deployment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Re-saving a flow carries the old deployment's schedule + parameters over (#793)."""
    cron = SimpleNamespace(cron="0 2 * * *", timezone="Asia/Tokyo")
    old_deployment = SimpleNamespace(
        parameters={"chip_id": "X", "username": "u"},
        schedules=[SimpleNamespace(schedule=cron, active=True)],
    )
    new_deployment_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    client = _FullFakeClient(old_deployment, new_deployment_id)

    flow_file = _make_flow_file(tmp_path)
    _patch_register_deps(monkeypatch, client, tmp_path)

    old_deployment_id = "00000000-0000-0000-0000-000000000000"
    request = deployment_service.RegisterDeploymentRequest(
        file_path=str(flow_file),
        flow_function_name="my_flow",
        old_deployment_id=old_deployment_id,
    )

    response = await deployment_service.register_deployment(request)

    assert response.deployment_id == str(new_deployment_id)
    assert response.deployment_name == "my_flow"
    # Old deployment was deleted using the parsed UUID (not the raw string).
    assert client.deleted == [uuid.UUID(old_deployment_id)]
    # Preserved schedule + parameters were forwarded to the new deployment.
    assert client.create_deployment_kwargs is not None
    kwargs = client.create_deployment_kwargs
    assert kwargs["parameters"] == {"chip_id": "X", "username": "u"}
    assert len(kwargs["schedules"]) == 1
    assert kwargs["schedules"][0].schedule is cron


@pytest.mark.asyncio
async def test_register_deployment_without_old_deployment_passes_no_schedules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fresh deployment (no old id) is created with no preserved schedule/parameters."""
    new_deployment_id = uuid.UUID("22222222-2222-2222-2222-222222222222")
    client = _FullFakeClient(deployment=None, new_deployment_id=new_deployment_id)

    flow_file = _make_flow_file(tmp_path)
    _patch_register_deps(monkeypatch, client, tmp_path)

    request = deployment_service.RegisterDeploymentRequest(
        file_path=str(flow_file),
        flow_function_name="my_flow",
    )

    response = await deployment_service.register_deployment(request)

    assert response.deployment_id == str(new_deployment_id)
    assert client.deleted == []
    client.read_deployment.assert_not_awaited()
    assert client.create_deployment_kwargs is not None
    assert client.create_deployment_kwargs["schedules"] is None
    assert client.create_deployment_kwargs["parameters"] is None


@pytest.mark.asyncio
async def test_register_deployment_continues_when_reading_old_deployment_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """If capturing the old deployment fails, registration still proceeds without it."""
    new_deployment_id = uuid.UUID("33333333-3333-3333-3333-333333333333")
    client = _FullFakeClient(deployment=None, new_deployment_id=new_deployment_id)
    client.read_deployment = AsyncMock(side_effect=lambda *_a, **_k: _raise(RuntimeError("boom")))

    flow_file = _make_flow_file(tmp_path)
    _patch_register_deps(monkeypatch, client, tmp_path)

    old_deployment_id = "00000000-0000-0000-0000-000000000000"
    request = deployment_service.RegisterDeploymentRequest(
        file_path=str(flow_file),
        flow_function_name="my_flow",
        old_deployment_id=old_deployment_id,
    )

    response = await deployment_service.register_deployment(request)

    # Read failure is swallowed: old deployment is still deleted and the new one is created.
    assert response.deployment_id == str(new_deployment_id)
    assert client.deleted == [uuid.UUID(old_deployment_id)]
    assert client.create_deployment_kwargs is not None
    assert client.create_deployment_kwargs["schedules"] is None
    assert client.create_deployment_kwargs["parameters"] is None


@pytest.mark.asyncio
async def test_register_deployment_reports_missing_flow_file_as_404(tmp_path: Path) -> None:
    """A missing flow file keeps its 404 instead of being rewrapped as a 500."""
    request = deployment_service.RegisterDeploymentRequest(
        file_path=str(tmp_path / "missing.py"),
        flow_function_name="my_flow",
    )

    with pytest.raises(NotFoundError) as exc_info:
        await deployment_service.register_deployment(request)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_create_scheduled_run_rejects_malformed_time_with_400() -> None:
    request = deployment_service.CreateScheduledRunRequest(
        deployment_id="00000000-0000-0000-0000-000000000000",
        scheduled_time="not-a-time",
    )

    with pytest.raises(ValidationError) as exc_info:
        await deployment_service.create_scheduled_run(request)

    assert exc_info.value.status_code == 400


def _fake_schedule(
    schedule_id: uuid.UUID, cron: str, timezone: str, active: bool = True
) -> SimpleNamespace:
    return SimpleNamespace(
        id=schedule_id,
        schedule=SimpleNamespace(cron=cron, timezone=timezone),
        active=active,
        created=None,
    )


class _ScheduleFakeClient:
    """Fake Prefect client for exercising ``set_schedule``."""

    def __init__(
        self,
        deployment: object,
        existing_schedules: list[SimpleNamespace],
        created_schedules: list[SimpleNamespace],
    ) -> None:
        self.read_deployment = AsyncMock(return_value=deployment)
        self.read_deployment_schedules = AsyncMock(return_value=existing_schedules)
        self.delete_deployment_schedule = AsyncMock()
        self.create_deployment_schedules = AsyncMock(return_value=created_schedules)


@pytest.mark.asyncio
async def test_set_schedule_appends_without_deleting_existing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new cron schedule is appended; existing schedules are left in place (#795)."""
    deployment_id = uuid.UUID("44444444-4444-4444-4444-444444444444")
    deployment = SimpleNamespace(name="myflow")
    existing = _fake_schedule(
        uuid.UUID("55555555-5555-5555-5555-555555555555"), "0 1 * * *", "Asia/Tokyo"
    )
    new_schedule_id = uuid.UUID("66666666-6666-6666-6666-666666666666")
    created = [_fake_schedule(new_schedule_id, "0 2 * * *", "Asia/Tokyo")]
    client = _ScheduleFakeClient(deployment, [existing], created)
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    request = deployment_service.SetScheduleRequest(
        deployment_id=str(deployment_id),
        cron="0 2 * * *",
        timezone="Asia/Tokyo",
        active=True,
    )

    response = await deployment_service.set_schedule(request)

    client.delete_deployment_schedule.assert_not_called()
    client.create_deployment_schedules.assert_awaited_once()
    await_args = client.create_deployment_schedules.await_args
    assert await_args is not None
    assert await_args.args[0] == deployment_id
    assert response.schedule_id == str(new_schedule_id)
    assert response.cron == "0 2 * * *"


@pytest.mark.asyncio
async def test_set_schedule_duplicate_cron_and_timezone_raises_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Adding a schedule with the same cron + timezone as an existing one is rejected (#795)."""
    deployment_id = uuid.UUID("77777777-7777-7777-7777-777777777777")
    deployment = SimpleNamespace(name="myflow")
    existing = _fake_schedule(
        uuid.UUID("88888888-8888-8888-8888-888888888888"), "0 2 * * *", "Asia/Tokyo"
    )
    client = _ScheduleFakeClient(deployment, [existing], created_schedules=[])
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    request = deployment_service.SetScheduleRequest(
        deployment_id=str(deployment_id),
        cron="0 2 * * *",
        timezone="Asia/Tokyo",
        active=True,
    )

    with pytest.raises(ConflictError) as exc_info:
        await deployment_service.set_schedule(request)

    assert exc_info.value.status_code == 409
    client.create_deployment_schedules.assert_not_called()


@pytest.mark.asyncio
async def test_set_schedule_response_includes_created_schedule_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The response surfaces the Prefect-assigned id of the newly created schedule (#795)."""
    deployment_id = uuid.UUID("99999999-9999-9999-9999-999999999999")
    deployment = SimpleNamespace(name="myflow")
    new_schedule_id = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    created = [_fake_schedule(new_schedule_id, "0 3 * * *", "UTC")]
    client = _ScheduleFakeClient(deployment, [], created)
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    request = deployment_service.SetScheduleRequest(
        deployment_id=str(deployment_id),
        cron="0 3 * * *",
        timezone="UTC",
        active=False,
    )

    response = await deployment_service.set_schedule(request)

    assert response.schedule_id == str(new_schedule_id)
    assert response.active is False


@pytest.mark.asyncio
async def test_set_schedule_handles_empty_created_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If Prefect returns no created schedules, schedule_id falls back to None."""
    deployment_id = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    deployment = SimpleNamespace(name="myflow")
    client = _ScheduleFakeClient(deployment, [], [])
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    request = deployment_service.SetScheduleRequest(
        deployment_id=str(deployment_id),
        cron="0 4 * * *",
        timezone="UTC",
        active=True,
    )

    response = await deployment_service.set_schedule(request)

    assert response.schedule_id is None


@pytest.mark.asyncio
async def test_register_deployment_records_the_parameter_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The deployment records the flow's parameter schema, without enforcing it."""
    client = _FullFakeClient(deployment=None, new_deployment_id=uuid.uuid4())
    flow_file = _make_flow_file(tmp_path)
    _patch_register_deps(monkeypatch, client, tmp_path)
    schema: dict[str, object] = {
        "type": "object",
        "properties": {"approved_plan": {"x-contract": 1}},
    }
    built: list[tuple[object, str]] = []

    def fake_schema(flow_obj: object, name: str) -> dict[str, object]:
        built.append((flow_obj, name))
        return schema

    monkeypatch.setattr(deployment_service, "_parameter_openapi_schema", fake_schema)

    await deployment_service.register_deployment(
        deployment_service.RegisterDeploymentRequest(
            file_path=str(flow_file), flow_function_name="my_flow"
        )
    )

    assert [name for _flow, name in built] == ["my_flow"]
    assert client.create_deployment_kwargs is not None
    assert client.create_deployment_kwargs["parameter_openapi_schema"] == schema
    assert client.create_deployment_kwargs["enforce_parameter_schema"] is False


@pytest.mark.asyncio
async def test_register_deployment_without_a_schema_records_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A schema Prefect cannot build is recorded as none; registration still succeeds."""
    client = _FullFakeClient(deployment=None, new_deployment_id=uuid.uuid4())
    flow_file = _make_flow_file(tmp_path)
    _patch_register_deps(monkeypatch, client, tmp_path)

    # Under the test suite's mocked Prefect, building the schema itself fails.
    await deployment_service.register_deployment(
        deployment_service.RegisterDeploymentRequest(
            file_path=str(flow_file), flow_function_name="my_flow"
        )
    )

    assert client.create_deployment_kwargs is not None
    assert client.create_deployment_kwargs["parameter_openapi_schema"] is None


def _flow_modules() -> set[str]:
    return {name for name in sys.modules if name.startswith("qdash_deployment_flow_")}


def test_load_flow_function_supports_dataclasses_under_postponed_annotations(
    tmp_path: Path,
) -> None:
    flow_file = tmp_path / "dataclass_flow.py"
    flow_file.write_text(DATACLASS_FLOW_SOURCE)
    before = _flow_modules()

    with _load_flow_function(flow_file, "my_flow") as flow_fn:
        assert len(_flow_modules() - before) == 1
        assert flow_fn("Q01").qubit == "Q01"

    assert _flow_modules() == before


def test_load_flow_function_unregisters_module_when_import_fails(tmp_path: Path) -> None:
    flow_file = tmp_path / "broken_flow.py"
    flow_file.write_text("raise RuntimeError('import failed')\n")
    before = _flow_modules()

    with (
        pytest.raises(RuntimeError, match="import failed"),
        _load_flow_function(flow_file, "my_flow"),
    ):
        pass

    assert _flow_modules() == before


def test_load_flow_function_gives_each_load_its_own_module(tmp_path: Path) -> None:
    flow_file = _make_flow_file(tmp_path)

    with (
        _load_flow_function(flow_file, "my_flow") as first,
        _load_flow_function(flow_file, "my_flow") as second,
    ):
        assert first.__module__ != second.__module__
        assert {first.__module__, second.__module__} <= set(sys.modules)


@pytest.mark.parametrize(
    "system_flow", get_system_flows(), ids=lambda flow: flow["deployment_name"]
)
def test_built_in_system_flows_load(system_flow: dict[str, str]) -> None:
    """Every worker-registered flow file imports and exposes its flow function."""
    container_path = Path(system_flow["file_path"])
    flow_file = SRC_ROOT / container_path.relative_to("/app")

    with _load_flow_function(flow_file, system_flow["flow_function_name"]) as flow_obj:
        assert flow_obj is not None


@pytest.mark.asyncio
async def test_register_deployment_accepts_dataclass_flow_with_postponed_annotations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _FullFakeClient(deployment=None, new_deployment_id=uuid.uuid4())
    flow_file = tmp_path / "dataclass_flow.py"
    flow_file.write_text(DATACLASS_FLOW_SOURCE)
    _patch_register_deps(monkeypatch, client, tmp_path)
    before = _flow_modules()

    response = await deployment_service.register_deployment(
        deployment_service.RegisterDeploymentRequest(
            file_path=str(flow_file), flow_function_name="my_flow"
        )
    )

    assert response.deployment_name == "my_flow"
    client.create_flow.assert_awaited_once()
    assert _flow_modules() == before


@pytest.mark.asyncio
async def test_register_deployment_reports_missing_flow_function_as_400(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _FullFakeClient(deployment=None, new_deployment_id=uuid.uuid4())
    flow_file = _make_flow_file(tmp_path)
    _patch_register_deps(monkeypatch, client, tmp_path)

    with pytest.raises(ValidationError) as exc_info:
        await deployment_service.register_deployment(
            deployment_service.RegisterDeploymentRequest(
                file_path=str(flow_file), flow_function_name="missing_flow"
            )
        )

    assert exc_info.value.status_code == 400
    client.create_flow.assert_not_awaited()


@pytest.mark.asyncio
async def test_register_deployment_reports_attribute_error_in_flow_import_as_500(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An AttributeError raised while importing the flow is a server error, not a 400."""
    client = _FullFakeClient(deployment=None, new_deployment_id=uuid.uuid4())
    flow_file = tmp_path / "myflow.py"
    flow_file.write_text("None.missing\n\ndef my_flow():\n    return None\n")
    _patch_register_deps(monkeypatch, client, tmp_path)

    with pytest.raises(OperationFailedError) as exc_info:
        await deployment_service.register_deployment(
            deployment_service.RegisterDeploymentRequest(
                file_path=str(flow_file), flow_function_name="my_flow"
            )
        )

    assert exc_info.value.status_code == 500
    assert exc_info.value.code == "deployment_register_failed"
    assert "missing" not in exc_info.value.detail
    assert isinstance(exc_info.value.__cause__, AttributeError)
    client.create_flow.assert_not_awaited()


# --- HTTP boundary ---

DEPLOYMENT_LOGGER = "qdash.workflow.deployment_service"


def _http_client() -> TestClient:
    return TestClient(deployment_service.app, raise_server_exceptions=False)


def test_http_missing_flow_file_is_404(tmp_path: Path) -> None:
    missing = tmp_path / "missing.py"

    response = _http_client().post(
        "/register-deployment",
        json={"file_path": str(missing), "flow_function_name": "my_flow"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": f"Flow file not found: {missing}"}


def test_http_malformed_scheduled_time_is_400() -> None:
    response = _http_client().post(
        "/create-scheduled-run",
        json={
            "deployment_id": "00000000-0000-0000-0000-000000000000",
            "scheduled_time": "not-a-time",
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"].startswith("Invalid scheduled_time format")


def test_http_duplicate_schedule_is_409(monkeypatch: pytest.MonkeyPatch) -> None:
    existing = _fake_schedule(uuid.uuid4(), "0 2 * * *", "Asia/Tokyo")
    client = _ScheduleFakeClient(SimpleNamespace(name="myflow"), [existing], [])
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    response = _http_client().post(
        "/set-schedule",
        json={"deployment_id": str(uuid.uuid4()), "cron": "0 2 * * *"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": (
            "A schedule with cron '0 2 * * *' and timezone 'Asia/Tokyo' already exists on "
            "deployment myflow"
        )
    }


def test_http_flow_run_failure_returns_code_message_and_logged_error_id(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = SimpleNamespace(
        create_flow_run_from_deployment=AsyncMock(
            side_effect=RuntimeError("prefect unreachable at /srv/secret")
        )
    )
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    with caplog.at_level(logging.ERROR, logger=DEPLOYMENT_LOGGER):
        response = _http_client().post(
            "/create-scheduled-run",
            json={
                "deployment_id": str(uuid.uuid4()),
                "scheduled_time": "2030-01-01T00:00:00+00:00",
            },
        )

    assert_operation_failure(
        response,
        caplog,
        code="scheduled_run_create_failed",
        message="Failed to create flow run",
        cause=RuntimeError,
        hidden=("/srv/secret", "unreachable"),
        logger=DEPLOYMENT_LOGGER,
    )


def test_http_schedule_update_failure_hides_the_exception_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = _ScheduleFakeClient(SimpleNamespace(name="myflow"), [], [])
    client.create_deployment_schedules = AsyncMock(side_effect=OSError("disk /srv/secret full"))
    monkeypatch.setattr(deployment_service, "get_client", lambda: _SharedClientCtx(client))

    with caplog.at_level(logging.ERROR, logger=DEPLOYMENT_LOGGER):
        response = _http_client().post(
            "/set-schedule",
            json={"deployment_id": str(uuid.uuid4()), "cron": "0 3 * * *"},
        )

    assert_operation_failure(
        response,
        caplog,
        code="deployment_schedule_update_failed",
        message="Failed to update deployment schedule",
        cause=OSError,
        hidden=("/srv/secret", "disk"),
        logger=DEPLOYMENT_LOGGER,
    )
