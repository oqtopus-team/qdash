"""The ``demo_emulator`` QDash plugin: a pure-Python backend that returns synthetic demo data.

It ships in the ``qdash`` wheel so that ``pip install qdash`` and ``qdash server start --demo``
run a calibration end to end without hardware or the ``qubex`` library. It is an ordinary
``qdash.plugins`` plugin: it imports only ``qdash.plugin_sdk`` and the standard library, and
QDash core never imports it, so it loads through its entry point like any external plugin.

Every value it produces is synthetic demo data from a deterministic model of a virtual chip,
never a measurement of real hardware; the backend, the tasks, their outputs, and their
figures all say so.
"""
