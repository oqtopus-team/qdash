"""Experimental QDash plugin that calibrates qubits with Qibocal on a Qibolab emulator.

``qdash_qibocal_emulator.backend:QibocalEmulatorBackend`` is the backend adapter and
``qdash_qibocal_emulator.tasks`` the task module. Neither imports ``qibocal`` or
``qibolab``; only ``qdash_qibocal_emulator.backend.runtime`` and the built-in emulator it
loads, ``qdash_qibocal_emulator.backend.emulator``, do, when the backend connects.
"""
