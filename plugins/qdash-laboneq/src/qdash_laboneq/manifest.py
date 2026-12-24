"""The API-side behavior of the ``laboneq`` backend.

``qdash-laboneq`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The API reads it
without importing the backend adapter, the task package, ``laboneq``, or
``laboneq_applications``, so this module imports only the standard library and the plugin SDK.

The manifest declares no API-side capabilities, so the API treats the backend as
database-only: no configuration tree, no parameter YAML sync, and no wiring file. The worker
reads the LabOne Q device setup descriptor and the serialized QPU from the paths in the backend
options, and the backend itself offers the explicit export of accepted parameters as a
``ConfigPersistenceCapability`` at run time. The manifest names the plugin's sources and
contributes the Workflow Editor template in ``qdash_laboneq/templates/``.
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
    name="laboneq",
    label="Zurich Instruments LabOne Q (Experimental)",
    source_dependencies=("qdash_laboneq",),
    # No bundled_task_module: the API reads the tasks from their sources, which needs no
    # generated task catalog.
    flow_templates_dir_resolver=flow_templates_dir,
    capabilities=(),
)
"""Manifest of the ``laboneq`` backend: database-only, with its own flow template."""

__all__ = ["FLOW_TEMPLATES_DIR", "MANIFEST", "flow_templates_dir"]
