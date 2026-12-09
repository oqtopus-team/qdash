"""Point saved-flow deployments registered from shared files at the MongoDB pull step.

Before saved flow sources moved to MongoDB, the API wrote each flow to
``/app/qdash/workflow/user_flows/<project>/<name>.py`` and registered its deployment with
``path=/app/qdash/workflow`` and an entrypoint under ``user_flows/``, which the worker read
from a volume it shared with the API. This script runs on worker startup, after the system
flows are registered. It updates each such deployment in place so it pulls its source from
MongoDB instead, keeping its ID, schedules, parameters and run history.

It is idempotent: a relocated deployment no longer matches. A deployment it cannot update is
logged and left as it is; worker startup goes on either way.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from logging import getLogger
from typing import TYPE_CHECKING

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import DeploymentUpdate
from prefect.client.schemas.filters import WorkPoolFilter, WorkPoolFilterName

from qdash.common.user_flows import (
    is_valid_user_flow_name,
    user_flow_entrypoint,
    user_flow_pull_steps,
)
from qdash.workflow.setup_work_pool import WORK_POOL_NAME

if TYPE_CHECKING:
    from prefect.client.orchestration import PrefectClient
    from prefect.client.schemas.responses import DeploymentResponse

# Named explicitly: the worker runs this file as a script, where __name__ is "__main__".
logger = getLogger("qdash.workflow.relocate_user_flow_deployments")

_PAGE_SIZE = 200
# ``user_flows/<project dir>/<name>.py:<function>``, relative to the workflow directory or
# (for a flow saved by an API on the host) as an absolute path ending the same way.
_LEGACY_ENTRYPOINT = re.compile(
    r"(?:^|/)user_flows/(?P<project_dir>[^/]+)/(?P<name>[A-Za-z0-9_]+)\.py"
    r":(?P<function>[A-Za-z_][A-Za-z0-9_]*)$"
)
# The legacy flow store replaced these characters of a project ID to name its directory.
_UNSAFE_PROJECT_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


@dataclass(frozen=True, slots=True)
class LegacyUserFlowDeployment:
    """A deployment that still loads its flow from the shared user flow directory."""

    project_id: str
    name: str
    flow_function_name: str


@dataclass(slots=True)
class RelocationStats:
    """What one relocation pass did."""

    relocated: int = 0
    skipped: int = 0
    failed: int = 0


def legacy_user_flow(deployment: DeploymentResponse) -> LegacyUserFlowDeployment | None:
    """The saved flow a legacy deployment runs, or None when it is not a legacy one.

    A deployment that already has pull steps, or whose entrypoint is not under
    ``user_flows/`` (a system flow), is not legacy. The project ID is recovered from the
    deployment name ``<project_id>-<name>``, since the directory name may have been
    sanitized; a deployment whose name and directory disagree is not touched.
    """
    if deployment.pull_steps is not None and len(deployment.pull_steps) > 0:
        return None
    match = _LEGACY_ENTRYPOINT.search(deployment.entrypoint or "")
    if match is None:
        return None
    name = match["name"]
    suffix = f"-{name}"
    if not is_valid_user_flow_name(name) or not deployment.name.endswith(suffix):
        return None
    project_id = deployment.name.removesuffix(suffix)
    if project_id == "" or _UNSAFE_PROJECT_CHARS.sub("_", project_id) != match["project_dir"]:
        return None
    return LegacyUserFlowDeployment(
        project_id=project_id, name=name, flow_function_name=match["function"]
    )


def relocation_update(flow: LegacyUserFlowDeployment) -> DeploymentUpdate:
    """The update that points a legacy deployment at the MongoDB pull step."""
    return DeploymentUpdate(
        pull_steps=user_flow_pull_steps(flow.project_id, flow.name),
        entrypoint=user_flow_entrypoint(flow.name, flow.flow_function_name),
        path=None,
    )


async def _user_flow_deployments(client: PrefectClient) -> list[DeploymentResponse]:
    work_pool_filter = WorkPoolFilter(name=WorkPoolFilterName(any_=[WORK_POOL_NAME]))
    deployments: list[DeploymentResponse] = []
    offset = 0
    while True:
        page = await client.read_deployments(
            work_pool_filter=work_pool_filter, limit=_PAGE_SIZE, offset=offset
        )
        deployments.extend(page)
        if len(page) < _PAGE_SIZE:
            return deployments
        offset += _PAGE_SIZE


async def relocate_user_flow_deployments(client: PrefectClient) -> RelocationStats:
    """Update every legacy saved-flow deployment of the user flow pool in place."""
    stats = RelocationStats()
    for deployment in await _user_flow_deployments(client):
        flow = legacy_user_flow(deployment)
        if flow is None:
            stats.skipped += 1
            continue
        try:
            await client.update_deployment(deployment.id, relocation_update(flow))
        except Exception:
            stats.failed += 1
            logger.exception(
                "Failed to relocate deployment '%s' (%s) of flow '%s'",
                deployment.name,
                deployment.id,
                flow.name,
            )
            continue
        stats.relocated += 1
        logger.info(
            "Relocated deployment '%s' (%s) to pull flow '%s' of project '%s' from MongoDB",
            deployment.name,
            deployment.id,
            flow.name,
            flow.project_id,
        )
    return stats


async def main() -> None:
    """Relocate legacy deployments; never fail worker startup over them."""
    try:
        async with get_client() as client:
            stats = await relocate_user_flow_deployments(client)
    except Exception:
        logger.exception("Could not relocate saved-flow deployments; continuing startup")
        return
    logger.info(
        "Saved-flow deployment relocation: relocated=%s skipped=%s failed=%s",
        stats.relocated,
        stats.skipped,
        stats.failed,
    )


if __name__ == "__main__":
    from qdash.workflow.logging_config import setup_logging

    setup_logging(service_name="worker")
    asyncio.run(main())
