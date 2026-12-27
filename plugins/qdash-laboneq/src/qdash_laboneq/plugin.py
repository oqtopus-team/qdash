"""The ``qdash.plugins`` spec of ``qdash-laboneq``.

This module imports only the plugin SDK and :mod:`qdash_laboneq.manifest`. The manifest declares
no API-side capabilities, so the API treats the backend as database-only; it contributes the
backend's flow template to the Workflow Editor. The worker imports the adapter and the task
package the spec names only when it builds the backend and loads its tasks, and the API imports
the task package only when it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec
from qdash_laboneq.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

PLUGIN: Final = PluginSpec(
    id="laboneq",
    name="QDash Zurich Instruments LabOne Q backend",
    version="0.0.1",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description=(
        "Runs native LabOne Q tune-up experiments on Zurich Instruments hardware through a "
        "LabOne Data Server, or in explicit emulation with replay data (experimental)."
    ),
    backends=(
        BackendSpec(
            name="laboneq",
            adapter="qdash_laboneq.backend:LabOneQBackend",
            manifest=MANIFEST,
            task_modules=("qdash_laboneq.tasks",),
            task_catalog="qdash_laboneq.tasks:TASK_CATALOG",
        ),
    ),
)
