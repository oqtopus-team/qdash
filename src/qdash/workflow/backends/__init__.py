"""Backend Abstraction Layer - Hardware interface abstraction.

This module provides an abstraction layer for different calibration backends,
allowing the same workflow code to run on real hardware or simulation.

Components
----------
BaseBackend (``qdash.plugin_sdk``)
    Abstract base class defining the backend interface; import it from
    ``qdash.plugin_sdk``, not from this package.
    All backends must implement connect() and get_instance(). Optional hooks
    with defaults:
    - disconnect() / is_connected / version(): Connection lifecycle and version
    - load_wiring_ir() and the default scheduler plugins: Hardware-neutral scheduling
    - prepare_for_execution(): Prepare state before the execution connects
    - accepts_task(): Decide whether to persist a task's outputs
    - get_capabilities(): Opt-in behavior, looked up by type with
      ``adapters.resolve_backend_capability`` (instance) or
      ``adapters.resolve_backend_class_capability`` (class)

Opt-in capabilities (``qdash.plugin_sdk.capabilities``)
    - WiringCapability: MUX layout checks and the chip's wiring.yaml for the
      schedulers and execution locks
    - ConfigPersistenceCapability: Files synced with the GitHub config repo, whether sync
      runs, and the writer for backend params files
    - SessionModeCapability: Control layouts
    - BeforeTaskRunHook: A check just before each task measures
    - CalibrationNoteCapability: Save or update the calibration note

QubexBackend (``qdash_qubex.backend``)
    Real hardware backend using the qubex library, shipped by the default workspace
    plugin ``plugins/qdash-qubex`` and registered through its ``qdash.plugins``
    entry point. Importing the package does not import qubex; constructing the
    backend does.

QubexEmulatorBackend (``qdash_qubex_emulator.backend``)
    Simulation backend for testing without real hardware, shipped by the workspace
    plugin ``plugins/qdash-qubex-emulator`` as the ``qubex_emulator`` backend. It
    runs Qubex task classes against the ``QubexEmulatorExperiment`` simulator.

create_backend
    Factory function to create backends by name.

register_backend / available_backends / backend_class (``backends/registry.py``)
    Contract-validated registry; QDash core builds in no backend. A backend comes
    from a ``qdash.plugins`` backend spec of an installed package (such as
    ``qubex`` from ``qdash-qubex``), or an ``adapter`` in ``config/app/plugins.yaml``.
    An explicit ``adapter`` replaces a plugin's adapter; a ``plugins.yaml`` entry for a
    backend a plugin already provides may omit it. In process,
    ``register_backend()`` enables a backend under any name.
    ``backend_class()`` returns the class whose class-level hooks describe a
    backend name without building it.

resource_wiring_path (``backends/adapters.py``)
    The chip's ``wiring.yaml`` that execution locks read for a backend, resolved
    from its ``WiringCapability`` without building the backend.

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

        def get_capabilities(self) -> tuple[BackendCapability, ...]:
            # Opt-in behavior that needs the instance, such as calibration notes
            return (*self.capabilities, MyCalibrationNotes(self))

Usage Example
-------------
>>> from qdash.workflow.backends import create_backend
>>> backend = create_backend(
...     backend="qubex",  # or "qubex_emulator" for testing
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
2. Enable it under its name in ``config/app/plugins.yaml``; no packaging or
   change to QDash is needed::

       backends:
         my_backend:
           adapter: "my_lab.backend:MyBackend"

   A distributed package can contribute the backend from a ``PluginSpec`` it
   publishes through a ``qdash.plugins`` entry point instead, so installing it
   enables the backend::

       PLUGIN = PluginSpec(
           id="my-lab",
           ...,
           backends=(
               BackendSpec(name="my_backend", adapter="my_lab.backend:MyBackend"),
           ),
       )

   Names are lowercase identifiers. A target that declares a ``mux_mapping``
   parameter also receives the chip's MUX mapping.
"""

from qdash.workflow.backends.adapters import resource_wiring_path
from qdash.workflow.backends.factory import create_backend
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
    "available_backends",
    "backend_class",
    "create_backend",
    "register_backend",
    "resource_wiring_path",
]

# Plugin backends are not exported here; import QubexBackend from qdash_qubex.backend and
# QubexEmulatorBackend from qdash_qubex_emulator.backend.
