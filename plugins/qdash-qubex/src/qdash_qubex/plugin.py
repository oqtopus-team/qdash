"""The ``qdash.plugins`` spec of ``qdash-qubex``.

This module imports only the plugin SDK and :mod:`qdash_qubex.manifest`, so the API reads
the spec without the backend adapter or the ``qubex`` library. The worker imports the adapter
and the task package that the spec names when it builds the backend and loads its tasks.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec, TargetPlannerSpec
from qdash_qubex.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.5.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="qubex",
    name="QDash Qubex backend",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="Runs the Qubex calibration tasks on hardware driven by the Qubex library.",
    # The workflow settings an operator sets in config.d/plugins/qubex.yaml.
    config_schema="qdash_qubex.config.plugin_config:QubexPluginConfig",
    backends=(
        BackendSpec(
            name="qubex",
            adapter="qdash_qubex.backend:QubexBackend",
            manifest=MANIFEST,
            task_modules=("qdash_qubex.tasks",),
        ),
    ),
    # Imported only when a step asks for one of them.
    target_planners=(
        TargetPlannerSpec(name="qubex-cr", target="qdash_qubex.schedulers:QubexCRTargetPlanner"),
        TargetPlannerSpec(
            name="qubex-local-slot", target="qdash_qubex.schedulers:QubexLocalSlotTargetPlanner"
        ),
        TargetPlannerSpec(
            name="qubex-checkerboard",
            target="qdash_qubex.schedulers:QubexCheckerboardTargetPlanner",
        ),
    ),
)
