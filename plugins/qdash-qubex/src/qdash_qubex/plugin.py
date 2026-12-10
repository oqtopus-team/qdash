"""The ``qdash.plugins`` spec of ``qdash-qubex``.

This module imports only the plugin SDK and :mod:`qdash_qubex.manifest`, so the API reads
the spec without the backend adapter or the ``qubex`` library. The worker imports the adapter
and the task package that the spec names when it builds the backend and loads its tasks.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendContribution, PluginSpec
from qdash_qubex.manifest import MANIFEST

__all__ = ["PLUGIN"]

PLUGIN: Final = PluginSpec(
    id="qubex",
    name="QDash Qubex backend",
    version="0.1.0",
    # Released with QDash from this workspace, so it always matches the installed SDK.
    sdk_api_version=PLUGIN_SDK_API_VERSION,
    description="Runs the Qubex calibration tasks on hardware driven by the Qubex library.",
    backends=(
        BackendContribution(
            name="qubex",
            adapter="qdash_qubex.backend:QubexBackend",
            manifest=MANIFEST,
            task_modules=("qdash_qubex.tasks",),
        ),
    ),
)
