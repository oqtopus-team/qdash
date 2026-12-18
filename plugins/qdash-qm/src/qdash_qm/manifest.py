"""The API-side behavior of the ``qm`` backend.

``qdash-qm`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The API reads it without
importing the backend adapter, the task package, ``qm``, or ``quam``, so this module imports
only the plugin SDK.

The manifest declares no capabilities, so the backend stays database-only: no configuration
tree, no parameter YAML write-back, and no wiring file. QuAM state and wiring are read by the
worker from the paths in the backend options, not by the API.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendManifest

MANIFEST: Final = BackendManifest(
    name="qm",
    label="Quantum Machines",
    source_dependencies=("qdash_qm",),
    # No bundled_task_module: the API reads the tasks from their sources, which needs no
    # generated task catalog.
    capabilities=(),
)
"""Manifest of the ``qm`` backend: database-only."""

__all__ = ["MANIFEST"]
