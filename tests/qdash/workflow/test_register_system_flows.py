"""Tests for registering the built-in Prefect deployments on worker startup."""

import ast
import importlib
import logging
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from qdash.api.services.flow.dispatch import CALIBRATION_RUN_DEPLOYMENT, SINGLE_TASK_DEPLOYMENT
from qdash.repository.run_ledger import SYSTEM_FLOW_KINDS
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
        "system-single-task": "service/_internal/flows/single_task_flow.py:single_task_executor",
        "system-calibration-run": "service/_internal/flows/calibration_run_flow.py:calibration_run",
        "system-candidate-apply": "service/_internal/flows/agent_candidate_apply_flow.py:agent_candidate_apply",
    }


@pytest.mark.parametrize("system_flow", get_system_flows(), ids=lambda flow: flow.deployment_name)
def test_built_in_system_flows_import(system_flow: SystemFlow) -> None:
    """Every worker-registered module imports and exposes its flow function."""
    module = importlib.import_module(system_flow.module)

    assert callable(getattr(module, system_flow.flow_function_name))


def _declared_flow_name(system_flow: SystemFlow) -> str:
    """The ``name`` of the flow's ``@flow`` decorator, read from source (Prefect is stubbed)."""
    source = importlib.import_module(system_flow.module).__file__
    assert source is not None
    for node in ast.parse(Path(source).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef) and node.name == system_flow.flow_function_name:
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call):
                    for keyword in decorator.keywords:
                        if keyword.arg == "name":
                            return str(ast.literal_eval(keyword.value))
    raise AssertionError(f"{system_flow.module} declares no named flow")


def test_the_api_dispatches_runs_to_the_deployments_the_worker_registers() -> None:
    """The API's deployment names and the run ledger's flow names match the worker's."""
    names = {item.deployment_name: _declared_flow_name(item) for item in get_system_flows()}

    assert {
        f"{flow}/{deployment}"
        for deployment, flow in names.items()
        if deployment != "system-candidate-apply"
    } == {SINGLE_TASK_DEPLOYMENT, CALIBRATION_RUN_DEPLOYMENT}
    assert set(SYSTEM_FLOW_KINDS) <= set(names.values())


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
        "entrypoint": "service/_internal/flows/single_task_flow.py:single_task_executor",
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


def test_backend_only_leaves_out_the_agent_flows() -> None:
    names = [flow.deployment_name for flow in get_system_flows(backend_only=True)]

    assert names == ["system-single-task", "system-calibration-run"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("plain_prefect")
async def test_register_system_flow_on_a_backend_pool_names_its_own_copy(tmp_path: Any) -> None:
    """A backend pool's copy is read and created under ``<name>--<pool>`` on that pool."""
    client = _fake_client()

    await register_module.register_system_flow(
        client, get_system_flows()[0], work_pool_name="lab-pool", path=tmp_path
    )

    client.read_deployment_by_name.assert_awaited_once_with(
        "single-task-executor/system-single-task--lab-pool"
    )
    kwargs = client.create_deployment.await_args.kwargs
    assert kwargs["name"] == "system-single-task--lab-pool"
    assert kwargs["work_pool_name"] == "lab-pool"
    assert kwargs["path"] == str(tmp_path)


@pytest.mark.asyncio
@pytest.mark.usefixtures("plain_prefect")
async def test_register_system_flows_backend_only_on_a_backend_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _fake_client()
    setup_work_pool = AsyncMock()
    monkeypatch.setattr(register_module, "setup_work_pool", setup_work_pool)
    monkeypatch.setattr(register_module, "get_client", lambda: _ClientCtx(client))

    await register_module.register_system_flows("lab-pool", backend_only=True)

    setup_work_pool.assert_awaited_once_with("lab-pool")
    calls = client.create_deployment.await_args_list
    assert [(call.kwargs["name"], call.kwargs["work_pool_name"]) for call in calls] == [
        ("system-single-task--lab-pool", "lab-pool"),
        ("system-calibration-run--lab-pool", "lab-pool"),
    ]


@pytest.mark.parametrize(
    ("argv", "env_pool", "expected"),
    [
        ([], None, ("user-flows-pool", False)),
        (["--backend-only"], "lab-pool", ("lab-pool", True)),
        (["--pool", "other", "--backend-only"], "lab-pool", ("other", True)),
    ],
)
def test_main_registers_on_the_requested_pool(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    argv: list[str],
    env_pool: str | None,
    expected: tuple[str, bool],
) -> None:
    if env_pool is None:
        monkeypatch.delenv("QDASH_WORK_POOL", raising=False)
    else:
        monkeypatch.setenv("QDASH_WORK_POOL", env_pool)
    register = AsyncMock()
    monkeypatch.setattr(register_module, "register_system_flows", register)
    monkeypatch.setattr(register_module, "deployment_path", lambda: tmp_path)

    register_module.main(argv)

    pool, backend_only = expected
    register.assert_awaited_once_with(pool, backend_only=backend_only, path=tmp_path)


def test_deployment_path_is_the_container_workflow_dir_when_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(register_module, "WORKFLOW_DIR", tmp_path)

    assert register_module.deployment_path() == tmp_path


def test_deployment_path_falls_back_to_the_installed_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A worker in a lab's own virtual environment has no /app/qdash/workflow."""
    monkeypatch.setattr(register_module, "WORKFLOW_DIR", tmp_path / "missing")

    path = register_module.deployment_path()

    assert (path / "service" / "_internal" / "flows" / "single_task_flow.py").is_file()


@pytest.mark.parametrize(("argv", "env_pool"), [([], "lab-pool"), (["--pool", "lab-pool"], None)])
def test_main_refuses_every_system_flow_on_a_backend_pool(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], env_pool: str | None
) -> None:
    """The API reaches the agent candidate apply flow on the default pool only."""
    if env_pool is None:
        monkeypatch.delenv("QDASH_WORK_POOL", raising=False)
    else:
        monkeypatch.setenv("QDASH_WORK_POOL", env_pool)
    register = AsyncMock()
    monkeypatch.setattr(register_module, "register_system_flows", register)

    with pytest.raises(SystemExit, match="with --backend-only"):
        register_module.main(argv)

    register.assert_not_called()


@pytest.mark.asyncio
async def test_register_system_flows_refuses_agent_flows_on_a_backend_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_work_pool = AsyncMock()
    monkeypatch.setattr(register_module, "setup_work_pool", setup_work_pool)

    with pytest.raises(ValueError, match="Only the default pool user-flows-pool"):
        await register_module.register_system_flows("lab-pool")

    setup_work_pool.assert_not_awaited()
