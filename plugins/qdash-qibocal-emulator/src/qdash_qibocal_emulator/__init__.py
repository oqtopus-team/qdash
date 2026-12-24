"""Experimental QDash plugin that calibrates qubits with Qibocal on a Qibolab emulator.

``qdash_qibocal_emulator.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_qibocal_emulator.backend:QibocalEmulatorBackend`` as the backend adapter and
``qdash_qibocal_emulator.tasks`` as the task module. Neither imports ``qibocal`` or
``qibolab``; only ``qdash_qibocal_emulator.backend.runtime`` and the built-in emulator it
loads, ``qdash_qibocal_emulator.backend.emulator``, do, when the backend connects.
"""
