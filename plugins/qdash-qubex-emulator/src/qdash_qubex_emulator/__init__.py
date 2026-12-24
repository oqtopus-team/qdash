"""The Qubex emulator backend of QDash, shipped as a workspace plugin.

``qdash-qubex-emulator`` publishes :data:`qdash_qubex_emulator.plugin.PLUGIN` through its
``qdash.plugins`` entry point ``qubex_emulator``. The spec contributes the ``qubex_emulator``
backend:

- :data:`qdash_qubex_emulator.manifest.MANIFEST`, which the API reads;
- :class:`qdash_qubex_emulator.backend.QubexEmulatorBackend`, which the worker builds;
- :mod:`qdash_qubex_emulator.tasks`, which registers ``QubexEmulatorBringUp`` and, once the
  backend's tasks have loaded, routes the configured ``qubex`` tasks to the backend.

:mod:`qdash_qubex_emulator.manifest` and :mod:`qdash_qubex_emulator.device` import neither
``qubex`` nor ``qdash.api`` or ``qdash.workflow``, so the API installs the plugin without the
simulator's scientific dependencies. Running the simulator needs the ``qubex`` library and the
simulation packages that ``qdash-qubex[backend]`` installs.
"""
