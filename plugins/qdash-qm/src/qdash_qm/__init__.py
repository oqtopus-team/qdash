"""Experimental QDash plugin that calibrates qubits with native QUA programs on QM hardware.

``qdash_qm.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_qm.backend:QMBackend`` as the backend adapter and ``qdash_qm.tasks`` as the task
module. Each task owns its QUA program and imports ``qm.qua`` only inside its program builder;
``qdash_qm.backend.runtime`` imports ``qm`` and ``quam`` only when the backend connects.
Importing any module of the package therefore never needs the ``backend`` extra.
"""
