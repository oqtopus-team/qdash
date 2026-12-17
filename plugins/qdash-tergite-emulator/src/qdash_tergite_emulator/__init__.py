"""Experimental QDash plugin that calibrates qubits with Tergite Tuner nodes in dummy mode.

``qdash_tergite_emulator.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_tergite_emulator.backend:TergiteEmulatorBackend`` as the backend adapter and
``qdash_tergite_emulator.tasks`` as the task module. Neither imports ``tergite_tuner``;
only ``qdash_tergite_emulator.backend.runtime`` does, when the backend connects.
"""
