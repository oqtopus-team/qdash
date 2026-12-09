"""Experimental QDash plugin that calibrates qubits with Qibocal on a Qibolab emulator.

``qdash_qibocal.backend:QibocalBackend`` is the backend adapter and
``qdash_qibocal.tasks`` the task module. Neither imports ``qibocal`` or ``qibolab``;
only ``qdash_qibocal.runtime`` and the built-in emulator it loads do, when the backend
connects.
"""
