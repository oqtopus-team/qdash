"""Register system Prefect deployments on worker startup.

This script registers built-in system flows (like single-task re-execution)
as Prefect deployments via the deployment-service HTTP API — the same
code path used for user flows.

It runs after setup_work_pool.py and before the worker starts.
"""

import asyncio
import os
from logging import getLogger

import httpx

logger = getLogger(__name__)

DEPLOYMENT_SERVICE_URL = os.getenv("DEPLOYMENT_SERVICE_URL", "http://deployment-service:8001")

SYSTEM_FLOWS = [
    {
        "file_path": "/app/qdash/workflow/service/single_task_flow.py",
        "flow_function_name": "single_task_executor",
        "deployment_name": "system-single-task",
    },
    {
        "file_path": "/app/qdash/workflow/service/pipeline_flow.py",
        "flow_function_name": "calibration_pipeline",
        "deployment_name": "system-calibration-pipeline",
    },
]


AGENT_SYSTEM_FLOWS = [
    {
        "file_path": "/app/qdash/workflow/service/agent_candidate_apply_flow.py",
        "flow_function_name": "agent_candidate_apply",
        "deployment_name": "system-candidate-apply",
    },
]


def get_system_flows() -> list[dict[str, str]]:
    """Return all built-in deployments registered by the worker."""
    return [*SYSTEM_FLOWS, *AGENT_SYSTEM_FLOWS]


async def register_system_flows() -> None:
    """Register built-in worker deployments via deployment-service."""
    async with httpx.AsyncClient() as client:
        for deployment in get_system_flows():
            name = deployment["deployment_name"]
            logger.info("Registering system deployment '%s' via %s", name, DEPLOYMENT_SERVICE_URL)
            response = await client.post(
                f"{DEPLOYMENT_SERVICE_URL}/register-deployment",
                json=deployment,
                timeout=30.0,
            )
            if response.is_error:
                logger.error(
                    "Failed to register system deployment '%s': HTTP %s: %s",
                    name,
                    response.status_code,
                    response.text,
                )
            response.raise_for_status()
            data = response.json()
            logger.info(
                "System deployment '%s' registered: deployment_id=%s", name, data["deployment_id"]
            )


if __name__ == "__main__":
    asyncio.run(register_system_flows())
