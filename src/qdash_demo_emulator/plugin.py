"""The ``qdash.plugins`` spec of the ``demo_emulator`` plugin.

QDash imports this module in the API and the worker, so it imports only the plugin SDK:
the backend adapter and the task module are named by reference and imported only when the
worker builds the backend or loads its tasks.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendManifest, BackendSpec, PluginSpec

__all__ = ["BACKEND_NAME", "MANIFEST", "PLUGIN", "PLUGIN_ID", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal."""

PLUGIN_ID: Final = "demo_emulator"
BACKEND_NAME: Final = "demo_emulator"
_PACKAGE: Final = "qdash_demo_emulator"

MANIFEST: Final = BackendManifest(
    name=BACKEND_NAME,
    label="Demo emulator (synthetic data, no hardware)",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
)
"""No capability: chips of this backend live in the database only, with no configuration tree."""

PLUGIN: Final = PluginSpec(
    id=PLUGIN_ID,
    name="QDash demo emulator (synthetic demo data)",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description=(
        "Pure-Python demo backend. Its tasks return synthetic demo data from a deterministic "
        "model of a virtual chip; it never contacts hardware."
    ),
    backends=(
        BackendSpec(
            name=BACKEND_NAME,
            adapter=f"{_PACKAGE}.backend:DemoEmulatorBackend",
            manifest=MANIFEST,
            task_modules=(f"{_PACKAGE}.tasks",),
            task_catalog=f"{_PACKAGE}.tasks:TASK_CATALOG",
        ),
    ),
)
