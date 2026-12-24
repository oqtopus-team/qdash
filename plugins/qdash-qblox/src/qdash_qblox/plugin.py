"""The ``qdash.plugins`` spec of ``qdash-qblox``.

This module imports only the plugin SDK and :mod:`qdash_qblox.manifest`. The worker imports the
adapter and the task package the spec names only when it builds the backend and loads its tasks,
and the API imports the task package only when it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec
from qdash_qblox.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="qblox",
    name="QDash Qblox backend",
    version="0.0.1",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description=(
        "Runs native Qblox Scheduler calibration schedules through the HardwareAgent on a "
        "Qblox Cluster, or on dummy Clusters with labeled replay data (experimental)."
    ),
    backends=(
        BackendSpec(
            name="qblox",
            adapter="qdash_qblox.backend:QbloxBackend",
            manifest=MANIFEST,
            task_modules=("qdash_qblox.tasks",),
            task_catalog="qdash_qblox.tasks:TASK_CATALOG",
        ),
    ),
)
