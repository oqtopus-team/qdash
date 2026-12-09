"""Backend Abstraction Layer - Hardware interface abstraction.

This module provides an abstraction layer for different calibration backends,
allowing the same workflow code to run on real hardware or simulation.

Components
----------
BaseBackend
    Abstract base class defining the backend interface.
    All backends must implement connect(), disconnect(), is_connected,
    version() and get_instance(). Optional hooks with no-op defaults:
    - prepare_for_execution(): Prepare state before the execution connects
    - accepts_task(): Decide whether to persist a task's outputs
    - create_params_updater(): Return the writer for backend params files
    - save_note() / update_note(): Save or update the calibration note

FakeBackend (``engine/backend/fake/``)
    Simulation backend for testing without real hardware.
    Runs Qubex task classes against the ``FakeExperiment`` simulator in ``fake_qubex/``.

QubexBackend (``engine/backend/qubex/``)
    Real hardware backend using the qubex library.
    Not exported here; import it directly:
    ``from qdash.workflow.engine.backend.qubex import QubexBackend``.
    Importing the package does not import qubex; constructing the backend does.

create_backend
    Factory function to create backends by name.

register_backend / available_backends (``engine/backend/registry.py``)
    Contract-validated registry. Built-in ``qubex`` and ``fake`` backends
    always own their names; other packages add backends through the
    ``qdash.backends`` entry point group or ``register_backend()``.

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
>>> from qdash.workflow.engine.backend import create_backend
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
1. Implement the ``BaseBackend`` interface in your own package and override the
   hooks it needs. Its constructor (or a factory function) takes the session
   config mapping.
2. Declare it as an entry point so QDash discovers it without core changes::

       [project.entry-points."qdash.backends"]
       my_backend = "my_package.backend:MyBackend"

   Names are lowercase identifiers and cannot be ``qubex`` or ``fake``.
"""

from qdash.workflow.engine.backend.base import BackendSessionConfig, BaseBackend
from qdash.workflow.engine.backend.factory import create_backend
from qdash.workflow.engine.backend.fake import FakeBackend
from qdash.workflow.engine.backend.registry import (
    BACKEND_ENTRY_POINT_GROUP,
    BackendFactory,
    BackendRegistrationError,
    available_backends,
    register_backend,
)

__all__ = [
    "BACKEND_ENTRY_POINT_GROUP",
    "BackendFactory",
    "BackendRegistrationError",
    "BackendSessionConfig",
    "BaseBackend",
    "FakeBackend",
    "available_backends",
    "create_backend",
    "register_backend",
]

# QubexBackend is not exported here; import it from qdash.workflow.engine.backend.qubex.
