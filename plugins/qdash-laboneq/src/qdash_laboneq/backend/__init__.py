"""Backend side of the plugin: the QDash adapter, its configuration, the session, and the runtime.

Importing this package loads the adapter, the options, the descriptor and serialized-QPU
readers, the preflight, the session coordination, the replay data, and the exporter, none of
which imports ``laboneq``. :mod:`~qdash_laboneq.backend.runtime` imports it only inside the
function that connects, and the adapter loads that module only when it connects.
"""

from qdash_laboneq.backend.adapter import (
    LabOneQBackend,
    LabOneQExportCapability,
    LabOneQSetupCapability,
    RunnerFactory,
)
from qdash_laboneq.backend.config import LabOneQBackendOptions
from qdash_laboneq.backend.documents import LabOneQConfigError
from qdash_laboneq.backend.preflight import LabOneQSetup, PreflightError
from qdash_laboneq.backend.session import (
    AcquisitionResult,
    DataOrigin,
    ExperimentRequest,
    ExperimentRunner,
    ExperimentTimeoutError,
    LabOneQSession,
    SessionClosedError,
    SetupBusyError,
    SetupLease,
)

__all__ = [
    "AcquisitionResult",
    "DataOrigin",
    "ExperimentRequest",
    "ExperimentRunner",
    "ExperimentTimeoutError",
    "LabOneQBackend",
    "LabOneQBackendOptions",
    "LabOneQConfigError",
    "LabOneQExportCapability",
    "LabOneQSession",
    "LabOneQSetup",
    "LabOneQSetupCapability",
    "PreflightError",
    "RunnerFactory",
    "SessionClosedError",
    "SetupBusyError",
    "SetupLease",
]
