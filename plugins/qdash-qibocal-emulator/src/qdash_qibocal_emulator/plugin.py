"""The ``qdash.plugins`` spec of ``qdash-qibocal-emulator``.

This module imports only the plugin SDK. The backend publishes no manifest, so the API treats
it as database-only, and the worker imports the adapter and the task package the spec names
only when it builds the backend and loads its tasks.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec

__all__ = ["PLUGIN"]

PLUGIN: Final = PluginSpec(
    id="qibocal_emulator",
    name="QDash Qibocal emulator backend",
    version="0.0.1",
    # A standalone plugin pins the contract it was built against, as its backend does.
    sdk_api_version="1.0.0",
    description="Runs Qibocal protocols on a Qibolab emulator (experimental).",
    backends=(
        BackendSpec(
            name="qibocal_emulator",
            adapter="qdash_qibocal_emulator.backend:QibocalEmulatorBackend",
            manifest=None,
            task_modules=("qdash_qibocal_emulator.tasks",),
        ),
    ),
)
