"""The ``qdash.plugins`` spec of ``qdash-minimal-backend``.

QDash imports this module in the API and the worker, so it imports only the plugin SDK. The
worker imports the adapter and the task module the spec names only when it builds the backend
and loads its tasks.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec

__all__ = ["PLUGIN"]

PLUGIN: Final = PluginSpec(
    id="minimal-lab",
    name="Minimal lab backend",
    version="0.1.0",
    # A standalone plugin pins the contract it was built against as a literal.
    sdk_api_version="1.0.0",
    description="In-memory mock controller that shows the smallest complete QDash plugin.",
    backends=(
        BackendSpec(
            name="minimal_lab",
            adapter="qdash_minimal_backend.backend:MinimalLabBackend",
            manifest=None,
            task_modules=("qdash_minimal_backend.tasks",),
        ),
    ),
)
