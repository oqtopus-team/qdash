"""The API-side behavior of the ``qm`` backend.

``qdash-qm`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The API reads it without
importing the backend adapter, the task package, ``qm``, or ``quam``, so this module imports
only the standard library and the plugin SDK.

The manifest declares no capabilities, so the backend stays database-only: no configuration
tree, no parameter YAML write-back, and no wiring file. QuAM state and wiring are read by the
worker from the paths in the backend options, not by the API. The manifest names the plugin's
sources and contributes the Workflow Editor template in ``qdash_qm/templates/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk import BackendManifest

FLOW_TEMPLATES_DIR: Final = Path(__file__).resolve().parent / "templates"
"""The backend's flow templates and their ``templates.json`` index."""


def flow_templates_dir() -> Path:
    """Return the directory of the flow templates this backend contributes."""
    return FLOW_TEMPLATES_DIR


MANIFEST: Final = BackendManifest(
    name="qm",
    label="Quantum Machines (Experimental)",
    source_dependencies=("qdash_qm",),
    # No bundled_task_module: the API reads the tasks from their sources, which needs no
    # generated task catalog.
    flow_templates_dir_resolver=flow_templates_dir,
    default_target_planners={
        "one_qubit": "qm-cluster",
        "two_qubit": "qm-cluster",
        "bringup": "qm-cluster",
    },
    capabilities=(),
)
"""Manifest of the ``qm`` backend: database-only, with its own flow template."""

__all__ = ["FLOW_TEMPLATES_DIR", "MANIFEST", "flow_templates_dir"]
