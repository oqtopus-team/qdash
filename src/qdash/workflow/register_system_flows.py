"""Register the built-in system flows as Prefect deployments on worker startup.

The worker container has Prefect and the workflow package installed, so each system flow
(such as single-task re-execution) is imported and registered with the Prefect client
directly. The parameter schema is the one Prefect built from the flow's signature; the
API relies on it to see which parameters a system deployment accepts.

It runs after setup_work_pool.py and before the worker starts.

Each worker registers on the pool it serves (``--pool`` or ``QDASH_WORK_POOL``). The
single-task and pipeline flows run a backend, so a worker for a backend's own work pool
registers its own copies of them, named ``<deployment>--<pool>`` by
``qdash.common.work_pools.system_deployment_name``; the API launches a run on the copy of its
backend's pool. ``--backend-only`` leaves out the flows that serve no backend (agent candidate
apply), which only the main worker on the default pool registers.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import DeploymentScheduleCreate
from prefect.exceptions import ObjectNotFound

from qdash.common.config.paths import WORKFLOW_DIR
from qdash.common.work_pools import system_deployment_name
from qdash.workflow.setup_work_pool import WORK_POOL_NAME, resolve_work_pool, setup_work_pool

if TYPE_CHECKING:
    from prefect.client.orchestration import PrefectClient
    from prefect.flows import Flow

logger = getLogger(__name__)

_WORKFLOW_PACKAGE = "qdash.workflow."


@dataclass(frozen=True, slots=True)
class SystemFlow:
    """A built-in flow the worker registers, and the deployment it registers it as."""

    module: str
    flow_function_name: str
    deployment_name: str

    @property
    def entrypoint(self) -> str:
        """The flow's entrypoint, relative to the worker's workflow directory."""
        relative = self.module.removeprefix(_WORKFLOW_PACKAGE).replace(".", "/")
        return f"{relative}.py:{self.flow_function_name}"


SYSTEM_FLOWS = [
    SystemFlow(
        module="qdash.workflow.service._internal.flows.single_task_flow",
        flow_function_name="single_task_executor",
        deployment_name="system-single-task",
    ),
    SystemFlow(
        module="qdash.workflow.service._internal.flows.pipeline_flow",
        flow_function_name="calibration_pipeline",
        deployment_name="system-calibration-pipeline",
    ),
]


AGENT_SYSTEM_FLOWS = [
    SystemFlow(
        module="qdash.workflow.service._internal.flows.agent_candidate_apply_flow",
        flow_function_name="agent_candidate_apply",
        deployment_name="system-candidate-apply",
    ),
]


def get_system_flows(*, backend_only: bool = False) -> list[SystemFlow]:
    """Return the built-in deployments a worker registers; ``backend_only`` drops agent flows."""
    if backend_only:
        return list(SYSTEM_FLOWS)
    return [*SYSTEM_FLOWS, *AGENT_SYSTEM_FLOWS]


def deployment_path() -> Path:
    """The directory system flow entrypoints are relative to on this worker.

    The container's ``/app/qdash/workflow`` when it exists; otherwise, as for a worker in a
    lab's own virtual environment, the installed ``qdash.workflow`` package.
    """
    if WORKFLOW_DIR.is_dir():
        return WORKFLOW_DIR
    package = importlib.import_module("qdash.workflow")
    return Path(next(iter(package.__path__)))


def load_flow(system_flow: SystemFlow) -> Flow[..., Any]:
    """Import a system flow's module and return its Prefect flow object."""
    module = importlib.import_module(system_flow.module)
    return getattr(module, system_flow.flow_function_name)


async def _existing_state(
    client: PrefectClient,
    flow_name: str,
    deployment_name: str,
) -> tuple[list[DeploymentScheduleCreate], dict[str, Any]]:
    """The schedules and parameters of the deployment being replaced, if it exists.

    Re-registering a deployment overwrites its schedules and parameters, so they are read
    first and carried over (issue #793).
    """
    try:
        deployment = await client.read_deployment_by_name(f"{flow_name}/{deployment_name}")
    except ObjectNotFound:
        return [], {}
    schedules = [
        DeploymentScheduleCreate(
            schedule=item.schedule,
            active=item.active,
            max_scheduled_runs=item.max_scheduled_runs,
            parameters=item.parameters,
            slug=item.slug,
        )
        for item in deployment.schedules or []
    ]
    return schedules, dict(deployment.parameters or {})


async def register_system_flow(
    client: PrefectClient,
    system_flow: SystemFlow,
    *,
    work_pool_name: str = WORK_POOL_NAME,
    path: Path = WORKFLOW_DIR,
) -> str:
    """Register one system flow on ``work_pool_name`` and return its deployment ID."""
    flow_obj = load_flow(system_flow)
    schema = flow_obj.parameters.model_dump_for_openapi()
    name = system_deployment_name(system_flow.deployment_name, work_pool_name)
    schedules, parameters = await _existing_state(client, flow_obj.name, name)
    flow_id = await client.create_flow(flow_obj)
    deployment_id = await client.create_deployment(
        flow_id=flow_id,
        name=name,
        work_pool_name=work_pool_name,
        entrypoint=system_flow.entrypoint,
        path=str(path),
        schedules=schedules or None,
        parameters=parameters,
        parameter_openapi_schema=schema,
        enforce_parameter_schema=False,
    )
    return str(deployment_id)


def check_work_pool(work_pool_name: str, *, backend_only: bool) -> None:
    """Refuse the full set of system flows on any pool but the default one.

    Raises:
        ValueError: ``work_pool_name`` is not the default pool and ``backend_only`` is not set.
    """
    if not backend_only and work_pool_name != WORK_POOL_NAME:
        msg = (
            f"Only the default pool {WORK_POOL_NAME} takes every system flow; register on "
            f"{work_pool_name!r} with --backend-only"
        )
        raise ValueError(msg)


async def register_system_flows(
    work_pool_name: str = WORK_POOL_NAME,
    *,
    backend_only: bool = False,
    path: Path = WORKFLOW_DIR,
) -> None:
    """Register the built-in worker deployments on ``work_pool_name`` with Prefect.

    Raises:
        ValueError: ``work_pool_name`` is not the default pool and ``backend_only`` is not
            set. The API reaches the agent candidate apply flow only on the default pool, so
            the full set registers there; a backend's own pool takes only its flows.
    """
    check_work_pool(work_pool_name, backend_only=backend_only)
    await setup_work_pool(work_pool_name)
    async with get_client() as client:
        for system_flow in get_system_flows(backend_only=backend_only):
            name = system_deployment_name(system_flow.deployment_name, work_pool_name)
            logger.info("Registering system deployment '%s' on '%s'", name, work_pool_name)
            try:
                deployment_id = await register_system_flow(
                    client, system_flow, work_pool_name=work_pool_name, path=path
                )
            except Exception:
                logger.exception("Failed to register system deployment '%s'", name)
                raise
            logger.info("System deployment '%s' registered: deployment_id=%s", name, deployment_id)


def main(argv: list[str] | None = None) -> None:
    """Register the system flows on the pool named by ``--pool`` or ``QDASH_WORK_POOL``."""
    parser = argparse.ArgumentParser(description="Register the QDash system flows.")
    parser.add_argument("--pool", help="Work pool name (default: $QDASH_WORK_POOL or the default)")
    parser.add_argument(
        "--backend-only",
        action="store_true",
        help="Register only the flows that run a backend (single task, calibration pipeline)",
    )
    args = parser.parse_args(argv)
    try:
        work_pool = resolve_work_pool(args.pool)
        check_work_pool(work_pool, backend_only=args.backend_only)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    asyncio.run(
        register_system_flows(work_pool, backend_only=args.backend_only, path=deployment_path())
    )


if __name__ == "__main__":
    main()
