"""Backend side of the plugin: the QDash adapter, its options, cluster coordination, and runtime.

Importing this package loads :mod:`~qdash_qm.backend.adapter`,
:mod:`~qdash_qm.backend.config`, and :mod:`~qdash_qm.backend.session`, none of which imports
``qm`` or ``quam``. :mod:`~qdash_qm.backend.runtime` imports them only inside the function
that connects to a cluster, and the adapter loads it only when it connects.
"""

from qdash_qm.backend.adapter import (
    MISSING_QM_MESSAGE,
    QMBackend,
    RunnerFactory,
    SharedClusterCapability,
)
from qdash_qm.backend.session import (
    BatchProgramBuilder,
    BuiltProgram,
    ClusterBusyError,
    ClusterLease,
    ClusterSession,
    ClusterSessionClosedError,
    ProgramBuilder,
    ProgramRunner,
    QuaBatchRequest,
    QuaProgramRequest,
    QuaProgramResult,
    batch_stream_name,
)

__all__ = [
    "MISSING_QM_MESSAGE",
    "BatchProgramBuilder",
    "BuiltProgram",
    "ClusterBusyError",
    "ClusterLease",
    "ClusterSession",
    "ClusterSessionClosedError",
    "ProgramBuilder",
    "ProgramRunner",
    "QMBackend",
    "QuaBatchRequest",
    "QuaProgramRequest",
    "QuaProgramResult",
    "RunnerFactory",
    "SharedClusterCapability",
    "batch_stream_name",
]
