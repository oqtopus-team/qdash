"""``qdash.plugins`` spec of the frozen SDK 1.0.0 backend plugin ``frozen-minimal-lab``.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
QDash imports this module in the API and the worker, so it imports only the plugin SDK and
the standard library, never the backend adapter or the task module.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk import BackendManifest, BackendSpec, PluginSpec

__all__ = ["BACKEND_NAME", "MANIFEST", "PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
BACKEND_NAME: Final = "frozen_lab"
_PACKAGE: Final = "tests.compatibility.plugins.sdk_v1_0.minimal_backend"
_PACKAGE_DIR: Final = Path(__file__).resolve().parent


def topologies_dir() -> Path:
    """The chip topology templates the backend contributes."""
    return _PACKAGE_DIR / "topologies"


def metrics_path() -> Path:
    """The metric definitions the backend contributes."""
    return _PACKAGE_DIR / "metrics.yaml"


MANIFEST: Final = BackendManifest(
    name=BACKEND_NAME,
    label="Frozen SDK 1.0 lab",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    topologies_dir_resolver=topologies_dir,
    metrics_path_resolver=metrics_path,
)
"""No capability: chips of this backend are database-only."""

PLUGIN: Final = PluginSpec(
    id="frozen-minimal-lab",
    name="Frozen SDK 1.0 minimal lab",
    version="1.0.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="In-memory backend frozen at plugin SDK API 1.0.0.",
    backends=(
        BackendSpec(
            name=BACKEND_NAME,
            adapter=f"{_PACKAGE}.backend:FrozenLabBackend",
            manifest=MANIFEST,
            task_modules=(f"{_PACKAGE}.tasks",),
            task_catalog=f"{_PACKAGE}.tasks:TASK_CATALOG",
        ),
    ),
)
