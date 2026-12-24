"""The Qubex backend of QDash, shipped as its default workspace plugin.

``qdash-qubex`` publishes :data:`qdash_qubex.plugin.PLUGIN` through its ``qdash.plugins``
entry point ``qubex``. The spec contributes the ``qubex`` backend:

- :data:`qdash_qubex.manifest.MANIFEST`, which the API reads;
- :class:`qdash_qubex.backend.QubexBackend`, which the worker builds;
- :mod:`qdash_qubex.tasks`, which registers the Qubex calibration tasks.

:mod:`qdash_qubex.manifest`, :mod:`qdash_qubex.config` and :mod:`qdash_qubex.units` import
neither ``qubex`` nor ``qdash.api`` or ``qdash.workflow``, so the API installs the plugin
without its ``backend`` extra. Constructing ``QubexBackend`` and running the tasks need
``qubex``, which the ``backend`` extra installs.
"""
