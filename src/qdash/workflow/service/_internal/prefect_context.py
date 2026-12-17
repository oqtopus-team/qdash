"""Read the Prefect flow run the current code runs in.

Every helper returns ``None`` outside a flow run, so the workflow service works the same
when called from plain Python (tests, scripts) as from a Prefect deployment.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def flow_run_context() -> tuple[Any, Any] | None:
    """The current Prefect flow run and its flow, or None outside a flow run."""
    try:
        from prefect.context import FlowRunContext
    except ImportError:
        return None
    context = FlowRunContext.get()
    if context is None or context.flow_run is None:
        return None
    return context.flow_run, getattr(context, "flow", None)


def read_flow_run_id_from_context() -> str | None:
    """Return the current Prefect flow run id, if any."""
    try:
        from prefect.context import get_run_context

        ctx = get_run_context()
        flow_run = getattr(ctx, "flow_run", None)
        if flow_run:
            return str(flow_run.id)
    except Exception:
        logger.debug("No Prefect run context available for flow_run_id")
    return None
