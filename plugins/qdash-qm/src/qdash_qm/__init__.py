"""Experimental QDash plugin that calibrates qubits with native QUA programs on QM hardware.

``qdash_qm.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_qm.backend:QMBackend`` as the backend adapter and ``qdash_qm.tasks`` as the task
module. Neither imports ``qm`` or ``quam``; only ``qdash_qm.backend.runtime`` and
``qdash_qm.backend.qua_programs`` do, when the backend connects and runs a program.
"""
