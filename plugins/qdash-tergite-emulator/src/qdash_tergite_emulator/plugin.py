"""The ``qdash.plugins`` spec of ``qdash-tergite-emulator``.

This module imports only the plugin SDK. The backend publishes no manifest, so the API treats
it as database-only, and the worker imports the adapter and the task package the spec names
only when it builds the backend and loads its tasks.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="tergite_emulator",
    name="QDash Tergite Tuner emulator backend",
    version="0.0.1",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="Runs Tergite Tuner calibration nodes in dummy measurement mode (experimental).",
    backends=(
        BackendSpec(
            name="tergite_emulator",
            adapter="qdash_tergite_emulator.backend:TergiteEmulatorBackend",
            manifest=None,
            task_modules=("qdash_tergite_emulator.tasks",),
        ),
    ),
)
