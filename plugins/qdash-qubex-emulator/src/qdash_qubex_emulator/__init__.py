"""The Qubex emulator backend of QDash, shipped as a workspace plugin.

``qdash-qubex-emulator`` publishes three entry points, all named ``qubex_emulator``:

- ``qdash.manifests``: :data:`qdash_qubex_emulator.manifest.MANIFEST`, which the API reads.
- ``qdash.backends``: :class:`qdash_qubex_emulator.backend.QubexEmulatorBackend`, which the
  worker builds.
- ``qdash.calibtasks``: :mod:`qdash_qubex_emulator.tasks`, which registers
  ``QubexEmulatorBringUp`` and, once the backend's tasks have loaded, routes the configured
  ``qubex`` tasks to the backend.

:mod:`qdash_qubex_emulator.manifest` and :mod:`qdash_qubex_emulator.device` import neither
``qubex`` nor ``qdash.api`` or ``qdash.workflow``, so the API installs the plugin without the
simulator's scientific dependencies. Running the simulator needs the ``qubex`` library and the
simulation packages that ``qdash-qubex[backend]`` installs.
"""
