"""Check the saved-flow pull step and deployment payloads against real Prefect.

The pytest process replaces ``prefect`` with a stub (``tests/conftest.py``), so
``test_user_flow_storage.py`` runs this file in a separate interpreter. It needs no Prefect
server or database: it runs with ``ENV=test`` (inherited from pytest), so the repository is
never connected, and the flow repository is replaced by one that returns a fixed source.
It goes through what a worker and the API do, in order:

1. ``run_steps`` with the pull steps the API registers, in an empty working directory, as
   the process worker runs them before a flow run;
2. ``load_flow_from_entrypoint`` with the registered entrypoint, from the directory the
   step returned, as the flow engine loads the flow;
3. the ``DeploymentCreate`` and ``DeploymentUpdate`` payloads the API and the worker's
   relocation send to the Prefect server.

It prints one JSON object with what it observed.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from pathlib import Path

from prefect.client.schemas.actions import DeploymentCreate
from prefect.deployments.steps.core import run_steps
from prefect.flows import load_flow_from_entrypoint

from qdash.common.user_flows import user_flow_entrypoint, user_flow_pull_steps
from qdash.repository import MongoFlowRepository
from qdash.workflow.relocate_user_flow_deployments import (
    LegacyUserFlowDeployment,
    relocation_update,
)

SOURCE = """\
from prefect import flow


@flow(name="pulled-flow")
def my_flow(x: int = 1) -> int:
    return x * 2
"""


def _stored_code(_repository: MongoFlowRepository, project_id: str, name: str) -> str | None:
    return SOURCE if (project_id, name) == ("project-1", "my_flow") else None


def main() -> None:
    """Run the pull step and load the flow as a worker does, then print the observations."""
    MongoFlowRepository.get_flow_code = _stored_code  # ty: ignore[invalid-assignment]
    pull_steps = user_flow_pull_steps("project-1", "my_flow")
    entrypoint = user_flow_entrypoint("my_flow", "my_flow")
    with tempfile.TemporaryDirectory() as workdir:
        os.chdir(workdir)
        output = asyncio.run(run_steps(pull_steps, print_function=lambda *_a, **_k: None))
        os.chdir(output["directory"])
        flow = load_flow_from_entrypoint(entrypoint)
        observed = {
            "workdir": str(Path(workdir).resolve()),
            "directory": str(Path(output["directory"]).resolve()),
            "files": sorted(path.name for path in Path(output["directory"]).iterdir()),
            "flow_name": flow.name,
            "result": flow.fn(3),
        }
        os.chdir("/")
    create = DeploymentCreate(
        flow_id=uuid.uuid4(),
        name="project-1-my_flow",
        work_pool_name="user-flows-pool",
        entrypoint=entrypoint,
        path=None,
        pull_steps=pull_steps,
    ).model_dump(mode="json")
    update = relocation_update(
        LegacyUserFlowDeployment(project_id="project-1", name="my_flow", flow_function_name="f")
    ).model_dump(mode="json", exclude_unset=True, exclude={"name", "flow_name", "triggers"})
    observed["create"] = {key: create[key] for key in ("entrypoint", "path", "pull_steps")}
    observed["update"] = update
    print(json.dumps(observed))


if __name__ == "__main__":
    main()
