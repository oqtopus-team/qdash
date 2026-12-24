"""The ``qdash.plugins`` spec of ``qdash-minimal-lab``.

QDash imports this module in the API and in every worker, so it imports only the plugin SDK,
the standard library, and :mod:`qdash_minimal_lab.manifest`. The worker imports the adapter and the task
module the spec names only when it builds the backend and loads its tasks, and the API imports
the task module only when it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec

from qdash_minimal_lab.manifest import BACKEND_NAME, MANIFEST

__all__ = ["BACKEND_NAME", "MANIFEST", "PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="minimal-lab",
    name="Minimal Lab backend",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="QDash backend and calibration tasks for Minimal Lab control software.",
    backends=(
        BackendSpec(
            name=BACKEND_NAME,
            adapter="qdash_minimal_lab.backend:MinimalLabBackend",
            manifest=MANIFEST,
            task_modules=("qdash_minimal_lab.tasks",),
            task_catalog="qdash_minimal_lab.tasks:TASK_CATALOG",
        ),
    ),
)
