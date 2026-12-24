"""Experimental QDash plugin that calibrates transmons with native Qblox Scheduler schedules.

``qdash_qblox.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_qblox.backend:QbloxBackend`` as the backend adapter and ``qdash_qblox.tasks`` as the
task module. Each task owns its native schedule builder and imports ``qblox_scheduler`` only
inside it; ``qdash_qblox.backend.runtime`` imports ``qblox_scheduler`` only when the backend
connects. Importing any module of the package therefore never needs the ``backend`` extra.
"""
