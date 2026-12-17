"""The ``qdash.plugins`` spec of ``qdash-qubex-emulator``.

This module imports only the plugin SDK and :mod:`qdash_qubex_emulator.manifest`, so the API
reads the spec without the backend adapter, the simulator, or the ``qubex`` library.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec
from qdash_qubex_emulator.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="qubex_emulator",
    name="QDash Qubex emulator backend",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="Runs the Qubex calibration tasks on a Qubex-compatible simulator.",
    backends=(
        BackendSpec(
            name="qubex_emulator",
            adapter="qdash_qubex_emulator.backend:QubexEmulatorBackend",
            manifest=MANIFEST,
            task_modules=("qdash_qubex_emulator.tasks",),
        ),
    ),
)
