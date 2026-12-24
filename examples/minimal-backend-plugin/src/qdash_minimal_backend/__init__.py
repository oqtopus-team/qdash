"""Minimal QDash backend plugin, the starting point for wiring new control software.

``qdash_minimal_backend.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``qdash_minimal_backend.backend:MinimalLabBackend`` as the backend adapter and
``qdash_minimal_backend.tasks`` as the task module. Every module imports only the Python
standard library and ``qdash.plugin_sdk``.
"""
