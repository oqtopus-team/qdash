"""Backend Abstraction Layer - Hardware interface abstraction.

This module provides an abstraction layer for different calibration backends,
allowing the same workflow code to run on real hardware or simulation.

Components
----------
BaseBackend
    Abstract base class defining the backend interface.
    All backends must implement connect(), disconnect(), is_connected,
    version() and get_instance(). Optional hooks with no-op defaults:
    - validate_mux_mapping() / requires_mux_mapping: Reject a MUX layout
      the backend cannot drive before anything is reserved
    - default_wiring_config_path(): The chip's wiring.yaml for the schedulers
    - resource_wiring_path(): The chip's wiring.yaml for execution locks
    - config_repository_layout() / supports_config_sync() / synced_config_layout():
      Files synced with the GitHub config repo, and whether sync runs
    - default_configuration_mode() / task_configuration_mode(): Control layouts
    - prepare_for_execution(): Prepare state before the execution connects
    - accepts_task(): Decide whether to persist a task's outputs
    - create_params_updater(): Return the writer for backend params files
    - save_note() / update_note(): Save or update the calibration note

FakeBackend (``backends/fake/``)
    Simulation backend for testing without real hardware.
    Runs Qubex task classes against the ``FakeExperiment`` simulator in ``fake_qubex/``.

QubexBackend (``backends/qubex/``)
    Real hardware backend using the qubex library.
    Not exported here; import it directly:
    ``from qdash.workflow.backends.qubex import QubexBackend``.
    Importing the package does not import qubex; constructing the backend does.

create_backend
    Factory function to create backends by name.

register_backend / available_backends / backend_class (``backends/registry.py``)
    Contract-validated registry. Every backend, built in or not, is loaded
    from an ``adapter`` in ``config/app/backend.yaml``; ``qubex`` and ``fake``
    fall back to their QDash adapters when the entry omits one. In process,
    ``register_backend()`` enables a backend under any other name.
    ``backend_class()`` returns the class whose class-level hooks describe a
    backend name without building it.

This package never imports ``qdash.workflow.calibtasks``; calibration tasks
depend on it, not the other way round.

Backend Interface
-----------------
::

    class MyBackend(BaseBackend):
        name = "my_backend"

        def connect(self) -> None:
            # Initialize hardware connection
            pass

        def disconnect(self) -> None:
            # Release hardware connection
            pass

        def get_instance(self) -> Any:
            # Return experiment session
            return self._session

        def save_note(...) -> None:
            # Save calibration note
            pass

        def update_note(...) -> None:
            # Update calibration note
            pass

Usage Example
-------------
>>> from qdash.workflow.backends import create_backend
>>> backend = create_backend(
...     backend="qubex",  # or "fake" for testing
...     config={
...         "username": "alice",
...         "chip_id": "64Qv3",
...         "qids": ["0", "1"],
...         "note_path": "/path/to/note.json",
...     },
... )
>>> backend.connect()
>>> session = backend.get_instance()

Adding a New Backend
--------------------
1. Implement the ``BaseBackend`` interface in an importable module and override
   the hooks it needs. Its constructor (or a factory function) takes the session
   config mapping.
2. Enable it under its name in ``config/app/backend.yaml``, the same way the
   built-in backends are declared; no packaging or change to QDash is needed::

       backends:
         qubex:
           adapter: "qdash.workflow.backends.qubex:QubexBackend"
         my_backend:
           adapter: "my_lab.backend:MyBackend"

   Names are lowercase identifiers. A target that declares a ``mux_mapping``
   parameter also receives the chip's MUX mapping.
"""

from qdash.workflow.backends.base import (
    BackendSessionConfig,
    BaseBackend,
    ConfigRepositoryLayout,
)
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.backends.fake import FakeBackend
from qdash.workflow.backends.registry import (
    BackendFactory,
    BackendRegistrationError,
    available_backends,
    backend_class,
    register_backend,
)

__all__ = [
    "BackendFactory",
    "BackendRegistrationError",
    "BackendSessionConfig",
    "BaseBackend",
    "ConfigRepositoryLayout",
    "FakeBackend",
    "available_backends",
    "backend_class",
    "create_backend",
    "register_backend",
]

# QubexBackend is not exported here; import it from qdash.workflow.backends.qubex.
