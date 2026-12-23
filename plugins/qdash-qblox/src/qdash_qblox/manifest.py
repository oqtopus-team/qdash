"""The API-side behavior of the ``qblox`` backend.

``qdash-qblox`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The API reads it
without importing the backend adapter, the task package, or ``qblox_scheduler``, so this
module imports only the standard library and the plugin SDK.

The manifest declares no API-side capabilities, so the backend stays database-only: no
configuration tree, no parameter YAML sync, and no wiring file. The native
``hardware_config.json`` and ``quantum_device.json`` are read by the worker from the paths in
the backend options; the worker-side capabilities (instrument coordination, the element
preflight hook, and the opt-in quantum device export) come from the backend instance. The
manifest contributes the Workflow Editor templates in ``qdash_qblox/templates/``.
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
    name="qblox",
    label="Qblox (Experimental)",
    source_dependencies=("qdash_qblox",),
    flow_templates_dir_resolver=flow_templates_dir,
    capabilities=(),
)
"""Manifest of the ``qblox`` backend: database-only, with its own flow templates."""

__all__ = ["FLOW_TEMPLATES_DIR", "MANIFEST", "flow_templates_dir"]
