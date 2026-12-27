"""The ``minimal_lab`` backend: its configuration, controller session, and adapter.

The plugin spec names :class:`MinimalLabBackend` here as ``qdash_minimal_lab.backend:MinimalLabBackend``.
QDash imports this package only when it builds the backend, never from the plugin spec, and
importing it never imports the vendor SDK: :mod:`~qdash_minimal_lab.backend.runtime` does, and the
session loads that module only when it opens a real controller.
"""

from qdash_minimal_lab.backend.adapter import (
    MinimalLabBackend,
)
from qdash_minimal_lab.backend.config import (
    MinimalLabConfig,
)
from qdash_minimal_lab.backend.experiment import (
    ControllerRunner,
    ExperimentRequest,
    ExperimentResult,
    RunnerFactory,
)
from qdash_minimal_lab.backend.mock import MockController
from qdash_minimal_lab.backend.session import (
    MinimalLabBusyError,
    MinimalLabLease,
    MinimalLabSession,
    default_runner_factory,
)

__all__ = [
    "ControllerRunner",
    "ExperimentRequest",
    "ExperimentResult",
    "MockController",
    "RunnerFactory",
    "default_runner_factory",
]
# The class-prefixed names sort among themselves whatever the prefix is.
__all__ += [
    "MinimalLabBackend",
    "MinimalLabBusyError",
    "MinimalLabConfig",
    "MinimalLabLease",
    "MinimalLabSession",
]
