"""Register the built-in system flows as Prefect deployments on worker startup.

The worker container has Prefect and the workflow package installed, so each system flow
(such as single-task re-execution) is imported and registered with the Prefect client
directly. The parameter schema is the one Prefect built from the flow's signature; the
API relies on it to see which parameters a system deployment accepts.

It runs after setup_work_pool.py and before the worker starts.
"""

from __future__ import annotations

import asyncio
import importlib
from dataclasses import dataclass
from logging import getLogger
from typing import TYPE_CHECKING, Any

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import DeploymentScheduleCreate
from prefect.exceptions import ObjectNotFound

from qdash.common.config.paths import WORKFLOW_DIR
from qdash.workflow.setup_work_pool import WORK_POOL_NAME, setup_work_pool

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
        module="qdash.workflow.service.single_task_flow",
        flow_function_name="single_task_executor",
        deployment_name="system-single-task",
    ),
    SystemFlow(
        module="qdash.workflow.service.pipeline_flow",
        flow_function_name="calibration_pipeline",
        deployment_name="system-calibration-pipeline",
    ),
]


AGENT_SYSTEM_FLOWS = [
    SystemFlow(
        module="qdash.workflow.service.agent_candidate_apply_flow",
        flow_function_name="agent_candidate_apply",
        deployment_name="system-candidate-apply",
    ),
]


def get_system_flows() -> list[SystemFlow]:
    """Return all built-in deployments registered by the worker."""
    return [*SYSTEM_FLOWS, *AGENT_SYSTEM_FLOWS]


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


async def register_system_flow(client: PrefectClient, system_flow: SystemFlow) -> str:
    """Register one system flow and return its deployment ID."""
    flow_obj = load_flow(system_flow)
    schema = flow_obj.parameters.model_dump_for_openapi()
    schedules, parameters = await _existing_state(
        client, flow_obj.name, system_flow.deployment_name
    )
    flow_id = await client.create_flow(flow_obj)
    deployment_id = await client.create_deployment(
        flow_id=flow_id,
        name=system_flow.deployment_name,
        work_pool_name=WORK_POOL_NAME,
        entrypoint=system_flow.entrypoint,
        path=str(WORKFLOW_DIR),
        schedules=schedules or None,
        parameters=parameters,
        parameter_openapi_schema=schema,
        enforce_parameter_schema=False,
    )
    return str(deployment_id)


async def register_system_flows() -> None:
    """Register every built-in worker deployment with Prefect."""
    await setup_work_pool()
    async with get_client() as client:
        for system_flow in get_system_flows():
            name = system_flow.deployment_name
            logger.info("Registering system deployment '%s'", name)
            try:
                deployment_id = await register_system_flow(client, system_flow)
            except Exception:
                logger.exception("Failed to register system deployment '%s'", name)
                raise
            logger.info("System deployment '%s' registered: deployment_id=%s", name, deployment_id)


if __name__ == "__main__":
    asyncio.run(register_system_flows())
