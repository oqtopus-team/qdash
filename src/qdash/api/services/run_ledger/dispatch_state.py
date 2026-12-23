"""A run's dispatch state as reads report it, and which launch failures refuse a run."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import status

from qdash.api.services.calibration_session.agent_execution_links import utc
from qdash.common.utils.datetime import now
from qdash.datamodel.run import RunDispatchStatus
from qdash.repository.run_dispatch import RUN_DISPATCH_STALE_AFTER

if TYPE_CHECKING:
    from qdash.repository.run_dispatch import RunRecord

# A launch reports back within seconds; one still dispatching after this may have died
# between creating the flow run and recording it, so its outcome is unknown.
DISPATCH_STALE_AFTER = RUN_DISPATCH_STALE_AFTER
# Launch failures raised before any flow run exists: the hardware is busy (409) or the
# worker has not registered the deployment (503).
DEFINITE_REFUSALS = frozenset({status.HTTP_409_CONFLICT, status.HTTP_503_SERVICE_UNAVAILABLE})


def is_stale(doc: RunRecord) -> bool:
    """Whether the run was last written longer ago than a launch takes to report back."""
    updated = utc(doc.updated_at)
    return updated is not None and now() - updated > DISPATCH_STALE_AFTER


def dispatch_status(doc: RunRecord) -> RunDispatchStatus:
    """The run's dispatch state as a read sees it: a stale ``dispatching`` is ``unknown``."""
    if doc.status == RunDispatchStatus.DISPATCHING and is_stale(doc):
        return RunDispatchStatus.UNKNOWN
    return doc.status
