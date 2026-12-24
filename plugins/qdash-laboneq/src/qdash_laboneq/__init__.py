"""Experimental QDash plugin that calibrates qubits with native Zurich Instruments LabOne Q experiments.

``qdash_laboneq.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_laboneq.backend:LabOneQBackend`` as the backend adapter and ``qdash_laboneq.tasks`` as
the task module. The backend runs in an explicit ``hardware`` or ``emulation`` mode;
``qdash_laboneq.backend.runtime`` imports ``laboneq`` and ``laboneq_applications`` only when the
backend connects or builds an experiment, so importing any module of the package never needs
the ``backend`` extra.
"""
