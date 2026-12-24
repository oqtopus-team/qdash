"""The API-side behavior of the ``minimal_lab`` backend.

``qdash-minimal-lab`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The QDash API reads it
without importing the backend adapter or the task package, so this module imports only the
plugin SDK and the standard library.

The manifest declares no capability, so the API treats the backend as database-only: chips
live in QDash's database, with no configuration tree, parameter YAML sync, or wiring file. It
contributes the Workflow Editor templates in ``qdash_minimal_lab/templates/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk import BackendManifest

__all__ = ["BACKEND_NAME", "FLOW_TEMPLATES_DIR", "MANIFEST", "flow_templates_dir"]

BACKEND_NAME: Final = "minimal_lab"
"""The backend's name; QDash matches tasks and results to the backend by it."""

FLOW_TEMPLATES_DIR: Final = Path(__file__).resolve().parent / "templates"
"""The backend's flow templates and their ``templates.json`` index."""


def flow_templates_dir() -> Path:
    """Return the directory of the flow templates this backend contributes."""
    return FLOW_TEMPLATES_DIR


MANIFEST: Final = BackendManifest(
    name=BACKEND_NAME,
    label="Minimal Lab",
    source_dependencies=("qdash_minimal_lab",),
    flow_templates_dir_resolver=flow_templates_dir,
)
"""Manifest of the ``minimal_lab`` backend: database-only, with its own flow template."""
