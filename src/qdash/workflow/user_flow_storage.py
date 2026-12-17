"""Prefect pull step that materializes a saved user flow from MongoDB.

A saved flow's deployment lists this step in its ``pull_steps``. The worker runs it in the
flow run's working directory (a fresh temporary directory per run for the process worker):
it writes the stored source to ``<name>.py`` there and returns that directory, so Prefect
loads the deployment's ``<name>.py:<function>`` entrypoint from it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from qdash.common.user_flows import is_valid_user_flow_name
from qdash.repository import MongoFlowRepository
from qdash.repository.initialize import initialize_repository

logger = logging.getLogger(__name__)


class UserFlowSourceError(RuntimeError):
    """Raised when a saved flow's source cannot be materialized for a run."""


def pull_user_flow(project_id: str, name: str) -> dict[str, str]:
    """Write a saved flow's stored source into the working directory.

    Args:
        project_id: The project the flow belongs to.
        name: The flow's name; its source is written to ``<name>.py``.

    Returns:
        ``{"directory": <working directory>}``, which Prefect makes the run's working
        directory before it loads the entrypoint.

    Raises:
        UserFlowSourceError: The name is not a safe file name, or the flow does not exist
            or has no stored source.

    """
    if not is_valid_user_flow_name(name):
        raise UserFlowSourceError(f"Invalid flow name: {name!r}")
    initialize_repository()
    code = MongoFlowRepository().get_flow_code(project_id, name)
    if code is None:
        raise UserFlowSourceError(f"Flow '{name}' not found in project '{project_id}'")
    if code == "":
        raise UserFlowSourceError(
            f"Flow '{name}' in project '{project_id}' has no stored source; save it again"
        )
    directory = Path.cwd()
    target = directory / f"{name}.py"
    target.write_text(code, encoding="utf-8")
    logger.info("Materialized flow '%s' of project '%s' at %s", name, project_id, target)
    return {"directory": str(directory)}
