"""Compatibility shim: the execution runtime now lives in :mod:`._internal.runtime`.

Import from :mod:`qdash.workflow.service._internal.runtime` in new code. Patch module
attributes where they are used (:mod:`.runtime.runtime` or :mod:`.runtime.pipeline`),
not here.
"""

from qdash.workflow.service._internal.runtime.pipeline import configured_layout
from qdash.workflow.service._internal.runtime.runtime import (
    CalibSession,
    ExecutionRuntime,
    SessionRepositories,
    SessionRole,
    _with_settings,
    borrowed_session,
    read_flow_run_id_from_context,
)

__all__ = [
    "CalibSession",
    "ExecutionRuntime",
    "SessionRepositories",
    "SessionRole",
    "_with_settings",
    "borrowed_session",
    "configured_layout",
    "read_flow_run_id_from_context",
]
