"""System flow launches reach the deployment on their backend's work pool."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.api.lib.errors import AppError
from qdash.api.services.flow import dispatch as dispatch_module
from qdash.api.services.flow.dispatch import (
    CALIBRATION_RUN_DEPLOYMENT,
    SINGLE_TASK_DEPLOYMENT,
    backend_deployment,
)
from qdash.api.services.flow.execution import DispatchResult
from qdash.api.services.flow.system_flows import SystemFlowLauncher
from qdash.api.services.orchestration import SystemDeployment, SystemDeploymentUnavailable
from qdash.datamodel.calibration_plan import APPROVED_PLAN_CONTRACT, APPROVED_PLAN_CONTRACT_KEY

if TYPE_CHECKING:
    from qdash.api.services.flow.execution import ExecutionCoordinator

_POOLS = {"lab": "lab-pool", "sim": "user-flows-pool"}
_DEFAULT_BACKEND = "lab"
_SPEC = {"name": "nightly", "steps": [{"task": "CheckRabi", "qids": ["0"]}]}


@pytest.fixture(autouse=True)
def backend_pools(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve ``lab`` from its own pool and ``sim`` from the default one; ``lab`` is default."""

    def pool_of(backend: str | None = None) -> str:
        return _POOLS.get(backend or _DEFAULT_BACKEND, "user-flows-pool")

    monkeypatch.setattr(dispatch_module, "get_backend_work_pool", pool_of)


class _Coordinator:
    """Records the deployment names a launch resolves; ``registered`` lists those that exist."""

    def __init__(self, registered: set[str] | None = None) -> None:
        self.registered = registered
        self.read_names: list[str] = []
        self.run_calls: list[dict[str, Any]] = []

    def _check(self, deployment_name: str) -> None:
        self.read_names.append(deployment_name)
        if self.registered is not None and deployment_name not in self.registered:
            raise SystemDeploymentUnavailable(deployment_name)

    async def read_deployment_id(self, deployment_name: str) -> str:
        self._check(deployment_name)
        return f"id:{deployment_name}"

    async def read_deployment(self, deployment_name: str) -> SystemDeployment:
        self._check(deployment_name)
        schema = {
            "properties": {"approved_plan": {APPROVED_PLAN_CONTRACT_KEY: APPROVED_PLAN_CONTRACT}}
        }
        return SystemDeployment(id=cast("Any", f"id:{deployment_name}"), parameter_schema=schema)

    async def dispatch_run(self, **kwargs: Any) -> DispatchResult:
        self.run_calls.append(kwargs)
        return DispatchResult(
            flow_run_id="run-1", flow_run_url="", execution_id="exec-1", qdash_ui_url=""
        )


def _launcher(coordinator: _Coordinator) -> SystemFlowLauncher:
    return SystemFlowLauncher(cast("ExecutionCoordinator", coordinator))


async def _single_task(launcher: SystemFlowLauncher, backend_name: str | None) -> None:
    await launcher.execute_single_task_from_snapshot(
        task_name="CheckRabi",
        qid="0",
        chip_id="chip-1",
        source_execution_id=None,
        username="operator",
        project_id="project-1",
        backend_name=backend_name,
    )


def test_backend_deployment_keeps_the_plain_name_on_the_default_pool() -> None:
    target = backend_deployment(SINGLE_TASK_DEPLOYMENT, "sim")

    assert target.name == SINGLE_TASK_DEPLOYMENT
    assert target.work_pool == "user-flows-pool"


def test_backend_deployment_names_the_copy_on_a_backend_pool() -> None:
    target = backend_deployment(CALIBRATION_RUN_DEPLOYMENT, "lab")

    assert target.name == f"{CALIBRATION_RUN_DEPLOYMENT}--lab-pool"
    assert target.work_pool == "lab-pool"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend_name", "expected"),
    [
        ("lab", f"{SINGLE_TASK_DEPLOYMENT}--lab-pool"),
        ("sim", SINGLE_TASK_DEPLOYMENT),
        # No backend means the default backend, which the worker runs too.
        (None, f"{SINGLE_TASK_DEPLOYMENT}--lab-pool"),
    ],
)
async def test_single_task_runs_on_the_backends_pool(
    backend_name: str | None, expected: str
) -> None:
    coordinator = _Coordinator()

    await _single_task(_launcher(coordinator), backend_name)

    assert coordinator.read_names == [expected]
    assert coordinator.run_calls[0]["deployment_id"] == f"id:{expected}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend_name", "expected"),
    [("lab", f"{CALIBRATION_RUN_DEPLOYMENT}--lab-pool"), ("sim", CALIBRATION_RUN_DEPLOYMENT)],
)
async def test_pipeline_runs_on_the_backends_pool(backend_name: str, expected: str) -> None:
    coordinator = _Coordinator()

    await _launcher(coordinator).execute_calibration_spec(
        spec=_SPEC,
        chip_id="chip-1",
        username="operator",
        project_id="project-1",
        backend_name=backend_name,
    )

    assert coordinator.read_names == [expected]
    assert coordinator.run_calls[0]["deployment_id"] == f"id:{expected}"


@pytest.mark.asyncio
async def test_approved_plan_run_checks_the_backends_pool_deployment() -> None:
    coordinator = _Coordinator()

    deployment_id = await _launcher(coordinator).approved_plan_deployment("lab")

    assert coordinator.read_names == [f"{CALIBRATION_RUN_DEPLOYMENT}--lab-pool"]
    assert str(deployment_id) == f"id:{CALIBRATION_RUN_DEPLOYMENT}--lab-pool"


@pytest.mark.asyncio
async def test_a_missing_backend_pool_worker_is_named_in_the_503() -> None:
    """Only the default pool's deployments exist: the run is refused, naming the pool."""
    coordinator = _Coordinator(registered={SINGLE_TASK_DEPLOYMENT, CALIBRATION_RUN_DEPLOYMENT})

    with pytest.raises(AppError) as exc_info:
        await _single_task(_launcher(coordinator), "lab")

    assert exc_info.value.status_code == 503
    assert "work pool 'lab-pool'" in str(exc_info.value.detail)
    assert "QDASH_WORK_POOL=lab-pool" in str(exc_info.value.detail)
    assert coordinator.run_calls == []


@pytest.mark.asyncio
async def test_a_missing_default_pool_deployment_keeps_the_plain_503() -> None:
    coordinator = _Coordinator(registered=set())

    with pytest.raises(AppError) as exc_info:
        await _single_task(_launcher(coordinator), "sim")

    assert exc_info.value.status_code == 503
    assert "work pool" not in str(exc_info.value.detail)
