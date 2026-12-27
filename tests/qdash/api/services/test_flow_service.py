"""Tests for the flow application service."""

import asyncio
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from typing_extensions import override

from qdash.api.lib.errors import AppError, OperationFailedError
from qdash.api.schemas.execution import ExecutionAvailabilityRequest
from qdash.api.schemas.flow import ExecuteFlowRequest, SaveFlowRequest
from qdash.api.services.flow import library as flow_library_module
from qdash.api.services.flow.execution import DispatchResult, FlowDispatchError
from qdash.api.services.flow.save_lock import FlowSaveLock
from qdash.api.services.flow.service import FlowService
from qdash.api.services.orchestration import (
    DeploymentRegistrationError,
    SchedulePauseError,
    SystemDeployment,
    SystemDeploymentUnavailable,
)
from qdash.repository.flow import UNSET, DuplicateFlowError

if TYPE_CHECKING:
    from qdash.api.adapters.prefect.deployment import PrefectDeploymentClient
    from qdash.api.services.flow.execution import ExecutionCoordinator
    from qdash.repository import MongoFlowRepository

FLOW_CODE = "from prefect import flow\n\n\n@flow\ndef my_flow():\n    pass\n"
DISPLAY_PATH = "project-1/my_flow.py"
TIMESTAMP = datetime(2024, 1, 1, tzinfo=UTC)


class _FakeFlowRepository:
    """Flow repository stub that records writes."""

    def __init__(self, *, flow: SimpleNamespace | None = None) -> None:
        self.flow = flow
        self.listed: list[SimpleNamespace] = []
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.deleted: list[tuple[str, str]] = []
        self.create_failure: Exception | None = None
        self.delete_failure: Exception | None = None
        self.update_failure: Exception | None = None
        # Fail only this update call (1-based); ``update_failure`` fails every call.
        self.update_failure_on_call: int | None = None
        self.list_failure: Exception | None = None
        self.list_include_archived: list[bool] = []
        self.archived_calls: list[bool] = []

    def find_by_project_and_name(self, project_id: str, name: str) -> SimpleNamespace | None:
        """Return the configured flow."""
        return self.flow

    def list_by_project(
        self, project_id: str, *, include_archived: bool = False
    ) -> list[SimpleNamespace]:
        """Return the configured flow list, raising when a failure is configured."""
        self.list_include_archived.append(include_archived)
        if self.list_failure is not None:
            raise self.list_failure
        return self.listed

    def set_archived(self, flow: SimpleNamespace, *, is_archived: bool) -> SimpleNamespace:
        """Record the archive change and apply it to the flow."""
        self.archived_calls.append(is_archived)
        flow.is_archived = is_archived
        flow.archived_at = TIMESTAMP if is_archived else None
        return flow

    def create_flow(self, **kwargs: Any) -> SimpleNamespace:
        """Record the created flow and return it, raising when a failure is configured."""
        if self.create_failure is not None:
            raise self.create_failure
        self.created.append(kwargs)
        return SimpleNamespace(**kwargs)

    def update_flow(self, flow: Any = None, **kwargs: Any) -> None:
        """Record and apply the given fields, raising when a failure is configured."""
        failure = self.update_failure
        if self.update_failure_on_call == len(self.updated) + 1:
            failure = RuntimeError("mongo is down")
        if failure is not None:
            raise failure
        self.updated.append({"flow": flow, **kwargs})
        for key, value in kwargs.items():
            if key == "backend":
                if value is not UNSET:
                    setattr(flow, key, value)
            elif value is not None:
                setattr(flow, key, value)

    def delete_by_project_and_name(self, project_id: str, name: str) -> None:
        """Record the deletion, raising when a failure is configured."""
        if self.delete_failure is not None:
            raise self.delete_failure
        self.deleted.append((project_id, name))


FENCED_APPLY_SCHEMA: dict[str, Any] = {"properties": {"commit_id": {}, "dispatch_token": {}}}


class _StubCoordinator:
    """Execution coordinator stub with configurable results."""

    def __init__(
        self,
        *,
        execution_id: str | None = "exec-1",
        flow_run_id: str = "flow-run-1",
        dispatch_failure: Exception | None = None,
        background_failure: Exception | None = None,
        unavailable: bool = False,
        available: tuple[bool, str | None] = (True, None),
        parameter_schema: dict[str, Any] | None = None,
    ) -> None:
        self.parameter_schema = parameter_schema
        self.execution_id = execution_id
        self.flow_run_id = flow_run_id
        self.dispatch_failure = dispatch_failure
        self.background_failure = background_failure
        self.unavailable = unavailable
        self.available = available
        self.run_calls: list[dict[str, Any]] = []
        self.background_calls: list[dict[str, Any]] = []
        self.availability_calls: list[dict[str, Any]] = []
        self.deleted_deployments: list[str] = []
        self.paused_deployments: list[str] = []
        self.paused_count = 0
        self.pause_failure: Exception | None = None

    async def dispatch_run(self, **kwargs: Any) -> DispatchResult:
        """Record the dispatch and return a result built from the request."""
        self.run_calls.append(kwargs)
        if self.dispatch_failure is not None:
            raise self.dispatch_failure
        chip_id = cast("str", kwargs["chip_id"])
        return DispatchResult(
            flow_run_id=self.flow_run_id,
            flow_run_url=f"http://localhost:4200/runs/flow-run/{self.flow_run_id}",
            execution_id=self.execution_id,
            qdash_ui_url=_ui_url(chip_id, self.execution_id),
        )

    async def dispatch_background(self, **kwargs: Any) -> str:
        """Record the background dispatch and return the configured run ID."""
        self.background_calls.append(kwargs)
        if self.background_failure is not None:
            raise self.background_failure
        return self.flow_run_id

    async def read_deployment_id(self, deployment_name: str) -> Any:
        """Return a stub deployment ID or report it as unavailable."""
        if self.unavailable:
            raise SystemDeploymentUnavailable(deployment_name)
        return "deployment-1"

    async def read_deployment(self, deployment_name: str) -> SystemDeployment:
        """Return a stub deployment with the configured schema, or report it unavailable."""
        if self.unavailable:
            raise SystemDeploymentUnavailable(deployment_name)
        return SystemDeployment(
            id=cast("Any", "deployment-1"), parameter_schema=self.parameter_schema
        )

    async def delete_deployment(self, deployment_id: str) -> None:
        """Record the deleted deployment."""
        self.deleted_deployments.append(deployment_id)

    async def pause_deployment_schedules(self, deployment_id: str) -> int:
        """Record the deployment whose schedules are paused and return the configured count."""
        self.paused_deployments.append(deployment_id)
        if self.pause_failure is not None:
            raise self.pause_failure
        return self.paused_count

    def availability(self, **kwargs: Any) -> tuple[bool, str | None]:
        """Record the availability question and return the configured answer."""
        self.availability_calls.append(kwargs)
        return self.available


class _StubDeploymentClient:
    """Deployment client stub that records registrations."""

    def __init__(
        self,
        *,
        deployment_id: str = "deployment-9",
        failure: Exception | None = None,
    ) -> None:
        self.deployment_id = deployment_id
        self.failure = failure
        self.calls: list[dict[str, Any]] = []

    async def register(self, **kwargs: Any) -> str:
        """Record the registration and return the configured deployment ID."""
        self.calls.append(kwargs)
        if self.failure is not None:
            raise self.failure
        return self.deployment_id


def _ui_url(chip_id: str | None, execution_id: str | None) -> str:
    """Mirror the QDash UI URL the coordinator builds."""
    base = "http://localhost:3000/execution"
    if chip_id is None or chip_id == "":
        return base
    if execution_id is None or execution_id == "":
        return f"{base}/{chip_id}"
    return f"{base}/{chip_id}/{execution_id}"


def _make_flow(**overrides: Any) -> SimpleNamespace:
    """Build a flow record with the fields the service reads."""
    values: dict[str, Any] = {
        "name": "my_flow",
        "username": "operator",
        "description": "",
        "chip_id": "chip-1",
        "flow_function_name": "my_flow",
        "default_parameters": {},
        "default_run_parameters": {},
        "file_path": DISPLAY_PATH,
        "code": FLOW_CODE,
        "deployment_id": "deployment-1",
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
        "tags": [],
        "folder": "",
        "is_archived": False,
        "archived_at": None,
        "backend": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _service(
    tmp_path: Path,
    *,
    repo: _FakeFlowRepository | None = None,
    coordinator: _StubCoordinator | None = None,
    deployment: _StubDeploymentClient | None = None,
    coupling_ids: list[str] | None = None,
) -> FlowService:
    """Build a service with fakes and a temporary save lock directory."""
    chip_repo = SimpleNamespace(get_coupling_ids=lambda _project, _chip: coupling_ids or [])
    return FlowService(
        chip_repository=cast("Any", chip_repo),
        flow_repository=cast("MongoFlowRepository", repo or _FakeFlowRepository()),
        coordinator=cast("ExecutionCoordinator", coordinator or _StubCoordinator()),
        save_lock=FlowSaveLock(tmp_path / "locks"),
        deployment_client=cast(
            "PrefectDeploymentClient",
            deployment or _StubDeploymentClient(),
        ),
    )


@pytest.mark.asyncio
async def test_save_flow_registers_on_the_default_backends_work_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A saved flow that names no backend runs on the default backend's pool."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    pools = {None: "lab-pool"}
    monkeypatch.setattr(flow_library_module, "get_backend_work_pool", pools.__getitem__)
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, deployment=deployment)

    await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
        "operator",
        "project-1",
    )

    assert deployment.calls[0]["work_pool_name"] == "lab-pool"


def _pool_of(backend: str | None = None) -> str:
    """Serve ``lab`` and ``sim`` from pools of their own; the default backend is ``lab``."""
    return {"lab": "lab-pool", "sim": "sim-pool"}[backend or "lab"]


@pytest.mark.asyncio
async def test_save_flow_creates_a_flow_on_its_target_backends_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new flow that names a backend stores it and registers on that backend's pool."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    monkeypatch.setattr(flow_library_module, "get_backend_work_pool", _pool_of)
    repo = _FakeFlowRepository()
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", backend=" sim "),
        "operator",
        "project-1",
    )

    assert repo.created[0]["backend"] == "sim"
    assert deployment.calls[0]["work_pool_name"] == "sim-pool"


@pytest.mark.asyncio
async def test_save_flow_without_a_backend_creates_a_default_backend_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new flow that names no backend stores None and uses the default backend's pool."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    monkeypatch.setattr(flow_library_module, "get_backend_work_pool", _pool_of)
    repo = _FakeFlowRepository()
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", backend=""),
        "operator",
        "project-1",
    )

    assert repo.created[0]["backend"] is None
    assert deployment.calls[0]["work_pool_name"] == "lab-pool"


@pytest.mark.asyncio
async def test_save_flow_keeps_the_stored_backend_when_the_request_omits_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An update without ``backend`` (an older client) keeps the flow on its backend."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    monkeypatch.setattr(flow_library_module, "get_backend_work_pool", _pool_of)
    flow = _make_flow(backend="sim")
    repo = _FakeFlowRepository(flow=flow)
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
        "operator",
        "project-1",
    )

    assert deployment.calls[0]["work_pool_name"] == "sim-pool"
    assert repo.updated[-1]["backend"] is UNSET
    assert flow.backend == "sim"


@pytest.mark.asyncio
async def test_save_flow_changes_the_backend_of_an_existing_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An update that names another backend moves the flow and its deployment there."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    monkeypatch.setattr(flow_library_module, "get_backend_work_pool", _pool_of)
    flow = _make_flow(backend=None)
    repo = _FakeFlowRepository(flow=flow)
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", backend="sim"),
        "operator",
        "project-1",
    )

    assert deployment.calls[0]["work_pool_name"] == "sim-pool"
    assert repo.updated[-1]["backend"] == "sim"
    assert flow.backend == "sim"


@pytest.mark.asyncio
async def test_save_flow_with_an_empty_backend_resets_the_flow_to_the_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``backend=""`` clears the stored backend and registers on the default backend's pool."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    monkeypatch.setattr(flow_library_module, "get_backend_work_pool", _pool_of)
    flow = _make_flow(backend="sim")
    repo = _FakeFlowRepository(flow=flow)
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", backend="  "),
        "operator",
        "project-1",
    )

    assert deployment.calls[0]["work_pool_name"] == "lab-pool"
    assert repo.updated[-1]["backend"] is None
    assert flow.backend is None


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["Sim", "sim-1", "1sim", "sim lab"])
async def test_save_flow_rejects_an_invalid_backend_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
) -> None:
    """An invalid backend name fails with 400 before anything is stored or registered."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", backend=backend),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 400
    assert repo.created == []
    assert deployment.calls == []


def test_list_and_get_flow_report_the_target_backend(tmp_path: Path) -> None:
    """Listings and flow details name the flow's backend; None means the default backend."""
    repo = _FakeFlowRepository(flow=_make_flow(backend="sim"))
    repo.listed = [_make_flow(backend="sim"), _make_flow(name="other", backend=None)]
    service = _service(tmp_path, repo=repo)

    listed = service.list_flows("operator", "project-1")
    detail = service.get_flow("my_flow", "operator", "project-1")

    assert [flow.backend for flow in listed.flows] == ["sim", None]
    assert detail.backend == "sim"


@pytest.mark.asyncio
async def test_save_flow_stores_the_source_and_registers_the_deployment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saving registers the deployment, then records the source with the metadata."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    response = await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
        "operator",
        "project-1",
    )

    assert deployment.calls[0]["project_id"] == "project-1"
    assert deployment.calls[0]["flow_name"] == "my_flow"
    assert deployment.calls[0]["code"] == FLOW_CODE
    assert deployment.calls[0]["flow_function_name"] == "my_flow"
    assert deployment.calls[0]["deployment_name"] == "project-1-my_flow"
    assert deployment.calls[0]["old_deployment_id"] is None
    # The source is stored first; the deployment ID is recorded once it is registered.
    assert repo.created[0]["deployment_id"] is None
    assert repo.updated[-1]["deployment_id"] == "deployment-9"
    assert repo.created[0]["folder"] == ""
    assert repo.created[0]["flow_function_name"] == "my_flow"
    assert repo.created[0]["code"] == FLOW_CODE
    assert repo.created[0]["file_path"] == DISPLAY_PATH
    assert response.file_path == DISPLAY_PATH
    assert response.message == "Flow 'my_flow' created successfully"
    assert not (tmp_path / "user_flows").exists()


@pytest.mark.asyncio
async def test_save_flow_keeps_the_stored_folder_when_the_request_omits_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An omitted folder leaves the existing folder and replaces the deployment."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow(folder="daily"))
    service = _service(tmp_path, repo=repo)

    response = await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", description="updated"),
        "operator",
        "project-1",
    )

    assert repo.created == []
    assert repo.updated[0]["code"] == FLOW_CODE
    assert repo.updated[-1]["folder"] is None
    assert repo.updated[-1]["description"] == "updated"
    assert repo.updated[-1]["deployment_id"] == "deployment-9"
    assert response.message == "Flow 'my_flow' updated successfully"


@pytest.mark.asyncio
async def test_save_flow_stores_nothing_when_registration_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed registration removes the flow this save created."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    service = _service(
        tmp_path,
        repo=repo,
        deployment=_StubDeploymentClient(
            failure=DeploymentRegistrationError("500: worker is down")
        ),
    )

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_deployment_register_failed"
    assert exc_info.value.detail == "Failed to register the deployment of flow 'my_flow'"
    assert "is down" in str(exc_info.value.__cause__)
    assert len(repo.created) == 1
    assert repo.deleted == [("project-1", "my_flow")]


@pytest.mark.asyncio
async def test_save_flow_reports_a_metadata_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flow that cannot be stored is reported as a server error and never deployed."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    repo.create_failure = RuntimeError("mongo is down")
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_metadata_save_failed"
    assert exc_info.value.detail == "Failed to save the metadata of flow 'my_flow'"
    assert "is down" in str(exc_info.value.__cause__)
    assert deployment.calls == []


@pytest.mark.asyncio
async def test_save_flow_rejects_an_invalid_name_before_touching_storage(
    tmp_path: Path,
) -> None:
    """A rejected name never reaches the deployment or the repository."""
    repo = _FakeFlowRepository()
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my flow", code=FLOW_CODE, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 400
    assert repo.created == []
    assert deployment.calls == []


def test_get_flow_returns_the_stored_source(tmp_path: Path) -> None:
    """Reading a flow returns its metadata and the stored code."""
    service = _service(
        tmp_path,
        repo=_FakeFlowRepository(flow=_make_flow(description="daily run")),
    )

    response = service.get_flow("my_flow", "operator", "project-1")

    assert response.code == FLOW_CODE
    assert response.description == "daily run"
    assert response.file_path == DISPLAY_PATH


def test_get_flow_rejects_an_unknown_flow(tmp_path: Path) -> None:
    """A flow without metadata is reported as not found."""
    with pytest.raises(AppError) as exc_info:
        _service(tmp_path).get_flow("missing", "operator", "project-1")

    assert exc_info.value.status_code == 404


def test_get_flow_rejects_a_flow_without_stored_source(tmp_path: Path) -> None:
    """Metadata whose source was never imported is reported as not found."""
    service = _service(tmp_path, repo=_FakeFlowRepository(flow=_make_flow(code="")))

    with pytest.raises(AppError) as exc_info:
        service.get_flow("my_flow", "operator", "project-1")

    assert exc_info.value.status_code == 404
    assert "has no stored source" in str(exc_info.value.detail)


def test_move_flow_records_the_normalized_folder(tmp_path: Path) -> None:
    """Moving a flow rewrites its folder and nothing else."""
    repo = _FakeFlowRepository(flow=_make_flow())
    service = _service(tmp_path, repo=repo)

    response = service.move_flow("my_flow", "project-1", "/daily/t1/")

    assert repo.updated == [{"flow": repo.flow, "folder": "daily/t1"}]
    assert response.folder == "daily/t1"
    assert response.message == "Flow 'my_flow' moved to 'daily/t1'"


def test_move_flow_rejects_an_unknown_flow(tmp_path: Path) -> None:
    """Moving a flow that does not exist is reported as not found."""
    with pytest.raises(AppError) as exc_info:
        _service(tmp_path).move_flow("missing", "project-1", "daily")

    assert exc_info.value.status_code == 404


def test_list_flows_reports_whether_each_source_is_stored(tmp_path: Path) -> None:
    """A summary flags flows without a stored source."""
    repo = _FakeFlowRepository()
    repo.listed = [_make_flow(), _make_flow(name="gone", code="")]
    service = _service(tmp_path, repo=repo)

    response = service.list_flows("operator", "project-1")

    assert [summary.file_exists for summary in response.flows] == [True, False]


def test_list_flows_reports_a_repository_failure(tmp_path: Path) -> None:
    """A failing flow list is reported as a server error."""
    repo = _FakeFlowRepository()
    repo.list_failure = RuntimeError("mongo is down")

    with pytest.raises(AppError) as exc_info:
        _service(tmp_path, repo=repo).list_flows("operator", "project-1")

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_list_failed"
    assert exc_info.value.detail == "Failed to list the flows"
    assert "is down" in str(exc_info.value.__cause__)


@pytest.mark.asyncio
async def test_delete_flow_drops_the_deployment_and_the_stored_flow(tmp_path: Path) -> None:
    """Deleting removes the deployment and the document holding source and metadata."""
    repo = _FakeFlowRepository(flow=_make_flow())
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.delete_flow("my_flow", "operator", "project-1")

    assert coordinator.deleted_deployments == ["deployment-1"]
    assert repo.deleted == [("project-1", "my_flow")]
    assert response.message == "Flow 'my_flow' deleted successfully"


@pytest.mark.asyncio
async def test_delete_flow_reports_a_metadata_failure(tmp_path: Path) -> None:
    """A failed metadata delete is reported as a server error."""
    repo = _FakeFlowRepository(flow=_make_flow())
    repo.delete_failure = RuntimeError("mongo is down")
    service = _service(tmp_path, repo=repo)

    with pytest.raises(AppError) as exc_info:
        await service.delete_flow("my_flow", "operator", "project-1")

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_metadata_delete_failed"
    assert exc_info.value.detail == "Failed to delete the metadata of flow 'my_flow'"
    assert "is down" in str(exc_info.value.__cause__)


@pytest.mark.asyncio
async def test_delete_flow_rejects_an_unknown_flow(tmp_path: Path) -> None:
    """Deleting a flow that does not exist is reported as not found."""
    with pytest.raises(AppError) as exc_info:
        await _service(tmp_path).delete_flow("missing", "operator", "project-1")

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_delete_flow_skips_an_absent_deployment(tmp_path: Path) -> None:
    """Metadata without a deployment is still deleted."""
    repo = _FakeFlowRepository(flow=_make_flow(deployment_id=""))
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.delete_flow("my_flow", "operator", "project-1")

    assert coordinator.deleted_deployments == []
    assert repo.deleted == [("project-1", "my_flow")]
    assert response.message == "Flow 'my_flow' deleted successfully"


@pytest.mark.asyncio
async def test_execute_flow_merges_defaults_and_request_parameters(tmp_path: Path) -> None:
    """Execution combines saved defaults, request parameters and identity."""
    repo = _FakeFlowRepository(
        flow=_make_flow(
            default_parameters={"qids": ["0"]},
            tags=["daily"],
        )
    )
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.execute_flow(
        name="my_flow",
        request=ExecuteFlowRequest(parameters={"qid": "1"}),
        username="operator",
        project_id="project-1",
    )

    call = coordinator.run_calls[0]
    assert call["parameters"] == {
        "qids": ["0"],
        "qid": "1",
        "tags": ["daily"],
        "username": "operator",
        "flow_name": "my_flow",
        "project_id": "project-1",
    }
    assert call["tags"] == ["daily"]
    assert call["workflow"] is True
    assert call["deployment_id"] == "deployment-1"
    assert response.execution_id == "exec-1"
    assert response.flow_run_id == "flow-run-1"
    assert response.qdash_ui_url.endswith("/execution/chip-1/exec-1")


@pytest.mark.asyncio
async def test_execute_flow_falls_back_to_the_flow_run_id(tmp_path: Path) -> None:
    """Without a pre-created execution row the flow run ID is returned."""
    repo = _FakeFlowRepository(flow=_make_flow(chip_id=""))
    service = _service(
        tmp_path,
        repo=repo,
        coordinator=_StubCoordinator(execution_id=None, flow_run_id="flow-run-4"),
    )

    response = await service.execute_flow(
        name="my_flow",
        request=ExecuteFlowRequest(parameters={}),
        username="operator",
        project_id="project-1",
    )

    assert response.execution_id == "flow-run-4"
    assert response.qdash_ui_url.endswith("/execution")


@pytest.mark.asyncio
async def test_execute_flow_requires_a_registered_deployment(tmp_path: Path) -> None:
    """A flow saved before deployment registration cannot run."""
    repo = _FakeFlowRepository(flow=_make_flow(deployment_id=""))
    service = _service(tmp_path, repo=repo)

    with pytest.raises(AppError) as exc_info:
        await service.execute_flow(
            name="my_flow",
            request=ExecuteFlowRequest(parameters={}),
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_execute_flow_rejects_an_unknown_flow(tmp_path: Path) -> None:
    """Executing an unknown flow is reported as not found."""
    with pytest.raises(AppError) as exc_info:
        await _service(tmp_path).execute_flow(
            name="missing",
            request=ExecuteFlowRequest(parameters={}),
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_execute_flow_reports_a_dispatch_failure(tmp_path: Path) -> None:
    """A Prefect dispatch failure is surfaced as a server error."""
    repo = _FakeFlowRepository(flow=_make_flow())
    service = _service(
        tmp_path,
        repo=repo,
        coordinator=_StubCoordinator(dispatch_failure=FlowDispatchError("prefect is down")),
    )

    with pytest.raises(AppError) as exc_info:
        await service.execute_flow(
            name="my_flow",
            request=ExecuteFlowRequest(parameters={}),
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_dispatch_failed"
    assert exc_info.value.detail == "Failed to execute flow 'my_flow'"
    assert "is down" in str(exc_info.value.__cause__)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("execution_name", "expected_flow_name"),
    [(None, "re-execute:CheckRabi"), ("agent:CheckRabi", "agent:CheckRabi")],
)
async def test_execute_single_task_uses_the_requested_execution_name(
    tmp_path: Path,
    execution_name: str | None,
    expected_flow_name: str,
) -> None:
    """The execution name becomes the flow name of the single-task run."""
    coordinator = _StubCoordinator()
    service = _service(tmp_path, coordinator=coordinator)

    await service.execute_single_task_from_snapshot(
        task_name="CheckRabi",
        qid="Q00",
        chip_id="chip-1",
        source_execution_id="execution-1",
        username="operator",
        project_id="project-1",
        execution_name=execution_name,
    )

    call = coordinator.run_calls[0]
    assert call["name"] == expected_flow_name
    assert call["parameters"]["flow_name"] == expected_flow_name
    assert call["parameters"]["update_calibration_parameters"] is True
    assert call.get("workflow", False) is False


@pytest.mark.asyncio
async def test_execute_single_task_supports_quick_run_without_snapshot(
    tmp_path: Path,
) -> None:
    """A quick run forwards the explicit overrides without a source execution."""
    coordinator = _StubCoordinator()
    service = _service(tmp_path, coordinator=coordinator)
    task_run_parameters = {"CheckRabi": {"shots": {"value": 100}}}

    await service.execute_single_task_from_snapshot(
        task_name="CheckRabi",
        qid="Q00",
        chip_id="chip-1",
        source_execution_id=None,
        username="operator",
        project_id="project-1",
        execution_name="quick-run:CheckRabi",
        backend_name="qubex_emulator",
        task_run_parameters=task_run_parameters,
        update_calibration_parameters=False,
        update_params=False,
    )

    parameters = coordinator.run_calls[0]["parameters"]
    assert parameters["source_execution_id"] is None
    assert parameters["backend_name"] == "qubex_emulator"
    assert parameters["task_run_parameters"] == task_run_parameters
    assert parameters["update_calibration_parameters"] is False
    assert parameters["update_params"] is False


@pytest.mark.asyncio
async def test_execute_single_task_reports_an_unavailable_system_deployment(
    tmp_path: Path,
) -> None:
    """A worker that has not registered the deployment yet answers 503."""
    service = _service(tmp_path, coordinator=_StubCoordinator(unavailable=True))

    with pytest.raises(AppError) as exc_info:
        await service.execute_single_task_from_snapshot(
            task_name="CheckRabi",
            qid="Q00",
            chip_id="chip-1",
            source_execution_id=None,
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 503
    assert "System deployment not available" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_execute_single_task_reports_a_dispatch_failure(tmp_path: Path) -> None:
    """A failed single-task dispatch is surfaced as a server error."""
    service = _service(
        tmp_path,
        coordinator=_StubCoordinator(dispatch_failure=FlowDispatchError("prefect is down")),
    )

    with pytest.raises(AppError) as exc_info:
        await service.execute_single_task_from_snapshot(
            task_name="CheckRabi",
            qid="Q00",
            chip_id="chip-1",
            source_execution_id="execution-1",
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_task_dispatch_failed"
    assert exc_info.value.detail == "Failed to execute single task 'CheckRabi'"
    assert "is down" in str(exc_info.value.__cause__)


@pytest.mark.asyncio
async def test_execute_calibration_pipeline_merges_only_the_given_tags(tmp_path: Path) -> None:
    """Pipeline runs merge their own tags and request tags, adding no marker of their own."""
    coordinator = _StubCoordinator()
    service = _service(tmp_path, coordinator=coordinator)
    spec = {"name": "pipe", "steps": [{"task": "CheckRabi"}], "tags": ["auto"]}

    response = await service.execute_calibration_pipeline(
        spec=spec,
        chip_id="chip-1",
        username="operator",
        project_id="project-1",
        tags=["manual"],
    )

    call = coordinator.run_calls[0]
    assert call["name"] == "pipe"
    assert call["parameters"]["flow_name"] == "pipe"
    assert call["tags"] == ["auto", "manual"]
    assert call["parameters"]["tags"] == ["auto", "manual"]
    assert call["parameters"]["spec"] == spec
    assert call["workflow"] is True
    assert response.message == "Calibration pipeline 'pipe' started"


def _unnamed_pipeline_spec(**extra: Any) -> dict[str, Any]:
    return {
        "spec_version": 3,
        "targets": {"qids": ["0"]},
        "steps": [
            {"type": "OneQubit", "step_id": "t1", "tasks": [{"name": "CheckT1"}]},
            {"type": "OneQubit", "step_id": "t2", "tasks": [{"name": "CheckT2Echo"}]},
        ],
        **extra,
    }


@pytest.mark.asyncio
async def test_execute_calibration_pipeline_leaves_an_unnamed_run_unnamed(
    tmp_path: Path,
) -> None:
    """An unnamed run reaches the worker without a name and adds no pipeline tag.

    The scheduled row carries the first step's name, the name the worker gives
    that step's execution when it adopts the row.
    """
    coordinator = _StubCoordinator()
    service = _service(tmp_path, coordinator=coordinator)

    await service.execute_calibration_pipeline(
        spec=_unnamed_pipeline_spec(),
        chip_id="chip-1",
        username="operator",
        project_id="project-1",
    )

    call = coordinator.run_calls[0]
    assert call["name"] == "t1"
    assert call["parameters"]["flow_name"] is None
    assert call["tags"] == []
    assert call["parameters"]["tags"] == []


@pytest.mark.asyncio
async def test_execute_calibration_pipeline_keeps_an_explicit_pipeline_name_and_tag(
    tmp_path: Path,
) -> None:
    """A caller's own 'pipeline' name and tag are kept as given."""
    coordinator = _StubCoordinator()
    service = _service(tmp_path, coordinator=coordinator)

    await service.execute_calibration_pipeline(
        spec=_unnamed_pipeline_spec(name="pipeline", tags=["pipeline", "nightly"]),
        chip_id="chip-1",
        username="operator",
        project_id="project-1",
    )

    call = coordinator.run_calls[0]
    assert call["name"] == "pipeline"
    assert call["parameters"]["flow_name"] == "pipeline"
    assert call["tags"] == ["nightly", "pipeline"]


@pytest.mark.asyncio
async def test_execute_calibration_pipeline_reports_a_dispatch_failure(tmp_path: Path) -> None:
    """A failed pipeline dispatch is surfaced as a server error."""
    service = _service(
        tmp_path,
        coordinator=_StubCoordinator(dispatch_failure=FlowDispatchError("prefect is down")),
    )

    with pytest.raises(AppError) as exc_info:
        await service.execute_calibration_pipeline(
            spec={"name": "pipe", "steps": []},
            chip_id="chip-1",
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "pipeline_dispatch_failed"
    assert exc_info.value.detail == "Failed to execute calibration pipeline 'pipe'"
    assert "is down" in str(exc_info.value.__cause__)


@pytest.mark.asyncio
async def test_execute_agent_candidate_apply_dispatches_in_the_background(
    tmp_path: Path,
) -> None:
    """Applying a candidate commit owns no lock and no execution row."""
    coordinator = _StubCoordinator(flow_run_id="flow-run-7")
    service = _service(tmp_path, coordinator=coordinator)

    response = await service.execute_agent_candidate_apply(
        project_id="project-1",
        session_id="session-1",
        commit_id="commit-1",
        push_to_github=True,
    )

    assert coordinator.run_calls == []
    assert coordinator.background_calls[0]["parameters"] == {
        "project_id": "project-1",
        "session_id": "session-1",
        "commit_id": "commit-1",
        "push_to_github": True,
    }
    assert response.execution_id == "flow-run-7"
    assert response.flow_run_id == "flow-run-7"
    assert response.flow_run_url.endswith("/prefect/runs/flow-run/flow-run-7")


@pytest.mark.asyncio
async def test_agent_candidate_apply_links_to_the_prefect_public_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.api.services.flow import system_flows
    from qdash.config import Settings

    settings = Settings.model_construct(
        client_url="http://127.0.0.1:5715", qdash_prefect_public_url="http://127.0.0.1:4200"
    )
    monkeypatch.setattr(system_flows, "get_settings", lambda: settings)
    service = _service(tmp_path, coordinator=_StubCoordinator(flow_run_id="flow-run-7"))

    response = await service.execute_agent_candidate_apply(
        project_id="project-1",
        session_id="session-1",
        commit_id="commit-1",
        push_to_github=True,
    )

    assert response.flow_run_url == "http://127.0.0.1:4200/runs/flow-run/flow-run-7"
    assert response.qdash_ui_url == "http://127.0.0.1:5715/"


@pytest.mark.asyncio
async def test_execute_agent_candidate_apply_fences_the_run_with_its_dispatch_token(
    tmp_path: Path,
) -> None:
    coordinator = _StubCoordinator(parameter_schema=FENCED_APPLY_SCHEMA)
    service = _service(tmp_path, coordinator=coordinator)

    await service.execute_agent_candidate_apply(
        project_id="project-1",
        session_id="session-1",
        commit_id="commit-1",
        push_to_github=False,
        dispatch_token="token-1",
    )

    call = coordinator.background_calls[0]
    assert call["parameters"].get("dispatch_token") == "token-1"
    assert call["idempotency_key"] == "agent-candidate-apply:commit-1:token-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("schema", [{"properties": {"commit_id": {}}}, None])
async def test_execute_agent_candidate_apply_refuses_a_deployment_that_cannot_fence_it(
    tmp_path: Path, schema: dict[str, Any] | None
) -> None:
    """A deployment registered before the token existed would run the apply unfenced."""
    coordinator = _StubCoordinator(parameter_schema=schema)
    service = _service(tmp_path, coordinator=coordinator)

    with pytest.raises(AppError) as exc_info:
        await service.execute_agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-1",
            push_to_github=False,
            dispatch_token="token-1",
        )

    assert exc_info.value.status_code == 503
    assert "restarted" in str(exc_info.value.detail)
    assert coordinator.background_calls == []


@pytest.mark.asyncio
async def test_execute_agent_candidate_apply_reports_an_unregistered_deployment(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path, coordinator=_StubCoordinator(unavailable=True))

    with pytest.raises(AppError) as exc_info:
        await service.execute_agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-1",
            push_to_github=False,
        )

    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_execute_agent_candidate_apply_reports_a_dispatch_failure(
    tmp_path: Path,
) -> None:
    """A failed background dispatch is surfaced as a server error."""
    service = _service(
        tmp_path,
        coordinator=_StubCoordinator(background_failure=FlowDispatchError("prefect is down")),
    )

    with pytest.raises(AppError) as exc_info:
        await service.execute_agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-1",
            push_to_github=False,
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "agent_apply_dispatch_failed"
    assert exc_info.value.detail == "Failed to dispatch agent candidate apply of commit 'commit-1'"
    assert "is down" in str(exc_info.value.__cause__)


def test_check_execution_availability_delegates_the_conflict_decision(tmp_path: Path) -> None:
    """Availability merges saved defaults and asks the coordinator about the scope."""
    repo = _FakeFlowRepository(flow=_make_flow(default_parameters={"mux_ids": [0]}))
    coordinator = _StubCoordinator(available=(False, "busy"))
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    result = service.check_execution_availability(
        ExecutionAvailabilityRequest(flow_name="my_flow", parameters={"chip_id": "chip-9"}),
        "project-1",
    )

    assert result.available is False
    assert result.reason == "busy"
    assert coordinator.availability_calls == [
        {
            "project_id": "project-1",
            "chip_id": "chip-9",
            "parameters": {"mux_ids": [0], "chip_id": "chip-9"},
            "workflow": True,
        }
    ]


def test_availability_rejects_missing_flow(tmp_path: Path) -> None:
    """Availability for an unknown flow is reported as not found."""
    with pytest.raises(AppError) as error:
        _service(tmp_path).check_execution_availability(
            ExecutionAvailabilityRequest(flow_name="missing"),
            "project-1",
        )

    assert error.value.status_code == 404


def test_check_execution_availability_asks_for_a_chip_when_none_resolves(
    tmp_path: Path,
) -> None:
    """Without a chip there is no scope to check, so the request is refused early."""
    repo = _FakeFlowRepository(flow=_make_flow(chip_id=""))
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    result = service.check_execution_availability(
        ExecutionAvailabilityRequest(flow_name="my_flow"),
        "project-1",
    )

    assert result.available is False
    assert result.reason == "Select a chip to check execution availability."
    assert coordinator.availability_calls == []


def test_template_accessors_delegate_to_the_catalog() -> None:
    """Templates and helper files are served from the shipped workflow tree."""
    service = FlowService(
        flow_repository=cast("MongoFlowRepository", _FakeFlowRepository()),
    )

    templates = service.list_templates()
    helpers = service.list_helper_files()

    assert any(template.id == "full_calibration" for template in templates)
    assert "__init__.py" in helpers
    assert service.get_helper_file("__init__.py") is not None
    assert service.get_template("full_calibration").code


@pytest.mark.asyncio
async def test_save_flow_keeps_the_stored_source_when_update_metadata_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On update, a source that cannot be stored is never deployed."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    repo.update_failure = RuntimeError("mongo is down")
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    new_code = FLOW_CODE + "\n# updated\n"
    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=new_code, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_metadata_save_failed"
    assert exc_info.value.detail == "Failed to save the metadata of flow 'my_flow'"
    assert "is down" in str(exc_info.value.__cause__)
    assert repo.flow is not None
    assert repo.flow.code == FLOW_CODE
    assert deployment.calls == []


@pytest.mark.asyncio
async def test_save_flow_keeps_the_stored_source_when_update_registration_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On update, a failed registration puts the previous source back."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    service = _service(
        tmp_path,
        repo=repo,
        deployment=_StubDeploymentClient(
            failure=DeploymentRegistrationError("500: worker is down")
        ),
    )

    new_code = FLOW_CODE + "\n# updated\n"
    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=new_code, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "flow_deployment_register_failed"
    assert exc_info.value.detail == "Failed to register the deployment of flow 'my_flow'"
    assert "is down" in str(exc_info.value.__cause__)
    assert repo.flow is not None
    assert repo.flow.code == FLOW_CODE
    assert [update.get("deployment_id") for update in repo.updated] == [None, None]


RENAMED_FLOW_CODE = "from prefect import flow\n\n\n@flow\ndef renamed():\n    pass\n"


async def _save_renamed(service: FlowService) -> AppError:
    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(
                name="my_flow",
                code=RENAMED_FLOW_CODE,
                chip_id="chip-1",
                flow_function_name="renamed",
            ),
            "operator",
            "project-1",
        )
    return exc_info.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failing_update", "registered"),
    [(1, False), (2, True)],
    ids=["source-write", "deployment-id-write"],
)
async def test_a_renamed_entrypoint_is_never_deployed_against_another_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_update: int,
    registered: bool,
) -> None:
    """Whichever write fails, a registered deployment pulls the source it was built from."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    repo.update_failure_on_call = failing_update
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    error = await _save_renamed(service)

    assert error.status_code == 500
    assert isinstance(error, OperationFailedError)
    assert error.code == "flow_metadata_save_failed"
    assert repo.flow is not None
    if registered:
        [call] = deployment.calls
        assert call["flow_function_name"] == "renamed"
        assert (repo.flow.code, repo.flow.flow_function_name) == (RENAMED_FLOW_CODE, "renamed")
    else:
        assert deployment.calls == []
        assert (repo.flow.code, repo.flow.flow_function_name) == (FLOW_CODE, "my_flow")


@pytest.mark.asyncio
async def test_a_failed_registration_of_a_renamed_entrypoint_restores_the_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The previous deployment keeps pulling the source and function it was built for."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    service = _service(
        tmp_path,
        repo=repo,
        deployment=_StubDeploymentClient(failure=DeploymentRegistrationError("500: down")),
    )

    error = await _save_renamed(service)

    assert error.status_code == 500
    assert repo.flow is not None
    assert (repo.flow.code, repo.flow.flow_function_name) == (FLOW_CODE, "my_flow")
    assert repo.flow.deployment_id == "deployment-1"


@pytest.mark.asyncio
async def test_an_update_whose_registration_outcome_is_unknown_keeps_the_new_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A deployment Prefect may have created still pulls the source it was built from."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    timed_out = DeploymentRegistrationError("read timed out", outcome_unknown=True)
    service = _service(tmp_path, repo=repo, deployment=_StubDeploymentClient(failure=timed_out))

    with caplog.at_level(logging.WARNING, logger="uvicorn.app"):
        error = await _save_renamed(service)

    assert error.status_code == 500
    assert isinstance(error, OperationFailedError)
    assert error.code == "flow_deployment_register_failed"
    assert repo.flow is not None
    assert (repo.flow.code, repo.flow.flow_function_name) == (RENAMED_FLOW_CODE, "renamed")
    assert len(repo.updated) == 1
    assert "may have been created" in caplog.text


@pytest.mark.asyncio
async def test_a_new_flow_whose_registration_outcome_is_unknown_is_kept(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The created record stays, so a deployment Prefect may have created has its source."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    timed_out = DeploymentRegistrationError("read timed out", outcome_unknown=True)
    service = _service(tmp_path, repo=repo, deployment=_StubDeploymentClient(failure=timed_out))

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 500
    assert repo.created[0]["code"] == FLOW_CODE
    assert repo.deleted == []


@pytest.mark.asyncio
async def test_an_unexpected_registration_error_keeps_the_new_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error that does not say whether a deployment was created is treated as unknown."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    service = _service(
        tmp_path, repo=repo, deployment=_StubDeploymentClient(failure=RuntimeError("boom"))
    )

    with pytest.raises(AppError):
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert repo.deleted == []


class _StatefulFlowRepository(_FakeFlowRepository):
    """Flow repository stub whose lookups see the flows it created."""

    @override
    def find_by_project_and_name(self, project_id: str, name: str) -> SimpleNamespace | None:
        """Return the flow created under this name, if any."""
        for created in self.created:
            if created["project_id"] == project_id and created["name"] == name:
                return SimpleNamespace(**created)
        return self.flow


class _SlowDeploymentClient(_StubDeploymentClient):
    """Deployment client stub that yields to the event loop while registering."""

    @override
    async def register(self, **kwargs: Any) -> str:
        """Pause, so a concurrent save can run while this one is in flight."""
        await asyncio.sleep(0.05)
        return await super().register(**kwargs)


@pytest.mark.asyncio
async def test_create_only_save_creates_a_new_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A create-only save of a free name stores and registers the flow."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    service = _service(tmp_path, repo=repo)

    response = await service.save_flow(
        SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", create_only=True),
        "operator",
        "project-1",
    )

    assert repo.created[0]["name"] == "my_flow"
    assert repo.created[0]["code"] == FLOW_CODE
    assert response.message == "Flow 'my_flow' created successfully"


@pytest.mark.asyncio
async def test_create_only_save_rejects_an_existing_flow_without_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A create-only save of a taken name returns 409 and leaves the flow as it was."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(
                name="my_flow", code=FLOW_CODE + "# new\n", chip_id="chip-2", create_only=True
            ),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Flow 'my_flow' already exists. Choose another name."
    assert deployment.calls == []
    assert repo.created == []
    assert repo.updated == []


@pytest.mark.asyncio
async def test_create_only_save_reports_a_concurrent_metadata_insert_as_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A unique-index violation on insert is a 409, before anything is deployed."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository()
    repo.create_failure = DuplicateFlowError("my_flow")
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", create_only=True),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 409
    assert deployment.calls == []


@pytest.mark.asyncio
async def test_concurrent_create_only_saves_create_the_flow_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Of two concurrent create-only saves of one name, one wins and the other gets 409."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _StatefulFlowRepository()
    deployment = _SlowDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)
    first = FLOW_CODE + "# first\n"
    second = FLOW_CODE + "# second\n"

    results = await asyncio.gather(
        service.save_flow(
            SaveFlowRequest(name="my_flow", code=first, chip_id="chip-1", create_only=True),
            "operator",
            "project-1",
        ),
        service.save_flow(
            SaveFlowRequest(name="my_flow", code=second, chip_id="chip-2", create_only=True),
            "operator",
            "project-1",
        ),
        return_exceptions=True,
    )

    conflicts = [r for r in results if isinstance(r, AppError) and r.status_code == 409]
    successes = [r for r in results if not isinstance(r, BaseException)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert len(repo.created) == 1
    assert len(deployment.calls) == 1
    winner = first if repo.created[0]["chip_id"] == "chip-1" else second
    assert repo.created[0]["code"] == winner


class _SavedElsewhereRepository(_FakeFlowRepository):
    """Flow repository stub that sees a flow once another process marks it saved."""

    def __init__(self, saved: Path) -> None:
        super().__init__()
        self._saved = saved

    @override
    def find_by_project_and_name(self, project_id: str, name: str) -> SimpleNamespace | None:
        """Return the flow the other process saved, once it has."""
        return _make_flow() if self._saved.exists() else None


@pytest.mark.asyncio
async def test_create_only_save_waits_for_a_save_in_another_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save holding the lock in another process finishes first; the create-only save then 409s."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    lock = FlowSaveLock(tmp_path / "locks")
    lock_path = lock.lock_path("project-1", "my_flow")
    lock_path.parent.mkdir(parents=True)
    saved = tmp_path / "saved"
    ready = tmp_path / "ready"
    # Popen only spawns; the test needs a real second process holding the lock.
    holder = subprocess.Popen(  # noqa: S603, ASYNC220
        [
            sys.executable,
            "-c",
            (
                "import sys, time\n"
                "from pathlib import Path\n"
                "from filelock import FileLock\n"
                "lock_path, saved, ready = map(Path, sys.argv[1:4])\n"
                "with FileLock(lock_path):\n"
                "    ready.write_text('1')\n"
                "    time.sleep(0.5)\n"
                "    saved.write_text('1')\n"
            ),
            str(lock_path),
            str(saved),
            str(ready),
        ],
    )
    repo = _SavedElsewhereRepository(saved)
    try:
        for _ in range(200):
            if ready.exists():
                break
            await asyncio.sleep(0.025)
        assert ready.exists()
        deployment = _StubDeploymentClient()
        service = _service(tmp_path, repo=repo, deployment=deployment)

        with pytest.raises(AppError) as exc_info:
            await service.save_flow(
                SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1", create_only=True),
                "operator",
                "project-1",
            )
    finally:
        holder.wait(timeout=10)

    assert exc_info.value.status_code == 409
    assert saved.exists()
    assert deployment.calls == []


@pytest.mark.asyncio
async def test_save_without_create_only_still_overwrites_an_existing_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default save keeps its overwrite behavior for the flow editor."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    repo = _FakeFlowRepository(flow=_make_flow())
    service = _service(tmp_path, repo=repo)

    new_code = FLOW_CODE + "# edited\n"
    response = await service.save_flow(
        SaveFlowRequest(name="my_flow", code=new_code, chip_id="chip-1"),
        "operator",
        "project-1",
    )

    assert repo.updated[0]["code"] == new_code
    assert response.message == "Flow 'my_flow' updated successfully"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "signature", ["", "qids=None", "mux_ids=None, qids=None, exclude_qids=None"]
)
async def test_target_override_uses_context_without_adding_unknown_parameters(tmp_path, signature):
    from qdash.datamodel.flow_targets import TARGET_CONTEXT_KEY, FlowTargetOverride

    source = f'def my_flow({signature}):\n    CalibrationSession.from_context(resolve_calib_context("user", "chip"))\n'
    coordinator = _StubCoordinator()
    service = _service(
        tmp_path, repo=_FakeFlowRepository(flow=_make_flow(code=source)), coordinator=coordinator
    )
    override = FlowTargetOverride(mux_ids=[2], exclude_qids=["9"])
    await service.execute_flow(
        "my_flow", ExecuteFlowRequest(target_override=override), "user", "project-1"
    )
    call = coordinator.run_calls[0]
    assert call["context"] == {TARGET_CONTEXT_KEY: {"mux_ids": [2], "exclude_qids": ["9"]}}
    if "mux_ids" in signature:
        assert call["parameters"]["mux_ids"] == [2]
        assert call["parameters"]["exclude_qids"] == ["9"]
        assert call["parameters"]["qids"] is None
    else:
        # A flow that cannot receive MUX targets keeps its saved qids; the
        # run context still carries the override to CalibrationSession.
        assert "mux_ids" not in call["parameters"]
        assert "qids" not in call["parameters"]


PAIR_FLOW = """
def my_flow(username, chip_id, schedule, project_id=None):
    targets = CouplingTargets(pairs=[pair for group in schedule for pair in group])
    steps = [GenerateCRSchedule(), TwoQubit(tasks=PAIR_TASKS)]
    context = resolve_calib_context(username, chip_id, project_id=project_id)
    return CalibrationSession.from_context(context).run(targets, steps=steps)
"""


def _pair_service(tmp_path: Path, coordinator: _StubCoordinator, **flow: Any) -> FlowService:
    return _service(
        tmp_path,
        repo=_FakeFlowRepository(flow=_make_flow(code=PAIR_FLOW, **flow)),
        coordinator=coordinator,
        coupling_ids=["63-85", "85-63", "64-42"],
    )


def test_get_flow_offers_pairs_only_for_automatic_coupling_flows(tmp_path: Path) -> None:
    coordinator = _StubCoordinator()
    response = _pair_service(tmp_path, coordinator).get_flow("my_flow", "op", "project-1")
    assert response.target_modes == ["coupling_pairs"]
    assert response.target_defaults is None

    service = _service(tmp_path, repo=_FakeFlowRepository(flow=_make_flow()))
    assert service.get_flow("my_flow", "op", "project-1").target_modes == [
        "mux_ids",
        "qids",
    ]


@pytest.mark.asyncio
async def test_coupling_override_dispatches_directed_pairs_without_touching_schedule(
    tmp_path: Path,
) -> None:
    from qdash.datamodel.flow_targets import TARGET_CONTEXT_KEY, FlowTargetOverride

    coordinator = _StubCoordinator()
    saved = {"schedule": [[["0", "1"]]]}
    service = _pair_service(tmp_path, coordinator, default_parameters=saved)
    override = FlowTargetOverride(coupling_pairs=[["63", "85"], ["85", "63"], ["64", "42"]])

    await service.execute_flow(
        "my_flow", ExecuteFlowRequest(target_override=override), "user", "project-1"
    )

    call = coordinator.run_calls[0]
    assert call["context"] == {
        TARGET_CONTEXT_KEY: {
            "coupling_pairs": [["63", "85"], ["85", "63"], ["64", "42"]],
            "exclude_qids": [],
        }
    }
    # The saved schedule still satisfies the template; the runtime replaces it.
    assert call["parameters"]["schedule"] == [[["0", "1"]]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"coupling_pairs": [["63", "86"]]}, "not found on chip 'chip-1': 63-86"),
        ({"coupling_pairs": [["42", "64"]]}, "42-64"),
        ({"qids": ["63"]}, "does not accept qids"),
    ],
)
async def test_invalid_pair_overrides_are_rejected_before_dispatch(
    tmp_path: Path, override: dict[str, Any], message: str
) -> None:
    from qdash.datamodel.flow_targets import FlowTargetOverride

    coordinator = _StubCoordinator()
    service = _pair_service(tmp_path, coordinator)
    request = ExecuteFlowRequest(target_override=FlowTargetOverride.model_validate(override))

    with pytest.raises(AppError) as exc_info:
        await service.execute_flow("my_flow", request, "user", "project-1")

    assert exc_info.value.status_code == 400
    assert message in str(exc_info.value.detail)
    assert coordinator.run_calls == []


@pytest.mark.asyncio
async def test_pair_override_is_rejected_for_qubit_flows(tmp_path: Path) -> None:
    from qdash.datamodel.flow_targets import FlowTargetOverride

    source = 'def my_flow():\n    CalibrationSession.from_context(resolve_calib_context("u", "c")).run(QubitTargets(["0"]))\n'
    coordinator = _StubCoordinator()
    service = _service(
        tmp_path,
        repo=_FakeFlowRepository(flow=_make_flow(code=source)),
        coordinator=coordinator,
        coupling_ids=["0-1"],
    )
    request = ExecuteFlowRequest(target_override=FlowTargetOverride(coupling_pairs=[["0", "1"]]))

    with pytest.raises(AppError, match="does not accept coupling_pairs"):
        await service.execute_flow("my_flow", request, "user", "project-1")
    assert coordinator.run_calls == []


def test_list_flows_hides_archived_flows_unless_asked(tmp_path: Path) -> None:
    """The archive filter is passed to the repository and reported on each summary."""
    repo = _FakeFlowRepository()
    repo.listed = [_make_flow(is_archived=True, archived_at=TIMESTAMP)]
    service = _service(tmp_path, repo=repo)

    service.list_flows("operator", "project-1")
    response = service.list_flows("operator", "project-1", include_archived=True)

    assert repo.list_include_archived == [False, True]
    assert response.flows[0].is_archived is True
    assert response.flows[0].archived_at == TIMESTAMP


def test_get_flow_reports_the_archive_state(tmp_path: Path) -> None:
    """An archived flow stays readable and says it is archived."""
    flow = _make_flow(is_archived=True, archived_at=TIMESTAMP)
    service = _service(tmp_path, repo=_FakeFlowRepository(flow=flow))

    response = service.get_flow("my_flow", "operator", "project-1")

    assert response.is_archived is True
    assert response.archived_at == TIMESTAMP


@pytest.mark.asyncio
async def test_archive_flow_pauses_schedules_and_marks_the_flow(tmp_path: Path) -> None:
    """Archiving pauses the deployment's cron schedules before recording the archive."""
    repo = _FakeFlowRepository(flow=_make_flow())
    coordinator = _StubCoordinator()
    coordinator.paused_count = 2
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert coordinator.paused_deployments == ["deployment-1"]
    assert repo.archived_calls == [True]
    assert response.is_archived is True
    assert response.archived_at == TIMESTAMP
    assert response.paused_schedules == 2


@pytest.mark.asyncio
async def test_archive_flow_without_deployment_pauses_nothing(tmp_path: Path) -> None:
    """A flow with no deployment is archived without touching Prefect."""
    repo = _FakeFlowRepository(flow=_make_flow(deployment_id=None))
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert coordinator.paused_deployments == []
    assert response.paused_schedules == 0


@pytest.mark.asyncio
async def test_restore_flow_clears_the_archive(tmp_path: Path) -> None:
    """Restoring clears the archive without touching schedules."""
    flow = _make_flow(is_archived=True, archived_at=TIMESTAMP)
    repo = _FakeFlowRepository(flow=flow)
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.archive_flow("my_flow", "operator", "project-1", archived=False)

    assert coordinator.paused_deployments == []
    assert repo.archived_calls == [False]
    assert response.is_archived is False
    assert response.archived_at is None
    assert response.message == "Flow 'my_flow' restored successfully"


@pytest.mark.asyncio
async def test_archive_flow_retry_pauses_again_and_keeps_the_archive_time(tmp_path: Path) -> None:
    """Archiving an archived flow pauses its schedules again without re-recording the archive."""
    flow = _make_flow(is_archived=True, archived_at=TIMESTAMP)
    repo = _FakeFlowRepository(flow=flow)
    coordinator = _StubCoordinator()
    coordinator.paused_count = 1
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert coordinator.paused_deployments == ["deployment-1"]
    assert repo.archived_calls == []
    assert response.is_archived is True
    assert response.archived_at == TIMESTAMP
    assert response.paused_schedules == 1


@pytest.mark.asyncio
async def test_restore_of_an_active_flow_changes_nothing(tmp_path: Path) -> None:
    """Restoring a flow that is not archived is returned unchanged."""
    repo = _FakeFlowRepository(flow=_make_flow())
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    response = await service.archive_flow("my_flow", "operator", "project-1", archived=False)

    assert repo.archived_calls == []
    assert coordinator.paused_deployments == []
    assert response.is_archived is False


@pytest.mark.asyncio
async def test_archive_flow_is_refused_when_schedules_cannot_be_paused(tmp_path: Path) -> None:
    """A Prefect failure while pausing rolls the recorded archive back and answers 503."""
    repo = _FakeFlowRepository(flow=_make_flow())
    coordinator = _StubCoordinator()
    coordinator.pause_failure = SchedulePauseError("deployment-1")
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    with pytest.raises(AppError) as exc_info:
        await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert exc_info.value.status_code == 503
    assert "archive state was not changed" in str(exc_info.value.detail)
    assert repo.archived_calls == [True, False]
    assert repo.flow is not None
    assert repo.flow.is_archived is False
    assert repo.flow.archived_at is None


@pytest.mark.asyncio
async def test_archive_flow_rejects_an_unknown_flow(tmp_path: Path) -> None:
    """Archiving an unknown flow is reported as not found."""
    with pytest.raises(AppError) as exc_info:
        await _service(tmp_path).archive_flow("missing", "operator", "project-1", archived=True)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_archived_flow_cannot_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saving over an archived flow is refused before its source or deployment change."""
    monkeypatch.setattr(flow_library_module, "format_source_for_save", lambda code: code)
    flow = _make_flow(is_archived=True)
    repo = _FakeFlowRepository(flow=flow)
    deployment = _StubDeploymentClient()
    service = _service(tmp_path, repo=repo, deployment=deployment)

    with pytest.raises(AppError) as exc_info:
        await service.save_flow(
            SaveFlowRequest(name="my_flow", code=FLOW_CODE, chip_id="chip-1"),
            "operator",
            "project-1",
        )

    assert exc_info.value.status_code == 400
    assert "archived" in str(exc_info.value.detail)
    assert deployment.calls == []
    assert repo.updated == []


def test_archived_flow_cannot_be_moved(tmp_path: Path) -> None:
    """Moving an archived flow is refused."""
    flow = _make_flow(is_archived=True)
    repo = _FakeFlowRepository(flow=flow)

    with pytest.raises(AppError) as exc_info:
        _service(tmp_path, repo=repo).move_flow("my_flow", "project-1", "daily")

    assert exc_info.value.status_code == 400
    assert repo.updated == []


def test_archived_flow_cannot_be_executed(tmp_path: Path) -> None:
    """Preparing a run of an archived flow is refused before anything is dispatched."""
    flow = _make_flow(is_archived=True)
    service = _service(tmp_path, repo=_FakeFlowRepository(flow=flow))

    with pytest.raises(AppError) as exc_info:
        service.prepare_flow_run(
            "my_flow", ExecuteFlowRequest(parameters={}), "operator", "project-1"
        )

    assert exc_info.value.status_code == 400
    assert "archived" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_flow_archived_after_preparation_is_not_dispatched(tmp_path: Path) -> None:
    """An archive that lands between preparing and launching the run stops the launch."""
    flow = _make_flow()
    repo = _FakeFlowRepository(flow=flow)
    coordinator = _StubCoordinator()
    service = _service(tmp_path, repo=repo, coordinator=coordinator)
    prepared = service.prepare_flow_run(
        "my_flow", ExecuteFlowRequest(parameters={}), "operator", "project-1"
    )
    flow.is_archived = True

    with pytest.raises(AppError) as exc_info:
        await service.dispatch_flow_run(prepared)

    assert exc_info.value.status_code == 400
    assert "archived" in str(exc_info.value.detail)
    assert coordinator.run_calls == []


@pytest.mark.asyncio
async def test_archive_retry_failure_keeps_an_archived_flow_archived(tmp_path: Path) -> None:
    """A Prefect failure on a retried archive answers 503 and leaves the archive as it was."""
    flow = _make_flow(is_archived=True, archived_at=TIMESTAMP)
    repo = _FakeFlowRepository(flow=flow)
    coordinator = _StubCoordinator()
    coordinator.pause_failure = SchedulePauseError("deployment-1")
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    with pytest.raises(AppError) as exc_info:
        await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert exc_info.value.status_code == 503
    assert "archive state was not changed" in str(exc_info.value.detail)
    assert repo.archived_calls == []
    assert flow.is_archived is True
    assert flow.archived_at == TIMESTAMP


@pytest.mark.asyncio
async def test_archive_flow_records_the_archive_before_stopping_schedules(tmp_path: Path) -> None:
    """Schedules are stopped only once the archive is stored.

    A schedule written just before the archive is stored is still stopped by the pause that
    follows, and one written after it sees the archive on its own re-check.
    """
    flow = _make_flow()
    repo = _FakeFlowRepository(flow=flow)
    archived_when_paused: list[bool] = []

    class _OrderCoordinator(_StubCoordinator):
        @override
        async def pause_deployment_schedules(self, deployment_id: str) -> int:
            archived_when_paused.append(flow.is_archived)
            return 1

    service = _service(tmp_path, repo=repo, coordinator=_OrderCoordinator())

    response = await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert archived_when_paused == [True]
    assert repo.archived_calls == [True]
    assert response.is_archived is True
    assert response.paused_schedules == 1


@pytest.mark.asyncio
async def test_archive_flow_stays_archived_when_the_rollback_fails(tmp_path: Path) -> None:
    """A rollback that cannot be stored leaves the flow archived and says so in the 503."""
    flow = _make_flow()
    calls: list[bool] = []

    class _NoRollbackRepository(_FakeFlowRepository):
        @override
        def set_archived(self, flow: SimpleNamespace, *, is_archived: bool) -> SimpleNamespace:
            calls.append(is_archived)
            if not is_archived:
                raise RuntimeError("mongo down")
            return super().set_archived(flow, is_archived=is_archived)

    repo = _NoRollbackRepository(flow=flow)
    coordinator = _StubCoordinator()
    coordinator.pause_failure = SchedulePauseError("deployment-1")
    service = _service(tmp_path, repo=repo, coordinator=coordinator)

    with pytest.raises(AppError) as exc_info:
        await service.archive_flow("my_flow", "operator", "project-1", archived=True)

    assert exc_info.value.status_code == 503
    assert "stays archived" in str(exc_info.value.detail)
    assert calls == [True, False]
    assert flow.is_archived is True


@pytest.mark.asyncio
async def test_execute_flow_without_a_chip_refuses_a_deleted_project(tmp_path: Path) -> None:
    """A flow that claims no lock still checks its project exists before reaching Prefect."""
    from unittest.mock import AsyncMock, MagicMock

    from qdash.api.services.flow.execution import ExecutionCoordinator

    prefect = AsyncMock()
    locks = MagicMock()
    coordinator = ExecutionCoordinator(
        lock_repository=locks,
        execution_repository=MagicMock(),
        prefect=prefect,
        project_repository=MagicMock(find_by_id=MagicMock(return_value=None)),
    )
    service = _service(
        tmp_path,
        repo=_FakeFlowRepository(flow=_make_flow(chip_id="")),
        coordinator=cast("_StubCoordinator", coordinator),
    )

    with pytest.raises(AppError) as exc_info:
        await service.execute_flow(
            name="my_flow",
            request=ExecuteFlowRequest(parameters={}),
            username="operator",
            project_id="project-1",
        )

    assert exc_info.value.status_code == 404
    prefect.create_flow_run.assert_not_awaited()
    locks.try_lock.assert_not_called()
