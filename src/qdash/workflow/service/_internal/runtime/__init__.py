"""The calibration runtime of one run and the parts it delegates to.

:mod:`.runtime` holds :class:`CalibrationRuntime`; :mod:`.execution_lifecycle` opens
and closes its Executions and :func:`borrowed_session` runs it as an isolated worker.
Execution configuration, calib data access, reservation, topology, task finalization and
publication live in sibling modules. The steps of a run execute on a runtime from
:mod:`qdash.workflow.service._internal.execution.v2_service_runner`, outside this package,
since they depend on the steps.
"""

from qdash.workflow.service._internal.run_identity import read_flow_run_id_from_context
from qdash.workflow.service._internal.runtime.runtime import (
    CalibrationRuntime,
    RuntimeRepositories,
    RuntimeRole,
    borrowed_session,
)

__all__ = [
    "CalibrationRuntime",
    "RuntimeRepositories",
    "RuntimeRole",
    "borrowed_session",
    "read_flow_run_id_from_context",
]
