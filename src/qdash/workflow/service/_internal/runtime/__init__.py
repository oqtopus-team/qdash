"""The execution runtime of one run and the parts it delegates to.

:mod:`.runtime` holds :class:`ExecutionRuntime`; :mod:`.execution_lifecycle` opens
and closes its Executions and :mod:`.worker` runs it as an isolated worker. Execution
configuration, calib data access, reservation, topology, task finalization and
publication live in sibling modules. Pipelines run on a runtime from
:mod:`qdash.workflow.service._internal.pipeline_runner`, outside this package, since
they depend on the steps.
"""

from qdash.workflow.service._internal.prefect_context import read_flow_run_id_from_context
from qdash.workflow.service._internal.runtime.runtime import (
    ExecutionRuntime,
    RuntimeRepositories,
    RuntimeRole,
)
from qdash.workflow.service._internal.runtime.worker import borrowed_session

__all__ = [
    "ExecutionRuntime",
    "RuntimeRepositories",
    "RuntimeRole",
    "borrowed_session",
    "read_flow_run_id_from_context",
]
