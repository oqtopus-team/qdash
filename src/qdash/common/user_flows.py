"""How a saved user flow is addressed by its Prefect deployment.

A saved flow's source lives in MongoDB. Its deployment carries a pull step that writes the
source into the flow run's working directory, and an entrypoint relative to that directory.
The API registers deployments in this shape and the worker relocates legacy ones to it, so
both sides build the step here rather than repeating the workflow module path.
"""

from __future__ import annotations

import re
from typing import Any

PULL_USER_FLOW_STEP = "qdash.workflow.user_flow_storage.pull_user_flow"
"""Import path of the pull step the worker runs to materialize a saved flow."""

USER_FLOW_NAME_PATTERN = re.compile(r"[a-zA-Z0-9_]+")
"""A flow name: it is also the module file name, so it never holds a path separator."""


def is_valid_user_flow_name(name: str) -> bool:
    """Whether ``name`` is a flow name that is safe to use as a file name."""
    return USER_FLOW_NAME_PATTERN.fullmatch(name) is not None


def user_flow_pull_steps(project_id: str, name: str) -> list[dict[str, Any]]:
    """The deployment pull steps that materialize one saved flow on the worker."""
    return [{PULL_USER_FLOW_STEP: {"project_id": project_id, "name": name}}]


def user_flow_entrypoint(name: str, flow_function_name: str) -> str:
    """The entrypoint of a saved flow, relative to the directory its pull step returns."""
    return f"{name}.py:{flow_function_name}"


def user_flow_logical_path(project_id: str, name: str) -> str:
    """The display path of a saved flow; it names the flow, not a file on disk."""
    return f"{project_id}/{name}.py"
