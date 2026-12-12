"""The ``qdash.plugins`` spec of ``qdash-minimal-backend``.

QDash imports this module in the API and the worker, so it imports only the plugin SDK and
the standard library. The worker imports the adapter and the task module the spec names only
when it builds the backend and loads its tasks, and the API imports the task module only when
it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk import BackendManifest, BackendSpec, KnowledgeSpec, PluginSpec

__all__ = ["MANIFEST", "PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

_PACKAGE_DIR: Final = Path(__file__).resolve().parent


def topologies_dir() -> Path:
    """The chip topology templates the backend contributes, one ``<id>.yaml`` each."""
    return _PACKAGE_DIR / "topologies"


MANIFEST: Final = BackendManifest(
    name="minimal_lab",
    label="Minimal lab",
    topologies_dir_resolver=topologies_dir,
)
"""What the QDash API may assume about the backend; no capability, so chips are database-only."""

PLUGIN: Final = PluginSpec(
    id="minimal-lab",
    name="Minimal lab backend",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="In-memory mock controller that shows the smallest complete QDash plugin.",
    backends=(
        BackendSpec(
            name="minimal_lab",
            adapter="qdash_minimal_backend.backend:MinimalLabBackend",
            manifest=MANIFEST,
            task_modules=("qdash_minimal_backend.tasks",),
            task_catalog="qdash_minimal_backend.tasks:TASK_CATALOG",
        ),
    ),
    knowledge=(
        KnowledgeSpec(
            name="minimal-lab-tasks", root="qdash_minimal_backend.knowledge", backend="minimal_lab"
        ),
    ),
)
