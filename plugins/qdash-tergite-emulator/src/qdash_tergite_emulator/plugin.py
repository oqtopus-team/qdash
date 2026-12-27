"""The ``qdash.plugins`` spec of ``qdash-tergite-emulator``.

This module imports only the plugin SDK and :mod:`qdash_tergite_emulator.manifest`. The manifest
declares no capabilities, so the API treats the backend as database-only; it contributes the
backend's flow templates to the Workflow Editor. The worker imports the adapter and the task
package the spec names only when it builds the backend and loads its tasks, and the API imports
the task package only when it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendSpec, PluginSpec
from qdash_tergite_emulator.manifest import MANIFEST

__all__ = ["PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"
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
            manifest=MANIFEST,
            task_modules=("qdash_tergite_emulator.tasks",),
            task_catalog="qdash_tergite_emulator.tasks:TASK_CATALOG",
        ),
    ),
)
